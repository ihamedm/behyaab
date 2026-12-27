"""Tests for analytics events, PII masking and retention (P7.1)."""

from __future__ import annotations

import os
import re
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from behyaab.api_keys import create_api_key
from behyaab.auth import COOKIE_NAME, create_session, create_user
from behyaab.db import apply_migrations, get_db
from behyaab.events import (
    DEFAULT_RETENTION_DAYS,
    get_event_retention_days,
    mask_personal_data,
    purge_expired_events,
    record_event,
    record_event_for_collection,
    set_event_retention_days,
)
from behyaab.i18n import LANG_COOKIE
from behyaab.main import create_app

TEST_DB_URL = os.environ.get("BEHYAAB_TEST_DATABASE_URL")
requires_db = pytest.mark.skipif(
    not TEST_DB_URL, reason="BEHYAAB_TEST_DATABASE_URL is not set"
)


class FakeEmbedder:
    model_id = "fake/model"
    dimensions = 3

    def embed_documents(self, texts):
        raise AssertionError("search must only embed queries")

    def embed_query(self, text):
        return [1.0, 0.0, 0.0]


def test_mask_personal_data_masks_strings_and_keys():
    payload = {
        "query": (
            "mail a@b.com call 0912 345 6789 ip 192.168.1.10"
            " card 6037-1234-5678-9012 id 0012345678"
        ),
        "email": "secret@example.com",
        "nested": {"phone": "09120000000", "safe": "78L05"},
        "items": ["+98 912 345 6789", 12, None, True],
    }
    masked = mask_personal_data(payload)
    query = masked["query"]
    assert masked["email"] == "[masked]"
    assert masked["nested"] == {"phone": "[masked]", "safe": "78L05"}
    assert masked["items"][:2] == ["[phone]", 12]
    for raw in (
        "a@b.com",
        "0912 345 6789",
        "192.168.1.10",
        "6037-1234-5678-9012",
        "0012345678",
    ):
        assert raw not in query
    for marker in ("[email]", "[phone]", "[ip]", "[card]", "[id]"):
        assert marker in query


