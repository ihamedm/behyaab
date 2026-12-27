"""Tests for the synthetic city business directory demo (P8.1)."""

from __future__ import annotations

import os
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from behyaab.db import apply_migrations, get_db
from behyaab.directory import (
    DEMO_WORKSPACE,
    find_demo_collection,
    load_listings,
    render_directory_page,
    seed_directory,
)
from behyaab.main import create_app

TEST_DB_URL = os.environ.get("BEHYAAB_TEST_DATABASE_URL")
requires_db = pytest.mark.skipif(
    not TEST_DB_URL, reason="BEHYAAB_TEST_DATABASE_URL is not set"
)

LISTINGS = [
    {
        "id": "biz-a",
        "name": "باغ بهار",
        "category": "رستوران",
        "neighborhood": "مرکز شهر",
        "services": ["غذای سنتی", "کباب"],
        "description": "رستوران باغ بهار در مرکز شهر با غذای سنتی.",
        "address": "مرکز شهر، خیابان اصلی",
        "phone": "026-5550001",
        "rating": 4.2,
        "price_range": "متوسط",
    },
    {
        "id": "biz-b",
        "name": "کافه <script>alert(1)</script>",
        "category": "کافه",
        "neighborhood": "خیابان امام",
        "services": ["قهوه"],
        "description": "کافه در خیابان امام",
        "address": "خیابان امام",
        "phone": "026-5550002",
        "rating": 3.8,
        "price_range": "اقتصادی",
    },
    {
        "id": "biz-c",
        "name": "باغ بهار شعبه شمال",
        "category": "رستوران",
        "neighborhood": "ناحیه شمالی",
        "services": ["غذای دریایی"],
        "description": "رستوران با غذای دریایی در ناحیه شمالی",
        "address": "ناحیه شمالی، بلوار آزادی",
        "phone": "026-5550003",
        "rating": 4.7,
        "price_range": "لوکس",
    },
]


class FakeEmbedder:
    model_id = "fake/directory-model"
    dimensions = 3

    def __init__(self):
        self.embedded_docs = 0

    def embed_documents(self, texts):
        self.embedded_docs += len(texts)
        return [[1.0, 0.0, 0.0] for _ in texts]

    def embed_query(self, text):
        return [1.0, 0.0, 0.0]


def test_load_listings_reads_bundled_synthetic_corpus():
    listings = load_listings()
    assert len(listings) == 180
    assert len({item["category"] for item in listings}) == 12
    assert len({item["neighborhood"] for item in listings}) == 8


def test_render_directory_page_escapes_html_and_localizes():
    fields = {
        **LISTINGS[0],
        "name": 'رستوران <img src=x onerror=alert(1)> "ویژه"',
    }
    page = render_directory_page(
        '<script>alert("q")</script>',
        [fields],
        ["رستوران"],
        ["مرکز شهر"],
        "رستوران",
        "مرکز شهر",
        total_count=1,
        lang="fa",
    )
    assert '<html lang="fa" dir="rtl">' in page
    assert "<script>alert" not in page
    assert "&lt;script&gt;alert(&quot;q&quot;)&lt;/script&gt;" in page
    assert "<img" not in page
    assert "&lt;img src=x onerror=alert(1)&gt;" in page
    assert '<option value="رستوران" selected>رستوران</option>' in page
    assert '<option value="مرکز شهر" selected>مرکز شهر</option>' in page
    assert "۴.۲" in page
    assert "غذای سنتی، کباب" in page

    english = render_directory_page(
        "lunch",
        [LISTINGS[0]],
        ["رستوران"],
        ["مرکز شهر"],
        lang="en",
    )
    assert '<html lang="en" dir="ltr">' in english
    assert "City business directory" in english
    assert "All categories" in english
    assert "1 result" in english

    unconfigured = render_directory_page("", None, [], [], configured=False)
    assert "python -m behyaab.directory seed" in unconfigured


