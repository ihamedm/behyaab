"""Tests for workspace model providers, encrypted keys and fallback order (P6.3)."""

from __future__ import annotations

import json
import logging
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import psycopg
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from behyaab import provider_config as provider_module
from behyaab.api_keys import create_api_key
from behyaab.auth import COOKIE_NAME, create_session, create_user
from behyaab.db import apply_migrations, get_db
from behyaab.fallback import FallbackGenerator
from behyaab.generation import (
    ChatMessage,
    GenerationError,
    GenerationResult,
    LocalGenerator,
    OpenAICompatibleGenerator,
)
from behyaab.main import create_app
from behyaab.provider_config import (
    ProviderConfigError,
    ProviderInput,
    create_workspace_fallback_generator,
    decrypt_key,
    encrypt_key,
    save_provider_settings,
)

TEST_DB_URL = os.environ.get("BEHYAAB_TEST_DATABASE_URL")
requires_db = pytest.mark.skipif(
    not TEST_DB_URL, reason="BEHYAAB_TEST_DATABASE_URL is not set"
)


class FakeEmbedder:
    model_id = "fake/model"
    dimensions = 3

    def embed_documents(self, texts):
        raise AssertionError("answer query must only embed queries")

    def embed_query(self, text):
        return [1.0, 0.0, 0.0]


class FakeProvider:
    def __init__(self, name: str, *, error: Exception | None = None):
        self.provider = name
        self.model_id = f"fake/{name}"
        self.error = error
        self.calls: list[list[ChatMessage]] = []

    def generate(self, messages, *, max_tokens=None, temperature=0.0):
        self.calls.append(list(messages))
        if self.error is not None:
            raise self.error
        return GenerationResult(text=f"از {self.provider}", model=self.model_id)


def test_encrypt_decrypt_and_errors(monkeypatch):
    key = Fernet.generate_key().decode()
    monkeypatch.setattr(
        provider_module,
        "settings",
        SimpleNamespace(provider_encryption_key=key),
    )
    token = encrypt_key("sk-secret-value")
    assert token and "sk-secret-value" not in token
    assert decrypt_key(token) == "sk-secret-value"
    assert encrypt_key("") == ""
    assert decrypt_key("") == ""

    with pytest.raises(ProviderConfigError) as tampered:
        decrypt_key(token[:-4] + "AAAA")
    assert "خوانده نشد" in str(tampered.value)

    monkeypatch.setattr(
        provider_module,
        "settings",
        SimpleNamespace(provider_encryption_key=""),
    )
    with pytest.raises(ProviderConfigError) as missing:
        encrypt_key("sk-x")
    assert "BEHYAAB_PROVIDER_ENCRYPTION_KEY" in str(missing.value)

    monkeypatch.setattr(
        provider_module,
        "settings",
        SimpleNamespace(provider_encryption_key="not-a-fernet-key"),
    )
    with pytest.raises(ProviderConfigError):
        encrypt_key("sk-x")


def test_fallback_order_local_first_and_validation():
    cloud = FakeProvider("cloud")
    local = FakeProvider("local")
    chain = FallbackGenerator(cloud=cloud, local=local, order=("local", "cloud"))
    assert [name for name, _ in chain.providers] == ["local", "cloud"]
    outcome = chain.generate([ChatMessage("user", "سلام")])
    assert outcome.provider == "local"
    assert outcome.attempts == ("local",)
    assert cloud.calls == []

    failing_local = FakeProvider("local", error=GenerationError("local down"))
    chain = FallbackGenerator(
        cloud=cloud, local=failing_local, order=("local", "cloud")
    )
    outcome = chain.generate([ChatMessage("user", "سلام")])
    assert outcome.provider == "cloud"
    assert outcome.attempts == ("local", "cloud")
    assert outcome.errors == ("local: local down",)

    for bad in (("cloud",), ("cloud", "cloud"), ("local", "other")):
        with pytest.raises(ValueError):
            FallbackGenerator(order=bad)


