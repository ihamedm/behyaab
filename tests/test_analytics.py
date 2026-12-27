"""Tests for click/rating ingestion and analytics dashboard (P7.2)."""

from __future__ import annotations

import os
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from behyaab.api_keys import create_api_key
from behyaab.auth import COOKIE_NAME, create_session, create_user
from behyaab.db import apply_migrations, get_db
from behyaab.events import (
    rating_summary,
    recent_ratings,
    record_event,
    top_clicks,
    top_queries,
    zero_result_queries,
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
        raise AssertionError("analytics queries do not embed")

    def embed_query(self, text):
        return [1.0, 0.0, 0.0]


@requires_db
class TestAnalytics:
    @pytest.fixture(scope="class", autouse=True)
    @staticmethod
    def migrated_db():
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            apply_migrations(conn)

    @pytest.fixture(autouse=True)
    def cleanup(self):
        yield
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            conn.execute("DELETE FROM workspaces WHERE name LIKE 'analytics-test-%'")

    @pytest.fixture()
    def conn(self):
        with psycopg.connect(TEST_DB_URL, autocommit=True) as connection:
            yield connection

    @pytest.fixture()
    def workspace(self, conn):
        return conn.execute(
            "INSERT INTO workspaces (name)"
            " VALUES ('analytics-test-' || gen_random_uuid()::text) RETURNING id"
        ).fetchone()[0]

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

    def test_event_ingestion_masking_validation_and_scope(
        self, client, conn, workspace, collection
    ):
        _, token = create_api_key(conn, workspace, "analytics-key", ["search"])
        headers = {"X-API-Key": token}
        url = f"/collections/{collection}/events"

        clicked = client.post(
            url,
            headers=headers,
            json={
                "event_type": "click",
                "query": "call 09121234567 or a@b.com",
                "external_id": "SKU-1",
            },
        )
        assert clicked.status_code == 202
        assert clicked.json() == {"status": "accepted"}

        rated = client.post(
            url,
            headers=headers,
            json={
                "event_type": "rating",
                "query": "mail a@b.com",
                "external_id": "SKU-1",
                "rating": 5,
            },
        )
        assert rated.status_code == 202

        for bad in (
            {"event_type": "click", "query": "x"},
            {"event_type": "rating", "query": "x"},
            {"event_type": "rating", "rating": 6},
            {"event_type": "search", "query": "x"},
        ):
            response = client.post(url, headers=headers, json=bad)
            assert response.status_code == 422
        assert (
            client.post(
                url, json={"event_type": "click", "external_id": "x"}
            ).status_code
            == 401
        )

        other = conn.execute(
            "INSERT INTO workspaces (name)"
            " VALUES ('analytics-test-other-' || gen_random_uuid()::text)"
            " RETURNING id"
        ).fetchone()[0]
        other_collection = conn.execute(
            "INSERT INTO collections (workspace_id, name)"
            " VALUES (%s, 'other') RETURNING id",
            (other,),
        ).fetchone()[0]
        foreign = client.post(
            f"/collections/{other_collection}/events",
            headers=headers,
            json={"event_type": "click", "external_id": "SKU-1"},
        )
        assert foreign.status_code == 404

        events = conn.execute(
            "SELECT event_type, payload FROM events"
            " WHERE workspace_id = %s ORDER BY event_type",
            (workspace,),
        ).fetchall()
        assert events == [
            (
                "click",
                {
                    "query": "call [phone] or [email]",
                    "external_id": "SKU-1",
                },
            ),
            (
                "rating",
                {
                    "query": "mail [email]",
                    "external_id": "SKU-1",
                    "rating": 5,
                },
            ),
        ]

    def test_aggregates_window_and_ordering(self, conn, workspace):
        record_event(
            conn,
            workspace,
            "search",
            {"query": "regulator", "result_count": 1, "zero_results": False},
        )
        record_event(
            conn,
            workspace,
            "search",
            {"query": "regulator", "result_count": 0, "zero_results": True},
        )
        record_event(
            conn,
            workspace,
            "search",
            {"query": "capacitor", "result_count": 0, "zero_results": True},
        )
        record_event(
            conn,
            workspace,
            "search",
            {"query": "old query", "result_count": 0, "zero_results": True},
        )
        conn.execute(
            "UPDATE events SET created_at = now() - interval '31 days'"
            " WHERE workspace_id = %s AND payload->>'query' = 'old query'",
            (workspace,),
        )
        record_event(
            conn,
            workspace,
            "search_failed",
            {"query": "missing", "role": "seller", "reason": "no_lexical_matches"},
        )
        record_event(conn, workspace, "click", {"external_id": "SKU-2"})
        record_event(conn, workspace, "click", {"external_id": "SKU-1"})
        record_event(conn, workspace, "click", {"external_id": "SKU-1"})
        record_event(conn, workspace, "rating", {"rating": 5, "query": "regulator"})
        record_event(conn, workspace, "rating", {"rating": 3, "query": "capacitor"})
        record_event(conn, workspace, "rating", {"rating": 1, "query": "old"})
        conn.execute(
            "UPDATE events SET created_at = now() - interval '31 days'"
            " WHERE workspace_id = %s AND payload->>'query' = 'old'",
            (workspace,),
        )

        assert [(row.query, row.count) for row in top_queries(conn, workspace)] == [
            ("regulator", 2),
            ("capacitor", 1),
        ]
        assert [
            (row.query, row.count) for row in zero_result_queries(conn, workspace)
        ] == [("capacitor", 1), ("missing", 1), ("regulator", 1)]
        assert [
            (row.external_id, row.count) for row in top_clicks(conn, workspace)
        ] == [("SKU-1", 2), ("SKU-2", 1)]
        summary = rating_summary(conn, workspace)
        assert summary.count == 2
        assert summary.average == 4.0
        recent = recent_ratings(conn, workspace)
        assert [row.rating for row in recent] == [3, 5]
        with pytest.raises(ValueError):
            top_queries(conn, workspace, days=0)

    def test_analytics_dashboard_permissions_bilingual_and_escaping(
        self, client, conn, workspace, collection
    ):
        owner = create_user(
            conn,
            workspace,
            f"owner-{uuid4().hex}@analytics-test.example",
            "secret-pass-123",
            role="owner",
        )
        viewer = create_user(
            conn,
            workspace,
            f"viewer-{uuid4().hex}@analytics-test.example",
            "secret-pass-123",
            role="viewer",
        )
        owner_cookie = {COOKIE_NAME: create_session(conn, owner.id)}
        viewer_cookie = {COOKIE_NAME: create_session(conn, viewer.id)}

        redirect = client.get("/dashboard/analytics", follow_redirects=False)
        assert redirect.status_code == 303
        assert redirect.headers["location"] == "/login?next=/dashboard/analytics"

        client.cookies.set(COOKIE_NAME, owner_cookie[COOKIE_NAME])
        record_event(
            conn,
            workspace,
            "search",
            {
                "query": "<script>alert(1)</script> regulator",
                "result_count": 0,
                "zero_results": True,
            },
            collection_id=collection,
        )
        record_event(
            conn,
            workspace,
            "search",
            {
                "query": "regulator",
                "result_count": 1,
                "zero_results": False,
            },
            collection_id=collection,
        )
        record_event(
            conn,
            workspace,
            "click",
            {"external_id": "SKU-1", "query": "regulator"},
            collection_id=collection,
        )
        record_event(
            conn,
            workspace,
            "rating",
            {"external_id": "SKU-1", "query": "regulator", "rating": 4},
            collection_id=collection,
        )
        dashboard = client.get("/dashboard")
        assert 'href="/dashboard/analytics"' in dashboard.text

        page = client.get("/dashboard/analytics")
        assert page.status_code == 200
        assert page.headers["cache-control"] == "no-store"
        assert '<html lang="fa" dir="rtl">' in page.text
        for text in (
            "آمار و تحلیل",
            "پرس‌وجوهای پرتکرار",
            "پرس‌وجوهای بدون نتیجه",
            "کلیک‌ها",
            "امتیازها",
            "SKU-1",
        ):
            assert text in page.text
        assert "<script>alert(1)</script>" not in page.text
        assert "&lt;script&gt;alert(1)&lt;/script&gt; regulator" in page.text
        assert "۲" in page.text

        client.cookies.set(LANG_COOKIE, "en")
        english = client.get("/dashboard/analytics")
        assert '<html lang="en" dir="ltr">' in english.text
        for text in (
            "Analytics",
            "Top queries",
            "Zero-result queries",
            "Clicks",
            "Ratings",
            "Average: 4.00 / 5",
            "SKU-1",
        ):
            assert text in english.text
        assert "آمار و تحلیل" not in english.text

        conn.execute(
            "UPDATE roles SET permissions = %s::text[]"
            " WHERE workspace_id = %s AND name = 'viewer'",
            (["view_dashboard"], workspace),
        )
        client.cookies.clear()
        client.cookies.set(COOKIE_NAME, viewer_cookie[COOKIE_NAME])
        forbidden = client.get("/dashboard/analytics")
        assert forbidden.status_code == 403
        assert "دسترسی غیرمجاز" in forbidden.text