@requires_db
class TestDirectoryDatabase:
    @pytest.fixture(scope="class", autouse=True)
    @staticmethod
    def migrated_db():
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            apply_migrations(conn)

    @staticmethod
    def _cleanup() -> None:
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            conn.execute("DELETE FROM workspaces WHERE name = %s", (DEMO_WORKSPACE,))

    @pytest.fixture(autouse=True)
    def clean_workspace(self):
        self._cleanup()
        yield
        self._cleanup()

    @pytest.fixture()
    def conn(self):
        with psycopg.connect(TEST_DB_URL, autocommit=True) as connection:
            yield connection

    @pytest.fixture()
    def embedder(self):
        return FakeEmbedder()

    @pytest.fixture()
    def client(self, embedder):
        app = create_app(embedder=embedder)

        def override_get_db():
            with psycopg.connect(TEST_DB_URL, autocommit=True) as connection:
                yield connection

        app.dependency_overrides[get_db] = override_get_db
        with TestClient(app) as test_client:
            yield test_client

    @staticmethod
    def _counts(conn: psycopg.Connection, collection_id: str) -> tuple[int, int, int]:
        return tuple(
            conn.execute(
                "SELECT (SELECT count(*) FROM items WHERE collection_id = %s),"
                " (SELECT count(*) FROM chunks c JOIN items i ON i.id = c.item_id"
                "  WHERE i.collection_id = %s),"
                " (SELECT count(*) FROM vectors v JOIN chunks c ON c.id = v.chunk_id"
                "  JOIN items i ON i.id = c.item_id WHERE i.collection_id = %s)",
                (collection_id, collection_id, collection_id),
            ).fetchone()
        )

    @staticmethod
    def _fields(conn: psycopg.Connection, collection_id: str) -> dict[str, Any]:
        rows = conn.execute(
            "SELECT name, filterable, searchable, restricted FROM collection_fields"
            " WHERE collection_id = %s",
            (collection_id,),
        ).fetchall()
        return {row[0]: row[1:] for row in rows}

    def test_seed_directory_is_idempotent_and_reindexes_changes(self, conn, embedder):
        collection_id = seed_directory(conn, embedder, LISTINGS)
        assert find_demo_collection(conn) is not None
        assert self._counts(conn, collection_id) == (3, 3, 3)
        assert embedder.embedded_docs == 3
        fields = self._fields(conn, collection_id)
        assert fields["category"] == (True, True, False)
        assert fields["neighborhood"] == (True, True, False)
        assert fields["description"] == (False, True, False)

        seed_directory(conn, embedder, LISTINGS)
        assert self._counts(conn, collection_id) == (3, 3, 3)
        assert embedder.embedded_docs == 3

        changed = [dict(item) for item in LISTINGS]
        changed[0]["description"] = "رستوران باغ بهار با منوی جدید"
        seed_directory(conn, embedder, changed)
        assert self._counts(conn, collection_id) == (3, 3, 3)
        assert embedder.embedded_docs == 4
        text = conn.execute(
            "SELECT c.text FROM chunks c JOIN items i ON i.id = c.item_id"
            " WHERE i.collection_id = %s AND i.external_id = 'biz-a'",
            (collection_id,),
        ).fetchone()[0]
        assert "منوی جدید" in text

    def test_directory_page_browses_filters_and_searches(self, conn, embedder, client):
        seed_directory(conn, embedder, LISTINGS)

        landing = client.get("/directory")
        assert landing.status_code == 200
        assert '<html lang="fa" dir="rtl">' in landing.text
        assert "باغ بهار شعبه شمال" in landing.text
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in landing.text
        assert "<script>alert(1)</script>" not in landing.text
        assert '<option value="رستوران">رستوران</option>' in landing.text
        assert '<option value="ناحیه شمالی">ناحیه شمالی</option>' in landing.text
        assert landing.text.index("باغ بهار شعبه شمال") < landing.text.index(
            ">باغ بهار</h2>"
        )

        filtered = client.get(
            "/directory",
            params={"category": "رستوران", "neighborhood": "ناحیه شمالی"},
        )
        assert filtered.status_code == 200
        assert "باغ بهار شعبه شمال" in filtered.text
        assert ">باغ بهار</h2>" not in filtered.text
        assert "کافه" not in filtered.text.split("</form>")[1]
        assert 'value="رستوران" selected' in filtered.text
        assert 'value="ناحیه شمالی" selected' in filtered.text

        searched = client.get(
            "/directory",
            params={
                "q": "غذای دریایی",
                "category": "رستوران",
                "neighborhood": "ناحیه شمالی",
            },
        )
        assert searched.status_code == 200
        assert "باغ بهار شعبه شمال" in searched.text
        assert ">باغ بهار</h2>" not in searched.text

        english = client.get("/directory", params={"lang": "en"})
        assert english.status_code == 200
        assert '<html lang="en" dir="ltr">' in english.text
        assert "City business directory" in english.text
        assert "All areas" in english.text

        assert client.get("/directory", params={"q": "x" * 2001}).status_code == 422
