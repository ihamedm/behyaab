"""Tests for the workflow HTTP node, allowlist, SSRF policy and secrets (P9.4)."""

from __future__ import annotations

import json
import os
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from behyaab import http_tools
from behyaab import provider_config as provider_module
from behyaab.auth import COOKIE_NAME, create_session, create_user
from behyaab.db import apply_migrations, get_db
from behyaab.http_tools import (
    HTTPFetchError,
    delete_http_secret,
    is_host_allowed,
    list_http_secrets,
    parse_http_allowlist,
    request_http,
    resolve_http_secret,
    set_http_allowlist,
    set_http_secret,
    validate_http_target,
)
from behyaab.i18n import LANG_COOKIE
from behyaab.main import create_app
from behyaab.provider_config import ProviderConfigError
from behyaab.workflows import (
    collect_validation_issues,
    execute_workflow,
)

TEST_DB_URL = os.environ.get("BEHYAAB_TEST_DATABASE_URL")
requires_db = pytest.mark.skipif(
    not TEST_DB_URL, reason="BEHYAAB_TEST_DATABASE_URL is not set"
)

WORKSPACE_ID = uuid.UUID("8a3f0d6e-2c1b-4f5a-9d7e-1b2c3d4e5f60")
COLLECTION_ID = uuid.UUID("e972a3b5-c820-4472-a8a4-b05b87ef4715")


