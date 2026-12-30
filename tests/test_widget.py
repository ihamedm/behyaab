"""Tests for the embeddable RTL search and chat widget (P6.5)."""

from __future__ import annotations

import json
import os
import re
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from behyaab.api_keys import create_api_key
from behyaab.auth import COOKIE_NAME, create_session, create_user
from behyaab.db import apply_migrations, get_db
from behyaab.fallback import FallbackGenerator
from behyaab.generation import GenerationResult
from behyaab.main import create_app
from behyaab.widget import parse_allowed_domains

TEST_DB_URL = os.environ.get("BEHYAAB_TEST_DATABASE_URL")
requires_db = pytest.mark.skipif(
    not TEST_DB_URL, reason="BEHYAAB_TEST_DATABASE_URL is not set"
)


class FakeEmbedder:
    model_id = "fake/model"
    dimensions = 3

    def embed_documents(self, texts):
        raise AssertionError("widget search must only embed queries")

    def embed_query(self, text):
        return [1.0, 0.0, 0.0]


class FakeProvider:
    provider = "cloud"
    model_id = "fake/cloud"

    def __init__(self):
        self.calls: list = []

    def generate(self, messages, *, max_tokens=None, temperature=0.0):
        self.calls.append(list(messages))
        return GenerationResult(text="رگولاتور پنج ولت [1].", model=self.model_id)


def test_parse_allowed_domains_validation():
    assert parse_allowed_domains("") == []
    assert parse_allowed_domains(
        " HTTPS://Example.com/ , *.shop.example.com:8443\nexample.com "
    ) == ["https://example.com", "*.shop.example.com:8443", "example.com"]
    for bad in (
        "*",
        "https://example.com/path",
        "javascript:alert(1)",
        "exa_mple.com",
        "a" * 201,
    ):
        with pytest.raises(ValueError):
            parse_allowed_domains(bad)
    with pytest.raises(ValueError):
        parse_allowed_domains(",".join(f"d{i}.example.com" for i in range(51)))


