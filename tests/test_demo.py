"""Tests for the public demo landing site (P8.5)."""

from __future__ import annotations

import os

import psycopg
import pytest
from fastapi.testclient import TestClient

from behyaab.db import apply_migrations, get_db
from behyaab.demo import find_demo_collections, render_demo_page
from behyaab.main import create_app

TEST_DB_URL = os.environ.get("BEHYAAB_TEST_DATABASE_URL")
requires_db = pytest.mark.skipif(
    not TEST_DB_URL, reason="BEHYAAB_TEST_DATABASE_URL is not set"
)


def test_render_demo_page_links_and_bilingual():
    collections = {"seller": "seller-id", "customer": "customer-id"}
    fa = render_demo_page("fa", collections)
    assert '<html lang="fa" dir="rtl">' in fa
    assert "سایت دمو" in fa
    assert "/seller/seller-id?q=" in fa
    assert "/seller/customer-id?q=LM2596&amp;role=customer" in fa
    assert 'href="/directory"' in fa
    assert 'href="/dashboard"' in fa
    assert 'href="/widget.js"' in fa
    assert 'href="/docs"' in fa
    assert 'href="/roadmap"' in fa
    assert 'href="/lang/en?next=/demo"' in fa

    en = render_demo_page("en", collections)
    assert '<html lang="en" dir="ltr">' in en
    assert "Demo site" in en
    assert "Open parts search" in en
    assert 'href="/lang/fa?next=/demo"' in en

    empty = render_demo_page("en", {})
    assert "/seller/" not in empty
    assert "City business directory" in empty


@requires_db
class TestDemoEndpoint:
    @pytest.fixture(scope="class", autouse=True)
    @staticmethod
    def migrated_db():
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            apply_migrations(conn)

    @pytest.fixture(autouse=True)
    def cleanup(self):
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            conn.execute(
                "DELETE FROM workspaces WHERE name IN"
                " ('demo-electronics', 'customer-electronics')"
            )
        yield
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            conn.execute(
                "DELETE FROM workspaces WHERE name IN"
                " ('demo-electronics', 'customer-electronics')"
            )

    def test_demo_page_lists_live_demo_collections(self):
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            for workspace_name, collection_name in (
                ("demo-electronics", "sample-parts"),
                ("customer-electronics", "parts"),
            ):
                workspace_id = conn.execute(
                    "INSERT INTO workspaces (name) VALUES (%s) RETURNING id",
                    (workspace_name,),
                ).fetchone()[0]
                conn.execute(
                    "INSERT INTO collections (workspace_id, name) VALUES (%s, %s)",
                    (workspace_id, collection_name),
                )
            links = find_demo_collections(conn)
            assert set(links) == {"seller", "customer"}

        app = create_app()

        def override_get_db():
            with psycopg.connect(TEST_DB_URL, autocommit=True) as connection:
                yield connection

        app.dependency_overrides[get_db] = override_get_db
        with TestClient(app) as client:
            response = client.get("/demo?lang=en")
            assert response.status_code == 200
            assert response.headers["cache-control"] == "no-store"
            assert "Demo site" in response.text
            assert f"/seller/{links['seller']}?q=" in response.text
            assert f"/seller/{links['customer']}?q=LM2596" in response.text

            persian = client.get("/demo")
            assert persian.status_code == 200
            assert '<html lang="fa" dir="rtl">' in persian.text
