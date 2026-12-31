"""Tests for the Persian/English UI switch (P6.7)."""

from __future__ import annotations

import os
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from behyaab.auth import COOKIE_NAME, create_session, create_user
from behyaab.db import apply_migrations, get_db
from behyaab.i18n import LANG_COOKIE
from behyaab.main import create_app
from behyaab.search import SearchResult
from behyaab.seller import render_seller_page

TEST_DB_URL = os.environ.get("BEHYAAB_TEST_DATABASE_URL")
requires_db = pytest.mark.skipif(
    not TEST_DB_URL, reason="BEHYAAB_TEST_DATABASE_URL is not set"
)


@requires_db
class TestBilingualUI:
    @pytest.fixture(scope="class", autouse=True)
    @staticmethod
    def migrated_db():
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            apply_migrations(conn)

    @pytest.fixture(autouse=True)
    def cleanup(self):
        yield
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            conn.execute("DELETE FROM workspaces WHERE name LIKE 'i18n-test-%'")

    @pytest.fixture()
    def conn(self):
        with psycopg.connect(TEST_DB_URL, autocommit=True) as connection:
            yield connection

    @pytest.fixture()
    def workspace(self, conn):
        row = conn.execute(
            "INSERT INTO workspaces (name)"
            " VALUES ('i18n-test-' || gen_random_uuid()::text)"
            " RETURNING id, name"
        ).fetchone()
        return row[0], row[1]

    @pytest.fixture()
    def client(self):
        app = create_app()

        def override_get_db():
            with psycopg.connect(TEST_DB_URL, autocommit=True) as connection:
                yield connection

        app.dependency_overrides[get_db] = override_get_db
        with TestClient(app) as test_client:
            yield test_client

    def _login(self, conn, workspace_id, role="owner"):
        user = create_user(
            conn,
            workspace_id,
            f"{role}-{uuid4().hex}@i18n-test.example",
            "secret-pass-123",
            role=role,
            name=f"{role} user",
        )
        return {COOKIE_NAME: create_session(conn, user.id)}

    def test_language_route_validation_and_cookie(self, client):
        assert client.get("/lang/de", follow_redirects=False).status_code == 404
        switched = client.get(
            "/lang/en?next=/dashboard/collections", follow_redirects=False
        )
        assert switched.status_code == 303
        assert switched.headers["location"] == "/dashboard/collections"
        assert f"{LANG_COOKIE}=en" in switched.headers["set-cookie"]
        unsafe = client.get("/lang/fa?next=//evil.example", follow_redirects=False)
        assert unsafe.status_code == 303
        assert unsafe.headers["location"] == "/dashboard"

    def test_english_dashboard_pages_and_errors(self, client, conn, workspace):
        workspace_id, _ = workspace
        admin_cookies = self._login(conn, workspace_id, "admin")
        cookies = self._login(conn, workspace_id, "owner")
        for name, value in cookies.items():
            client.cookies.set(name, value)
        switched = client.get("/lang/en?next=/dashboard", follow_redirects=False)
        assert switched.status_code == 303

        dashboard = client.get("/dashboard")
        assert dashboard.status_code == 200
        assert '<html lang="en" dir="ltr">' in dashboard.text
        for text in (
            "Behyaab dashboard",
            "Workspace",
            "Owner",
            "Collections &amp; data",
            "Language models",
            "Search &amp; ask",
            "Sign out",
            "/lang/fa?next=/dashboard",
        ):
            assert text in dashboard.text
        assert "داشبورد بهیاب" not in dashboard.text

        users_page = client.get("/dashboard/users")
        assert users_page.status_code == 200
        for text in ("Workspace users", "Admin", "Role", "Back to dashboard"):
            assert text in users_page.text

        empty = client.get("/dashboard/collections")
        assert "No collections yet." in empty.text
        assert "Create new collection" in empty.text
        blank = client.post("/dashboard/collections", data={"name": "   "})
        assert blank.status_code == 400
        assert "Collection name must be between 1 and 200 characters." in blank.text

        created = client.post(
            "/dashboard/collections",
            data={"name": "English parts"},
            follow_redirects=False,
        )
        assert created.status_code == 303
        collection_id = created.headers["location"].split("?")[0].rsplit("/", 1)[-1]
        detail = client.get(f"/dashboard/collections/{collection_id}")
        for text in (
            "Field mapping",
            "No fields yet.",
            "Import data from CSV / XLSX",
            "Indexing job status",
        ):
            assert text in detail.text

        jobs = client.get("/dashboard/jobs")
        for text in ("Job status", "Status summary", "No jobs yet."):
            assert text in jobs.text

        providers = client.get("/dashboard/providers")
        for text in (
            "Language models",
            "Fallback order",
            "Cloud model (OpenAI-compatible)",
            "Local model (Ollama / llama.cpp)",
            "Save model settings",
            "When enabled, the user query and retrieved source text are sent",
        ):
            assert text in providers.text
        bad_order = client.post("/dashboard/providers", data={"order": "bogus"})
        assert bad_order.status_code == 400
        assert "Fallback order is invalid." in bad_order.text

        playground = client.get("/dashboard/playground")
        for text in (
            "Search &amp; chat playground",
            "Run a test",
            "Mode",
            "Question",
            "Run",
        ):
            assert text in playground.text
        bad_mode = client.post(
            "/dashboard/playground",
            data={
                "collection_id": collection_id,
                "mode": "bogus",
                "query": "regulator",
            },
        )
        assert bad_mode.status_code == 400
        assert "Invalid run mode." in bad_mode.text

        crawler = client.get("/dashboard/crawler")
        for text in (
            "Website crawler",
            "Add crawler source",
            "No crawler sources yet.",
            "Site start URL",
        ):
            assert text in crawler.text
        bad_schedule = client.post(
            "/dashboard/crawler/sources",
            data={
                "collection_id": collection_id,
                "start_url": "https://example.com/",
                "schedule_minutes": "abc",
            },
        )
        assert bad_schedule.status_code == 400
        assert (
            "Sync interval must be an integer between 1 and 10080 minutes."
            in bad_schedule.text
        )

        client.cookies.clear()
        for name, value in admin_cookies.items():
            client.cookies.set(name, value)
        client.cookies.set(LANG_COOKIE, "en")
        forbidden = client.get("/dashboard/users")
        assert forbidden.status_code == 403
        assert "Access denied" in forbidden.text
        assert '<html lang="en" dir="ltr">' in forbidden.text

    def test_english_widget_seller_and_loader(self, client, conn, workspace):
        workspace_id, _ = workspace
        collection_id = conn.execute(
            "INSERT INTO collections (workspace_id, name) VALUES (%s, %s) RETURNING id",
            (workspace_id, "English <b>collection</b>"),
        ).fetchone()[0]

        english = client.get(f"/widget/{collection_id}?lang=en")
        assert english.status_code == 200
        assert '<html lang="en" dir="ltr">' in english.text
        for text in (
            "Search and cited answers in this collection",
            "New chat",
            "Error communicating with the server.",
            "?lang=fa",
        ):
            assert text in english.text
        assert "English &lt;b&gt;collection&lt;/b&gt;" in english.text
        assert "__T_" not in english.text and "__TEXT_JSON__" not in english.text

        persian = client.get(f"/widget/{collection_id}")
        assert '<html lang="fa" dir="rtl">' in persian.text
        assert "جست‌وجو" in persian.text

        loader = client.get("/widget.js")
        assert "data-lang" in loader.text
        assert '"?lang=en"' in loader.text
        assert "frame.lang = lang" in loader.text

        seller = client.get(f"/seller/{collection_id}?lang=en")
        assert seller.status_code == 200
        assert '<html lang="en" dir="ltr">' in seller.text
        assert "Enter a part name, part number or specification." in seller.text
        assert "Project roadmap" in seller.text

        page = render_seller_page(
            uuid4(),
            "regulator",
            [
                SearchResult(
                    id=uuid4(),
                    external_id="SKU-1",
                    fields={
                        "name": "Regulator",
                        "part_code": "78L05",
                        "shelf": "B-14",
                        "purchase_price": 4000,
                    },
                    score=1.0,
                )
            ],
            "seller",
            "en",
        )
        assert 'lang="en" dir="ltr"' in page
        for label in (
            "Part name",
            "Part number",
            "Shelf",
            "Purchase price",
            "Sale price",
        ):
            assert f"<th>{label}</th>" in page
        assert "4,000 Toman" in page
        assert "6,000 Toman" in page
        assert "1 result" in page