@pytest.fixture()
def fake_api():
    state = SimpleNamespace(status=200, requests=[])

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0") or 0)
            raw = self.rfile.read(length)
            body = json.loads(raw.decode("utf-8")) if raw else {}
            state.requests.append(
                {
                    "path": self.path,
                    "headers": dict(self.headers),
                    "body": body,
                }
            )
            if body.get("stream"):
                content_type = "text/event-stream"
                events = [
                    {
                        "model": "local-test",
                        "choices": [
                            {"delta": {"content": "رگولاتور ولتاژ خطی 5 ولت [1]."}}
                        ],
                    },
                    {
                        "model": "local-test",
                        "choices": [{"delta": {}, "finish_reason": "stop"}],
                        "usage": {
                            "prompt_tokens": 12,
                            "completion_tokens": 8,
                            "total_tokens": 20,
                        },
                    },
                ]
                payload = (
                    "\n\n".join(
                        "data: " + json.dumps(event, ensure_ascii=False)
                        for event in events
                    )
                    + "\n\ndata: [DONE]\n\n"
                ).encode("utf-8")
            else:
                content_type = "application/json"
                payload = json.dumps(
                    {
                        "model": "local-test",
                        "choices": [
                            {
                                "message": {
                                    "role": "assistant",
                                    "content": "رگولاتور ولتاژ خطی 5 ولت [1].",
                                },
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {
                            "prompt_tokens": 12,
                            "completion_tokens": 8,
                            "total_tokens": 20,
                        },
                    },
                    ensure_ascii=False,
                ).encode("utf-8")
            self.send_response(state.status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield state, f"http://127.0.0.1:{server.server_address[1]}/v1"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@requires_db
class TestWorkspaceProviders:
    @pytest.fixture(scope="class", autouse=True)
    @staticmethod
    def migrated_db():
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            apply_migrations(conn)

    @pytest.fixture(autouse=True)
    def cleanup(self):
        yield
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            conn.execute("DELETE FROM workspaces WHERE name LIKE 'prov-test-%'")

    @pytest.fixture()
    def conn(self):
        with psycopg.connect(TEST_DB_URL, autocommit=True) as connection:
            yield connection

    @pytest.fixture()
    def encryption_key(self, monkeypatch):
        key = Fernet.generate_key().decode()
        monkeypatch.setattr(
            provider_module,
            "settings",
            SimpleNamespace(provider_encryption_key=key),
        )
        return key

    @pytest.fixture()
    def workspace(self, conn):
        row = conn.execute(
            "INSERT INTO workspaces (name)"
            " VALUES ('prov-test-' || gen_random_uuid()::text)"
            " RETURNING id"
        ).fetchone()
        return row[0]

    @pytest.fixture()
    def client(self):
        app = create_app(embedder=FakeEmbedder())

        def override_get_db():
            with psycopg.connect(TEST_DB_URL, autocommit=True) as connection:
                yield connection

        app.dependency_overrides[get_db] = override_get_db
        with TestClient(app) as test_client:
            yield test_client

    def _login(self, conn, workspace_id, role="admin"):
        user = create_user(
            conn,
            workspace_id,
            f"{role}-{workspace_id}@prov-test.example",
            "secret-pass-123",
            role=role,
            name=f"کاربر {role}",
        )
        return {COOKIE_NAME: create_session(conn, user.id)}

    def _use(self, client, cookies):
        client.cookies.clear()
        for name, value in cookies.items():
            client.cookies.set(name, value)

    @staticmethod
    def _form(**overrides):
        values = {
            "order": "local_first",
            "cloud_enabled": "on",
            "cloud_base_url": "https://api.example/v1",
            "cloud_model": "gpt-<b>test</b>",
            "cloud_api_key": "sk-cloud-secret-123",
            "local_enabled": "on",
            "local_base_url": "http://127.0.0.1:11434/v1",
            "local_model": "qwen-test",
            "local_api_key": "sk-local-secret-456",
        }
        values.update(overrides)
        return {key: value for key, value in values.items() if value is not None}

    def test_provider_page_permissions_encryption_and_order(
        self, client, conn, workspace, encryption_key, caplog
    ):
        admin_cookies = self._login(conn, workspace, "admin")
        viewer_cookies = self._login(conn, workspace, "viewer")

        redirect = client.get("/dashboard/providers", follow_redirects=False)
        assert redirect.status_code == 303
        assert redirect.headers["location"] == "/login?next=/dashboard/providers"

        self._use(client, viewer_cookies)
        assert client.get("/dashboard/providers").status_code == 403
        assert (
            client.post(
                "/dashboard/providers", data=self._form(), follow_redirects=False
            ).status_code
            == 403
        )
        dashboard = client.get("/dashboard")
        assert 'href="/dashboard/providers"' not in dashboard.text

        self._use(client, admin_cookies)
        assert 'href="/dashboard/providers"' in client.get("/dashboard").text
        initial = client.get("/dashboard/providers")
        assert initial.status_code == 200
        assert initial.headers["cache-control"] == "no-store"
        assert "مدل‌های زبانی" in initial.text
        assert "ترتیب جایگزینی" in initial.text
        assert "تنظیمات این فضای کاری هنوز ذخیره نشده است" in initial.text
        assert "BEHYAAB_PROVIDER_ENCRYPTION_KEY را روی سرور تنظیم کنید" not in (
            initial.text
        )

        bad = client.post(
            "/dashboard/providers",
            data=self._form(
                cloud_enabled="on",
                cloud_base_url="ftp://bad.example",
                local_enabled=None,
                cloud_api_key="sk-should-not-be-saved",
            ),
            follow_redirects=False,
        )
        assert bad.status_code == 400
        assert "URL معتبر http یا https" in bad.text
        assert "sk-should-not-be-saved" not in bad.text
        assert "sk-cloud-secret-123" not in bad.text
        assert (
            conn.execute(
                "SELECT count(*) FROM workspace_providers WHERE workspace_id = %s",
                (workspace,),
            ).fetchone()[0]
            == 0
        )

        with caplog.at_level(logging.INFO, logger="behyaab.dashboard"):
            saved = client.post(
                "/dashboard/providers", data=self._form(), follow_redirects=False
            )
        assert saved.status_code == 303
        assert saved.headers["location"] == "/dashboard/providers?saved=1"
        assert "sk-cloud-secret-123" not in caplog.text
        assert "sk-local-secret-456" not in caplog.text

        rows = conn.execute(
            "SELECT kind, enabled, base_url, model, api_key_encrypted,"
            " timeout_seconds, priority FROM workspace_providers"
            " WHERE workspace_id = %s ORDER BY priority",
            (workspace,),
        ).fetchall()
        assert [row[0] for row in rows] == ["local", "cloud"]
        local_row, cloud_row = rows
        assert local_row[1:4] == (True, "http://127.0.0.1:11434/v1", "qwen-test")
        assert cloud_row[1:4] == (True, "https://api.example/v1", "gpt-<b>test</b>")
        assert local_row[6] == 1 and cloud_row[6] == 2
        assert local_row[5] == 120.0 and cloud_row[5] == 30.0
        assert local_row[4] and cloud_row[4]
        assert "sk-local-secret-456" not in local_row[4]
        assert "sk-cloud-secret-123" not in cloud_row[4]
        assert decrypt_key(local_row[4]) == "sk-local-secret-456"
        assert decrypt_key(cloud_row[4]) == "sk-cloud-secret-123"

        page = client.get("/dashboard/providers?saved=1")
        assert page.status_code == 200
        assert "تنظیمات مدل‌ها ذخیره شد." in page.text
        assert "تنظیمات ذخیره‌شده این فضای کاری" in page.text
        assert 'value="local_first" selected' in page.text
        assert "gpt-&lt;b&gt;test&lt;/b&gt;" in page.text
        assert "gpt-<b>test</b>" not in page.text
        assert "کلید ذخیره شده است" in page.text
        assert "پاک کردن کلید ذخیره‌شده" in page.text
        for secret in (
            "sk-cloud-secret-123",
            "sk-local-secret-456",
            local_row[4],
            cloud_row[4],
        ):
            assert secret not in page.text

        # Blank key fields keep the stored ciphertext; changing order updates priority.
        swapped = client.post(
            "/dashboard/providers",
            data=self._form(order="cloud_first", cloud_api_key="", local_api_key=""),
            follow_redirects=False,
        )
        assert swapped.status_code == 303
        after_swap = conn.execute(
            "SELECT kind, api_key_encrypted, priority FROM workspace_providers"
            " WHERE workspace_id = %s ORDER BY priority",
            (workspace,),
        ).fetchall()
        assert [(row[0], row[2]) for row in after_swap] == [
            ("cloud", 1),
            ("local", 2),
        ]
        assert after_swap[0][1] == cloud_row[4]
        assert after_swap[1][1] == local_row[4]

        cleared = client.post(
            "/dashboard/providers",
            data=self._form(
                order="cloud_first",
                cloud_api_key="",
                cloud_clear_key="on",
                local_api_key="",
            ),
            follow_redirects=False,
        )
        assert cleared.status_code == 303
        ciphertexts = dict(
            conn.execute(
                "SELECT kind, api_key_encrypted FROM workspace_providers"
                " WHERE workspace_id = %s",
                (workspace,),
            ).fetchall()
        )
        assert ciphertexts["cloud"] == ""
        assert ciphertexts["local"] == local_row[4]

        # A new key cannot be stored without an encryption key; nothing changes.
        monkeypatch = pytest.MonkeyPatch()
        monkeypatch.setattr(
            provider_module,
            "settings",
            SimpleNamespace(provider_encryption_key=""),
        )
        try:
            no_key = client.post(
                "/dashboard/providers",
                data=self._form(cloud_api_key="sk-new-cloud-secret"),
                follow_redirects=False,
            )
            assert no_key.status_code == 400
            assert "BEHYAAB_PROVIDER_ENCRYPTION_KEY" in no_key.text
            assert "sk-new-cloud-secret" not in no_key.text
            assert (
                conn.execute(
                    "SELECT api_key_encrypted FROM workspace_providers"
                    " WHERE workspace_id = %s AND kind = 'cloud'",
                    (workspace,),
                ).fetchone()[0]
                == ""
            )
            warning_page = client.get("/dashboard/providers")
            assert "BEHYAAB_PROVIDER_ENCRYPTION_KEY را روی سرور تنظیم کنید" in (
                warning_page.text
            )
        finally:
            monkeypatch.undo()

    def test_workspace_fallback_chain_order_disabled_and_isolation(
        self, conn, workspace, encryption_key, monkeypatch
    ):
        other = conn.execute(
            "INSERT INTO workspaces (name)"
            " VALUES ('prov-test-other-' || gen_random_uuid()::text)"
            " RETURNING id"
        ).fetchone()[0]
        save_provider_settings(
            conn,
            workspace,
            {
                "cloud": ProviderInput(
                    enabled=True,
                    base_url="https://cloud.example/v1",
                    model="cloud-model",
                    timeout_seconds=30.0,
                    api_key="sk-cloud-chain",
                ),
                "local": ProviderInput(
                    enabled=True,
                    base_url="http://127.0.0.1:11434/v1",
                    model="local-model",
                    timeout_seconds=120.0,
                    api_key="sk-local-chain",
                ),
            },
            ("local", "cloud"),
        )
        chain = create_workspace_fallback_generator(conn, workspace)
        assert chain.order == ("local", "cloud")
        assert [name for name, _ in chain.providers] == ["local", "cloud"]
        assert isinstance(chain.local, LocalGenerator)
        assert isinstance(chain.cloud, OpenAICompatibleGenerator)
        assert chain.local.model_id == "local-model"
        assert chain.cloud.model_id == "cloud-model"
        assert chain.local._api_key == "sk-local-chain"
        assert chain.cloud._api_key == "sk-cloud-chain"

        sentinel = FallbackGenerator()
        monkeypatch.setattr(
            provider_module, "create_fallback_generator", lambda: sentinel
        )
        assert create_workspace_fallback_generator(conn, other) is sentinel

        # Disabling cloud leaves only local in the configured order.
        save_provider_settings(
            conn,
            workspace,
            {
                "cloud": ProviderInput(
                    enabled=False,
                    base_url="https://cloud.example/v1",
                    model="cloud-model",
                    timeout_seconds=30.0,
                ),
                "local": ProviderInput(
                    enabled=True,
                    base_url="http://127.0.0.1:11434/v1",
                    model="local-model",
                    timeout_seconds=120.0,
                ),
            },
            ("cloud", "local"),
        )
        disabled_cloud = create_workspace_fallback_generator(conn, workspace)
        assert disabled_cloud.order == ("cloud", "local")
        assert [name for name, _ in disabled_cloud.providers] == ["local"]

        # Disabling every provider returns results-only, never env fallback.
        save_provider_settings(
            conn,
            workspace,
            {
                "cloud": ProviderInput(
                    enabled=False,
                    base_url="https://cloud.example/v1",
                    model="cloud-model",
                    timeout_seconds=30.0,
                ),
                "local": ProviderInput(
                    enabled=False,
                    base_url="http://127.0.0.1:11434/v1",
                    model="local-model",
                    timeout_seconds=120.0,
                ),
            },
            ("cloud", "local"),
        )
        none_enabled = create_workspace_fallback_generator(conn, workspace)
        assert none_enabled.providers == ()
        outcome = none_enabled.generate([ChatMessage("user", "سلام")])
        assert outcome.results_only is True
        assert outcome.attempts == ()

        # A changed/missing encryption key skips stored-key providers (fail closed).
        conn.execute(
            "UPDATE workspace_providers SET enabled = true"
            " WHERE workspace_id = %s AND kind = 'local'",
            (workspace,),
        )
        monkeypatch.setattr(
            provider_module,
            "settings",
            SimpleNamespace(provider_encryption_key=Fernet.generate_key().decode()),
        )
        undecryptable = create_workspace_fallback_generator(conn, workspace)
        assert undecryptable.providers == ()

    @staticmethod
    def _seed_answer_workspace(conn):
        workspace_id = conn.execute(
            "INSERT INTO workspaces (name)"
            " VALUES ('prov-test-answer-' || gen_random_uuid()::text) RETURNING id"
        ).fetchone()[0]
        collection_id = conn.execute(
            "INSERT INTO collections (workspace_id, name)"
            " VALUES (%s, gen_random_uuid()::text) RETURNING id",
            (workspace_id,),
        ).fetchone()[0]
        for ordinal, field in enumerate(
            [
                ("name", "text", True, False, True, False),
                ("part_code", "code", True, True, True, False),
            ],
            start=1,
        ):
            conn.execute(
                "INSERT INTO collection_fields"
                " (collection_id, name, field_type, searchable, filterable,"
                " returned, restricted, ordinal)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                (collection_id, *field, ordinal),
            )
        item_id = conn.execute(
            "INSERT INTO items (collection_id, external_id, fields)"
            " VALUES (%s, 'SKU-1', %s) RETURNING id",
            (
                collection_id,
                json.dumps(
                    {"name": "رگولاتور ولتاژ خطی 5 ولت", "part_code": "78L05"},
                    ensure_ascii=False,
                ),
            ),
        ).fetchone()[0]
        chunk_id = conn.execute(
            "INSERT INTO chunks (item_id, chunk_index, text)"
            " VALUES (%s, 0, 'رگولاتور ولتاژ خطی 5 ولت 78L05') RETURNING id",
            (item_id,),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO vectors (chunk_id, model, embedding)"
            " VALUES (%s, 'fake/model', %s::vector)",
            (chunk_id, json.dumps([1.0, 0.0, 0.0])),
        )
        _, token = create_api_key(conn, workspace_id, "public", ["search"])
        return str(workspace_id), str(collection_id), token

    def test_answer_uses_workspace_provider_encrypted_key_and_disable(
        self, client, conn, encryption_key, fake_api
    ):
        state, base_url = fake_api
        workspace_id, collection_id, token = self._seed_answer_workspace(conn)
        save_provider_settings(
            conn,
            workspace_id,
            {
                "cloud": ProviderInput(
                    enabled=False,
                    base_url="https://cloud.example/v1",
                    model="cloud-model",
                    timeout_seconds=30.0,
                ),
                "local": ProviderInput(
                    enabled=True,
                    base_url=base_url,
                    model="local-test",
                    timeout_seconds=30.0,
                    api_key="sk-local-answer",
                ),
            },
            ("cloud", "local"),
        )
        response = client.post(
            f"/collections/{collection_id}/answer",
            headers={"X-API-Key": token},
            json={"query": "رگولاتور پنج ولت", "stream": False},
        )
        assert response.status_code == 200
        payload = response.json()
        assert payload["status"] == "ok"
        assert payload["provider"] == "local"
        assert payload["answer"] == "رگولاتور ولتاژ خطی 5 ولت [1]."
        assert [c["external_id"] for c in payload["citations"]] == ["SKU-1"]
        assert len(state.requests) == 1
        request = state.requests[0]
        assert request["path"] == "/v1/chat/completions"
        assert request["headers"]["Authorization"] == "Bearer sk-local-answer"
        assert request["body"]["model"] == "local-test"
        assert "رگولاتور ولتاژ خطی 5 ولت" in request["body"]["messages"][-1]["content"]

        # Explicitly disabling local settings yields results-only, not env fallback.
        save_provider_settings(
            conn,
            workspace_id,
            {
                "cloud": ProviderInput(
                    enabled=False,
                    base_url="https://cloud.example/v1",
                    model="cloud-model",
                    timeout_seconds=30.0,
                ),
                "local": ProviderInput(
                    enabled=False,
                    base_url=base_url,
                    model="local-test",
                    timeout_seconds=30.0,
                ),
            },
            ("cloud", "local"),
        )
        disabled = client.post(
            f"/collections/{collection_id}/answer",
            headers={"X-API-Key": token},
            json={"query": "رگولاتور پنج ولت", "stream": False},
        )
        assert disabled.status_code == 200
        assert disabled.json()["status"] == "results_only"
        assert disabled.json()["provider"] == "results-only"
        assert len(state.requests) == 1