@requires_db
class TestWidget:
    @pytest.fixture(scope="class", autouse=True)
    @staticmethod
    def migrated_db():
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            apply_migrations(conn)

    @pytest.fixture(autouse=True)
    def cleanup(self):
        yield
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            conn.execute("DELETE FROM workspaces WHERE name LIKE 'widget-test-%'")

    @pytest.fixture()
    def conn(self):
        with psycopg.connect(TEST_DB_URL, autocommit=True) as connection:
            yield connection

    @pytest.fixture()
    def app(self):
        application = create_app(embedder=FakeEmbedder())

        def override_get_db():
            with psycopg.connect(TEST_DB_URL, autocommit=True) as connection:
                yield connection

        application.dependency_overrides[get_db] = override_get_db
        return application

    @pytest.fixture()
    def client(self, app):
        with TestClient(app) as test_client:
            yield test_client

    def _seed(self, conn, name="قطعات <script>alert(1)</script>"):
        workspace_id = conn.execute(
            "INSERT INTO workspaces (name)"
            " VALUES ('widget-test-' || gen_random_uuid()::text) RETURNING id"
        ).fetchone()[0]
        collection_id = conn.execute(
            "INSERT INTO collections (workspace_id, name) VALUES (%s, %s) RETURNING id",
            (workspace_id, name),
        ).fetchone()[0]
        fields = [
            ("name", "text", True, False, True, False),
            ("part_code", "code", True, False, True, False),
            ("purchase_price", "number", False, False, True, True),
        ]
        for ordinal, field in enumerate(fields, start=1):
            conn.execute(
                "INSERT INTO collection_fields"
                " (collection_id, name, field_type, searchable, filterable,"
                "  returned, restricted, ordinal)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                (collection_id, *field, ordinal),
            )
        item_id = conn.execute(
            "INSERT INTO items (collection_id, external_id, fields)"
            " VALUES (%s, 'SKU-1', %s) RETURNING id",
            (
                collection_id,
                json.dumps(
                    {
                        "name": "رگولاتور پنج ولت",
                        "part_code": "78L05",
                        "purchase_price": 80000,
                    },
                    ensure_ascii=False,
                ),
            ),
        ).fetchone()[0]
        chunk_id = conn.execute(
            "INSERT INTO chunks (item_id, chunk_index, text)"
            " VALUES (%s, 0, 'رگولاتور پنج ولت 78L05') RETURNING id",
            (item_id,),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO vectors (chunk_id, model, embedding)"
            " VALUES (%s, 'fake/model', %s::vector)",
            (chunk_id, json.dumps([1.0, 0.0, 0.0])),
        )
        return workspace_id, collection_id

    def test_widget_page_loader_and_escaping(self, client, conn):
        _, collection_id = self._seed(conn)

        page = client.get(f"/widget/{collection_id}")
        assert page.status_code == 200
        assert page.headers["cache-control"] == "no-store"
        assert page.headers["content-security-policy"] == "frame-ancestors *"
        assert page.headers["referrer-policy"] == "no-referrer"
        assert 'lang="fa" dir="rtl"' in page.text
        assert "قطعات &lt;script&gt;alert(1)&lt;/script&gt;" in page.text
        assert "قطعات <script>alert(1)</script>" not in page.text
        assert 'id="tab-search"' in page.text
        assert 'id="tab-chat"' in page.text
        assert "/collections/" in page.text
        assert "X-API-Key" in page.text
        assert "stream: false" in page.text
        assert "sentence-unsupported" in page.text
        assert "verdict-legend" in page.text

        missing = client.get("/widget/00000000-0000-0000-0000-000000000000")
        assert missing.status_code == 404

        loader = client.get("/widget.js")
        assert loader.status_code == 200
        assert loader.headers["content-type"].startswith("application/javascript")
        assert loader.headers["x-content-type-options"] == "nosniff"
        assert "data-collection-id" in loader.text
        assert "data-api-key" in loader.text
        assert '"/widget/"' in loader.text
        assert '"#key="' in loader.text

    def test_widget_search_and_chat_with_search_scoped_key(self, client, conn, app):
        workspace_id, collection_id = self._seed(conn)
        _, token = create_api_key(conn, workspace_id, "site-widget", ["search"])
        headers = {"X-API-Key": token}

        search = client.post(
            f"/collections/{collection_id}/search",
            headers=headers,
            json={"query": "رگولاتور پنج ولت", "limit": 5},
        )
        assert search.status_code == 200
        rows = search.json()
        assert rows[0]["external_id"] == "SKU-1"
        assert rows[0]["fields"] == {
            "name": "رگولاتور پنج ولت",
            "part_code": "78L05",
        }
        assert "purchase_price" not in rows[0]["fields"]

        fake = FakeProvider()
        app.state.fallback_generator = FallbackGenerator(cloud=fake)
        answer = client.post(
            f"/collections/{collection_id}/answer",
            headers=headers,
            json={"query": "رگولاتور پنج ولت", "stream": False},
        )
        assert answer.status_code == 200
        payload = answer.json()
        assert payload["status"] == "ok"
        assert payload["provider"] == "cloud"
        assert payload["answer"] == "رگولاتور پنج ولت [1]."
        assert re.fullmatch(r"[0-9a-f-]{36}", payload["conversation_id"])
        assert payload["sources"][0]["external_id"] == "SKU-1"
        assert "purchase_price" not in payload["sources"][0]["fields"]
        prompt = "\n".join(message.content for message in fake.calls[0])
        assert "80000" not in prompt
        assert "purchase_price" not in prompt

    def test_allowed_domains_dashboard_and_csp(self, client, conn):
        workspace_id, collection_id = self._seed(conn)
        owner = create_user(
            conn,
            workspace_id,
            f"owner-{uuid4().hex}@widget-test.example",
            "secret-pass-123",
            role="owner",
        )
        admin = create_user(
            conn,
            workspace_id,
            f"admin-{uuid4().hex}@widget-test.example",
            "secret-pass-123",
            role="admin",
        )
        client.cookies.set(COOKIE_NAME, create_session(conn, owner.id))
        dashboard = client.get("/dashboard")
        assert dashboard.status_code == 200
        assert 'name="allowed_domains"' in dashboard.text
        assert "دامنه‌های مجاز ویجت" in dashboard.text

        saved = client.post(
            "/dashboard/widget-domains",
            data={"allowed_domains": "https://shop.example.com, *.example.com"},
            follow_redirects=False,
        )
        assert saved.status_code == 303
        assert saved.headers["location"] == "/dashboard?domains_saved=1"
        domains = conn.execute(
            "SELECT allowed_domains FROM workspaces WHERE id = %s",
            (workspace_id,),
        ).fetchone()[0]
        assert domains == ["https://shop.example.com", "*.example.com"]
        widget = client.get(f"/widget/{collection_id}")
        assert widget.status_code == 200
        assert (
            widget.headers["content-security-policy"]
            == "frame-ancestors 'self' https://shop.example.com *.example.com"
        )
        notice = client.get("/dashboard?domains_saved=1")
        assert "دامنه‌های مجاز ویجت ذخیره شد." in notice.text

        invalid = client.post(
            "/dashboard/widget-domains",
            data={"allowed_domains": "javascript:alert(1)"},
        )
        assert invalid.status_code == 400
        assert "دامنه‌های مجاز نامعتبر است" in invalid.text
        assert conn.execute(
            "SELECT allowed_domains FROM workspaces WHERE id = %s",
            (workspace_id,),
        ).fetchone()[0] == ["https://shop.example.com", "*.example.com"]

        client.cookies.clear()
        client.cookies.set(COOKIE_NAME, create_session(conn, admin.id))
        forbidden = client.post(
            "/dashboard/widget-domains", data={"allowed_domains": ""}
        )
        assert forbidden.status_code == 403

        client.cookies.clear()
        client.cookies.set(COOKIE_NAME, create_session(conn, owner.id))
        cleared = client.post(
            "/dashboard/widget-domains",
            data={"allowed_domains": ""},
            follow_redirects=False,
        )
        assert cleared.status_code == 303
        assert (
            client.get(f"/widget/{collection_id}").headers["content-security-policy"]
            == "frame-ancestors *"
        )