def _http_workflow(config: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    definition = {
        "schema_version": "1.0",
        "id": str(uuid.uuid4()),
        "workspace_id": str(WORKSPACE_ID),
        "collection_id": str(COLLECTION_ID),
        "name": "HTTP test",
        "description": "",
        "enabled": True,
        "version": 1,
        "entry": "n_input",
        "limits": {"timeout_ms": 15000, "max_steps": 16, "max_results": 20},
        "nodes": [
            {"id": "n_input", "type": "input", "config": {}},
            {"id": "n_http", "type": "http", "config": config},
            {"id": "n_reply", "type": "reply", "config": {"format": "json"}},
        ],
        "edges": [
            {"id": "e1", "source": "n_input", "target": "n_http"},
            {"id": "e2", "source": "n_http", "target": "n_reply"},
        ],
    }
    definition.update(overrides)
    return definition


def test_http_node_validation_rules():
    valid = _http_workflow(
        {
            "method": "POST",
            "url": "https://api.example.com/notify",
            "headers": {
                "Content-Type": "application/json",
                "X-Secret": "{{ secrets.header_secret }}",
            },
            "body": '{"q": "{{ trigger.query }}"}',
            "auth": {"type": "bearer", "secret_ref": "api_key"},
            "timeout_ms": 3000,
        }
    )
    assert collect_validation_issues(valid) == []
    assert (
        collect_validation_issues(_http_workflow({"url": "https://api.example.com"}))
        == []
    )

    cases = [
        ({"url": "ftp://api.example.com"}, "invalid_value"),
        ({"url": "https://user:pass@api.example.com"}, "invalid_value"),
        ({"url": "http://localhost:8000"}, "invalid_value"),
        ({"url": "https://api.example.com\r\nX: 1"}, "invalid_value"),
        ({"url": "https://api.example.com", "headers": {"Host": "x"}}, "invalid_value"),
        (
            {"url": "https://api.example.com", "headers": {"X-A": "a", "x-a": "b"}},
            "invalid_value",
        ),
        (
            {"url": "https://api.example.com", "headers": {"X-A": "a\r\nb"}},
            "invalid_value",
        ),
        (
            {"url": "https://api.example.com", "body": "{{ secrets.api_key }}"},
            "template_root",
        ),
        (
            {
                "url": "https://api.example.com",
                "headers": {"X": "{{ secrets.bad-name }}"},
            },
            "template_syntax",
        ),
        (
            {
                "url": "https://api.example.com",
                "auth": {"type": "bearer", "secret_ref": "bad-name"},
            },
            "type",
        ),
        (
            {"url": "https://api.example.com", "timeout_ms": 5001},
            "range",
        ),
    ]
    for config, expected in cases:
        codes = {
            issue.code for issue in collect_validation_issues(_http_workflow(config))
        }
        assert expected in codes, (config, codes)
    issues = collect_validation_issues(
        _http_workflow(
            {
                "url": "https://api.example.com",
                "headers": {
                    "X": "{{ secrets.api_key }}",
                    "X-Query": "{{ trigger.query }}",
                },
            }
        )
    )
    assert issues == []


def test_allowlist_and_target_ssrf_policy():
    assert parse_http_allowlist("api.example.com, *.example.com, api.example.com") == [
        "api.example.com",
        "*.example.com",
    ]
    with pytest.raises(ValueError):
        parse_http_allowlist("https://api.example.com")
    with pytest.raises(ValueError):
        parse_http_allowlist(", ".join(f"h{i}.example.com" for i in range(51)))
    assert is_host_allowed("api.example.com", ["*.example.com"]) is True
    assert is_host_allowed("example.com", ["*.example.com"]) is False
    assert is_host_allowed("api.example.com", ["API.EXAMPLE.COM"]) is True
    assert is_host_allowed("api.example.com", ["other.example.com"]) is False

    with pytest.raises(HTTPFetchError) as blocked:
        validate_http_target("http://127.0.0.1/", ["127.0.0.1"])
    assert blocked.value.code == "http_blocked"
    with pytest.raises(HTTPFetchError) as empty:
        validate_http_target("https://93.184.216.34/", [])
    assert empty.value.code == "http_not_allowed"
    with pytest.raises(HTTPFetchError) as not_listed:
        validate_http_target("https://93.184.216.34/", ["api.example.com"])
    assert not_listed.value.code == "http_not_allowed"
    with pytest.raises(HTTPFetchError) as real_private:
        request_http("http://127.0.0.1:9/", allowlist=["127.0.0.1"])
    assert real_private.value.code == "http_blocked"


class LocalServer:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.response_headers: dict[str, str] = {}
        state = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _handle(self) -> None:
                length = int(self.headers.get("Content-Length", "0") or 0)
                body = self.rfile.read(length) if length else b""
                state.requests.append(
                    {
                        "method": self.command,
                        "path": self.path,
                        "headers": {k.lower(): v for k, v in self.headers.items()},
                        "body": body,
                    }
                )
                if self.path == "/redirect":
                    self.send_response(302)
                    self.send_header("Location", "/echo")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if self.path == "/big":
                    payload = b"x" * 4096
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                payload = json.dumps(
                    {
                        "ok": True,
                        "method": self.command,
                        "path": self.path,
                        "query": body.decode("utf-8", errors="replace"),
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Set-Cookie", "secret=1")
                self.send_header("X-Hidden", "hidden")
                self.end_headers()
                self.wfile.write(payload)

            do_GET = _handle
            do_POST = _handle

            def log_message(self, *args: Any) -> None:
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


@pytest.fixture()
def local_server():
    server = LocalServer()
    try:
        yield server
    finally:
        server.close()


@requires_db
class TestWorkflowHTTPDatabase:
    @pytest.fixture(scope="class", autouse=True)
    @staticmethod
    def migrated_db():
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            apply_migrations(conn)

    @pytest.fixture(autouse=True)
    def cleanup(self):
        yield
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            conn.execute(
                "DELETE FROM workspaces WHERE name LIKE 'workflow-http-test-%'"
            )

    @pytest.fixture(autouse=True)
    def encryption_key(self, monkeypatch):
        monkeypatch.setattr(
            provider_module,
            "settings",
            SimpleNamespace(provider_encryption_key=Fernet.generate_key().decode()),
        )

    @pytest.fixture()
    def conn(self):
        with psycopg.connect(TEST_DB_URL, autocommit=True) as connection:
            yield connection

    @pytest.fixture()
    def workspace(self, conn):
        workspace_id = conn.execute(
            "INSERT INTO workspaces (name)"
            " VALUES ('workflow-http-test-' || gen_random_uuid()::text) RETURNING id"
        ).fetchone()[0]
        collection_id = conn.execute(
            "INSERT INTO collections (workspace_id, name)"
            " VALUES (%s, 'collection') RETURNING id",
            (workspace_id,),
        ).fetchone()[0]
        return workspace_id, collection_id

    def test_allowlist_and_secret_storage(self, conn, workspace, monkeypatch):
        workspace_id, _ = workspace
        assert http_tools.get_http_allowlist(conn, workspace_id) == []
        assert set_http_allowlist(
            conn, workspace_id, "api.example.com, *.example.com"
        ) == ["api.example.com", "*.example.com"]
        assert http_tools.get_http_allowlist(conn, workspace_id) == [
            "api.example.com",
            "*.example.com",
        ]
        with pytest.raises(ValueError):
            set_http_allowlist(conn, workspace_id, "ftp://example.com")

        secret = set_http_secret(conn, workspace_id, "api_key", "super-secret-value")
        assert secret.name == "api_key" and secret.has_value is True
        stored = conn.execute(
            "SELECT value_encrypted FROM workspace_http_secrets"
            " WHERE workspace_id = %s AND name = 'api_key'",
            (workspace_id,),
        ).fetchone()[0]
        assert "super-secret-value" not in stored
        assert (
            resolve_http_secret(conn, workspace_id, "api_key") == "super-secret-value"
        )
        assert [row.name for row in list_http_secrets(conn, workspace_id)] == [
            "api_key"
        ]
        set_http_secret(conn, workspace_id, "api_key", "rotated-value")
        assert resolve_http_secret(conn, workspace_id, "api_key") == "rotated-value"
        with pytest.raises(ValueError):
            set_http_secret(conn, workspace_id, "bad-name", "x")
        with pytest.raises(ValueError):
            set_http_secret(conn, workspace_id, "api_key", "x\ny")
        with pytest.raises(LookupError):
            resolve_http_secret(conn, workspace_id, "missing")
        assert delete_http_secret(conn, workspace_id, "api_key") is True
        assert delete_http_secret(conn, workspace_id, "api_key") is False

        monkeypatch.setattr(
            provider_module,
            "settings",
            SimpleNamespace(provider_encryption_key=""),
        )
        with pytest.raises(ProviderConfigError):
            set_http_secret(conn, workspace_id, "api_key", "value")

    def test_http_node_allowlist_redirect_truncation_and_secrets(
        self, conn, workspace, local_server, monkeypatch
    ):
        workspace_id, collection_id = workspace
        monkeypatch.setattr(
            http_tools,
            "validate_public_url",
            lambda url: url.strip(),
        )
        set_http_allowlist(conn, workspace_id, "127.0.0.1")
        set_http_secret(conn, workspace_id, "api_key", "super-secret")
        set_http_secret(conn, workspace_id, "header_secret", "header-secret")
        definition = _http_workflow(
            {
                "method": "POST",
                "url": local_server.base + "/echo",
                "headers": {
                    "Content-Type": "application/json",
                    "X-Secret": "{{ secrets.header_secret }}",
                },
                "body": '{"q": "{{ trigger.query }}"}',
                "auth": {"type": "bearer", "secret_ref": "api_key"},
            },
            workspace_id=str(workspace_id),
            collection_id=str(collection_id),
        )
        result = execute_workflow(
            definition,
            {"query": "سلام"},
            workspace_id=workspace_id,
            collection_id=collection_id,
            conn=conn,
        )
        assert result["status"] == "ok"
        output = result["output"]
        assert output["status_code"] == 200
        assert output["json"]["ok"] is True
        assert output["json"]["method"] == "POST"
        assert output["truncated"] is False
        assert "content-type" in output["headers"]
        assert "set-cookie" not in output["headers"]
        assert "x-hidden" not in output["headers"]
        request = local_server.requests[-1]
        assert request["method"] == "POST"
        assert request["body"] == '{"q": "سلام"}'.encode()
        assert request["headers"]["authorization"] == "Bearer super-secret"
        assert request["headers"]["x-secret"] == "header-secret"
        assert "super-secret" not in json.dumps(result)
        assert "header-secret" not in json.dumps(result)

        redirected = request_http(
            local_server.base + "/redirect",
            allowlist=["127.0.0.1"],
            timeout_ms=1000,
        )
        assert redirected.status_code == 200
        assert json.loads(redirected.body)["path"] == "/echo"

        monkeypatch.setattr(http_tools, "MAX_HTTP_RESPONSE_BYTES", 1024)
        truncated = request_http(
            local_server.base + "/big",
            allowlist=["127.0.0.1"],
        )
        assert truncated.truncated is True
        assert len(truncated.body) == 1024

        set_http_allowlist(conn, workspace_id, "")
        disabled = execute_workflow(
            definition,
            {"query": "سلام"},
            workspace_id=workspace_id,
            collection_id=collection_id,
            conn=conn,
        )
        assert disabled["status"] == "error"
        assert disabled["error"]["code"] == "http_not_allowed"

        set_http_allowlist(conn, workspace_id, "127.0.0.1")
        missing_secret = _http_workflow(
            {
                "url": local_server.base + "/echo",
                "headers": {"X-Secret": "{{ secrets.missing }}"},
            },
            workspace_id=str(workspace_id),
            collection_id=str(collection_id),
        )
        missing = execute_workflow(
            missing_secret,
            {"query": "سلام"},
            workspace_id=workspace_id,
            collection_id=collection_id,
            conn=conn,
        )
        assert missing["status"] == "error"
        assert missing["error"]["code"] == "secret_not_found"

    def test_http_dashboard_allowlist_and_secrets(self, conn, workspace):
        workspace_id, _ = workspace
        owner = create_user(
            conn,
            workspace_id,
            f"owner-{uuid.uuid4().hex}@workflow-http-test.example",
            "secret-pass-123",
            role="owner",
        )
        viewer = create_user(
            conn,
            workspace_id,
            f"viewer-{uuid.uuid4().hex}@workflow-http-test.example",
            "secret-pass-123",
            role="viewer",
        )
        app = create_app()

        def override_get_db():
            with psycopg.connect(TEST_DB_URL, autocommit=True) as connection:
                yield connection

        app.dependency_overrides[get_db] = override_get_db
        with TestClient(app) as client:
            client.cookies.set(COOKIE_NAME, create_session(conn, owner.id))
            dashboard = client.get("/dashboard")
            assert dashboard.status_code == 200
            assert "گره HTTP" in dashboard.text
            assert 'name="http_allowlist"' in dashboard.text
            assert 'name="secret_name"' in dashboard.text

            saved = client.post(
                "/dashboard/workflow-http/allowlist",
                data={"http_allowlist": "api.example.com, *.example.com"},
                follow_redirects=False,
            )
            assert saved.status_code == 303
            assert saved.headers["location"] == "/dashboard?http_allowlist_saved=1"
            assert http_tools.get_http_allowlist(conn, workspace_id) == [
                "api.example.com",
                "*.example.com",
            ]
            after = client.get("/dashboard?http_allowlist_saved=1")
            assert "فهرست میزبان‌های مجاز HTTP ذخیره شد." in after.text
            assert 'value="api.example.com, *.example.com"' in after.text

            invalid = client.post(
                "/dashboard/workflow-http/allowlist",
                data={"http_allowlist": "ftp://api.example.com"},
            )
            assert invalid.status_code == 400
            assert "میزبان‌های مجاز HTTP نامعتبر است" in invalid.text
            assert http_tools.get_http_allowlist(conn, workspace_id) == [
                "api.example.com",
                "*.example.com",
            ]

            saved_secret = client.post(
                "/dashboard/workflow-http/secrets",
                data={"secret_name": "api_key", "secret_value": "super-secret-value"},
                follow_redirects=False,
            )
            assert saved_secret.status_code == 303
            assert saved_secret.headers["location"] == "/dashboard?http_secret_saved=1"
            stored = conn.execute(
                "SELECT value_encrypted FROM workspace_http_secrets"
                " WHERE workspace_id = %s AND name = 'api_key'",
                (workspace_id,),
            ).fetchone()[0]
            assert "super-secret-value" not in stored
            page = client.get("/dashboard?http_secret_saved=1")
            assert "راز HTTP ذخیره شد." in page.text
            assert "api_key" in page.text
            assert "super-secret-value" not in page.text

            client.cookies.set(LANG_COOKIE, "en")
            english = client.get("/dashboard")
            assert "Workflow HTTP node" in english.text
            assert "HTTP secrets" in english.text
            assert "Save secret" in english.text

            deleted = client.post(
                "/dashboard/workflow-http/secrets/delete",
                data={"secret_name": "api_key"},
                follow_redirects=False,
            )
            assert deleted.status_code == 303
            assert deleted.headers["location"] == "/dashboard?http_secret_deleted=1"
            assert http_tools.list_http_secrets(conn, workspace_id) == []

            client.cookies.clear()
            client.cookies.set(COOKIE_NAME, create_session(conn, viewer.id))
            viewer_page = client.get("/dashboard")
            assert "گره HTTP" not in viewer_page.text
            assert (
                client.post(
                    "/dashboard/workflow-http/allowlist",
                    data={"http_allowlist": ""},
                ).status_code
                == 403
            )
            assert (
                client.post(
                    "/dashboard/workflow-http/secrets",
                    data={"secret_name": "x", "secret_value": "y"},
                ).status_code
                == 403
            )

    def test_http_node_default_timeout_is_3000(
        self, conn, workspace, local_server, monkeypatch
    ):
        workspace_id, collection_id = workspace
        set_http_allowlist(conn, workspace_id, "127.0.0.1")
        monkeypatch.setattr(http_tools, "validate_public_url", lambda url: url.strip())
        captured: dict[str, Any] = {}

        def fake_request(url, **kwargs):
            captured.update(kwargs)
            return http_tools.HttpResult(
                status_code=200,
                headers={"content-type": "text/plain"},
                body=b"ok",
                truncated=False,
                elapsed_ms=1.0,
            )

        monkeypatch.setattr(http_tools, "request_http", fake_request)
        definition = _http_workflow(
            {"url": local_server.base + "/echo"},
            workspace_id=str(workspace_id),
            collection_id=str(collection_id),
        )
        result = execute_workflow(
            definition,
            {"query": "x"},
            workspace_id=workspace_id,
            collection_id=collection_id,
            conn=conn,
        )
        assert result["status"] == "ok"
        assert captured["timeout_ms"] == 3000
        assert result["output"]["body_text"] == "ok"
        assert result["output"]["json"] is None