@requires_db
class TestEvents:
    @pytest.fixture(scope="class", autouse=True)
    @staticmethod
    def migrated_db():
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            apply_migrations(conn)

    @pytest.fixture(autouse=True)
    def cleanup(self):
        yield
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            conn.execute("DELETE FROM workspaces WHERE name LIKE 'events-test-%'")

    @pytest.fixture()
    def conn(self):
        with psycopg.connect(TEST_DB_URL, autocommit=True) as connection:
            yield connection

    @pytest.fixture()
    def workspace(self, conn):
        row = conn.execute(
            "INSERT INTO workspaces (name)"
            " VALUES ('events-test-' || gen_random_uuid()::text)"
            " RETURNING id"
        ).fetchone()
        return row[0]

    @pytest.fixture()
    def collection(self, conn, workspace):
        return conn.execute(
            "INSERT INTO collections (workspace_id, name)"
            " VALUES (%s, gen_random_uuid()::text) RETURNING id",
            (workspace,),
        ).fetchone()[0]

    @pytest.fixture()
    def client(self):
        app = create_app(embedder=FakeEmbedder())

        def override_get_db():
            with psycopg.connect(TEST_DB_URL, autocommit=True) as connection:
                yield connection

        app.dependency_overrides[get_db] = override_get_db
        with TestClient(app) as test_client:
            yield test_client

    def test_record_event_masks_and_validates(self, conn, workspace, collection):
        record_event(
            conn,
            workspace,
            "search",
            {
                "query": "call 09121234567 or secret@example.com",
                "result_count": 0,
                "email": "secret@example.com",
            },
        )
        row = conn.execute(
            "SELECT event_type, payload, collection_id FROM events"
            " WHERE workspace_id = %s",
            (workspace,),
        ).fetchone()
        assert row[0] == "search"
        assert row[1]["query"] == "call [phone] or [email]"
        assert row[1]["result_count"] == 0
        assert row[1]["email"] == "[masked]"
        assert row[2] is None

        with pytest.raises(ValueError):
            record_event(conn, workspace, "bogus", {})

        assert (
            record_event_for_collection(conn, collection, "click", {"query": "a@b.com"})
            is True
        )
        click = conn.execute(
            "SELECT payload, collection_id FROM events"
            " WHERE workspace_id = %s AND event_type = 'click'",
            (workspace,),
        ).fetchone()
        assert click == ({"query": "[email]"}, collection)
        assert record_event_for_collection(conn, uuid4(), "click", {}) is False

    def test_retention_setting_and_purge_events(self, conn, workspace):
        assert get_event_retention_days(conn, workspace) == DEFAULT_RETENTION_DAYS
        for bad in (0, -1, 3651):
            with pytest.raises(ValueError):
                set_event_retention_days(conn, workspace, bad)
        for bad in (True, "30", 30.0):
            with pytest.raises(TypeError):
                set_event_retention_days(conn, workspace, bad)  # type: ignore[arg-type]
        with pytest.raises(LookupError):
            set_event_retention_days(conn, uuid4(), 30)
        assert set_event_retention_days(conn, workspace, 30) == 30
        assert get_event_retention_days(conn, workspace) == 30

        other = conn.execute(
            "INSERT INTO workspaces (name)"
            " VALUES ('events-test-other-' || gen_random_uuid()::text)"
            " RETURNING id"
        ).fetchone()[0]
        old = record_event(conn, workspace, "search", {"query": "old"})
        record_event(conn, workspace, "search", {"query": "new"})
        conn.execute(
            "UPDATE events SET created_at = now() - interval '31 days'"
            " WHERE workspace_id = %s AND payload->>'query' = 'old'",
            (workspace,),
        )
        conn.execute(
            "INSERT INTO events (workspace_id, event_type, payload, created_at)"
            " VALUES (%s, 'search', '{\"query\": \"old\"}',"
            " now() - interval '31 days')",
            (other,),
        )
        assert old is None
        assert purge_expired_events(conn, workspace) == 1
        remaining = conn.execute(
            "SELECT payload->>'query' FROM events WHERE workspace_id = %s",
            (workspace,),
        ).fetchall()
        assert remaining == [("new",)]
        assert (
            conn.execute(
                "SELECT count(*) FROM events WHERE workspace_id = %s", (other,)
            ).fetchone()[0]
            == 1
        )
        assert set_event_retention_days(conn, other, 30) == 30
        assert purge_expired_events(conn, other) == 1

    def test_search_api_records_masked_event(self, conn, workspace, collection):
        conn.execute(
            "INSERT INTO collection_fields"
            " (collection_id, name, field_type, searchable, filterable, returned,"
            "  restricted, ordinal)"
            " VALUES (%s, 'name', 'text', true, false, true, false, 1)",
            (collection,),
        )
        _, token = create_api_key(conn, workspace, "events-search", ["search"])
        app = create_app(embedder=FakeEmbedder())

        def override_get_db():
            with psycopg.connect(TEST_DB_URL, autocommit=True) as connection:
                yield connection

        app.dependency_overrides[get_db] = override_get_db
        with TestClient(app) as client:
            response = client.post(
                f"/collections/{collection}/search",
                headers={"X-API-Key": token},
                json={
                    "query": "mail a@b.com 09121234567",
                    "mode": "lexical",
                    "limit": 5,
                },
            )
        assert response.status_code == 200
        assert response.json() == []
        event = conn.execute(
            "SELECT event_type, payload, collection_id FROM events"
            " WHERE workspace_id = %s",
            (workspace,),
        ).fetchone()
        assert event[0] == "search"
        assert event[2] == collection
        payload = event[1]
        assert payload["query"] == "mail [email] [phone]"
        assert payload["result_count"] == 0
        assert payload["zero_results"] is True
        assert payload["mode"] == "lexical"
        assert isinstance(payload["latency_ms"], int)
        assert payload["latency_ms"] >= 0

    def test_dashboard_retention_setting_and_permissions(self, client, conn, workspace):
        owner = create_user(
            conn,
            workspace,
            f"owner-{uuid4().hex}@events-test.example",
            "secret-pass-123",
            role="owner",
        )
        admin = create_user(
            conn,
            workspace,
            f"admin-{uuid4().hex}@events-test.example",
            "secret-pass-123",
            role="admin",
        )
        owner_cookies = {COOKIE_NAME: create_session(conn, owner.id)}
        admin_cookies = {COOKIE_NAME: create_session(conn, admin.id)}

        client.cookies.set(COOKIE_NAME, owner_cookies[COOKIE_NAME])
        dashboard = client.get("/dashboard")
        assert dashboard.status_code == 200
        assert "نگهداری آمار" in dashboard.text
        assert re.search(r'name="event_retention_days"[^>]*value="90"', dashboard.text)

        saved = client.post(
            "/dashboard/retention",
            data={"event_retention_days": "30"},
            follow_redirects=False,
        )
        assert saved.status_code == 303
        assert saved.headers["location"] == "/dashboard?retention_saved=1"
        assert get_event_retention_days(conn, workspace) == 30
        after = client.get("/dashboard?retention_saved=1")
        assert "تنظیم نگهداری آمار ذخیره شد." in after.text
        assert re.search(r'name="event_retention_days"[^>]*value="30"', after.text)

        invalid = client.post(
            "/dashboard/retention", data={"event_retention_days": "0"}
        )
        assert invalid.status_code == 400
        assert "مدت نگهداری باید بین ۱ تا ۳۶۵۰ روز باشد." in invalid.text
        assert get_event_retention_days(conn, workspace) == 30

        client.cookies.clear()
        client.cookies.set(COOKIE_NAME, admin_cookies[COOKIE_NAME])
        admin_page = client.get("/dashboard")
        assert "نگهداری آمار" not in admin_page.text
        forbidden = client.post(
            "/dashboard/retention", data={"event_retention_days": "60"}
        )
        assert forbidden.status_code == 403
        assert get_event_retention_days(conn, workspace) == 30

        client.cookies.clear()
        client.cookies.set(COOKIE_NAME, owner_cookies[COOKIE_NAME])
        client.cookies.set(LANG_COOKIE, "en")
        english = client.get("/dashboard")
        assert "Analytics retention" in english.text
        assert "Keep analytics events for (days)" in english.text
        bad_english = client.post(
            "/dashboard/retention", data={"event_retention_days": "9999"}
        )
        assert bad_english.status_code == 400
        assert "Retention must be between 1 and 3650 days." in bad_english.text
