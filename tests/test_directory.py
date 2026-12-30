"""Tests for the synthetic city business directory demo (P8.1)."""

from __future__ import annotations

import os
import uuid
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from behyaab.answers import AnswerPayload, AnswerSource
from behyaab.db import apply_migrations, get_db
from behyaab.directory import (
    DEMO_WORKSPACE,
    find_demo_collection,
    load_listings,
    render_directory_page,
    seed_directory,
)
from behyaab.fallback import FallbackGenerator
from behyaab.generation import GenerationResult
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


class FakeProvider:
    provider = "cloud"
    model_id = "fake/cloud"

    def __init__(
        self, text: str = "برای غذای دریایی، باغ بهار شعبه شمال [1] پیشنهاد می‌شود."
    ):
        self.text = text
        self.calls: list[list[Any]] = []

    def generate(self, messages, *, max_tokens=None, temperature=0.0):
        self.calls.append(list(messages))
        return GenerationResult(
            text=self.text,
            model=self.model_id,
            prompt_tokens=10,
            completion_tokens=5,
            total_tokens=15,
        )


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


def test_render_directory_recommendation_is_escaped_cited_and_above_results():
    source = AnswerSource(
        index=1,
        id=uuid.UUID("11111111-1111-1111-1111-111111111111"),
        external_id="biz-a",
        score=0.9,
        fields=LISTINGS[0],
    )
    recommendation = AnswerPayload(
        query="ناهار سنتی",
        status="ok",
        answer="<b>باغ بهار</b> [1] گزینه مناسب است؛ [2] نامعتبر.",
        provider="cloud",
        citations=[source],
        sources=[source],
    )
    page = render_directory_page(
        "ناهار سنتی",
        [LISTINGS[0], LISTINGS[1]],
        ["رستوران", "کافه"],
        ["مرکز شهر"],
        lang="fa",
        recommendation=recommendation,
    )
    assert "<b>باغ بهار</b>" not in page
    assert "&lt;b&gt;باغ بهار&lt;/b&gt;" in page
    assert '<a class="cite" href="#result-1">[۱]</a>' in page
    assert "[2]" in page
    assert 'id="result-1"' in page
    assert 'id="result-2"' in page
    assert '<span class="rank">[۱]</span>' in page
    assert page.index('class="recommendation"') < page.index('class="count"')
    assert page.index('class="count"') < page.index('id="result-1"')

    english = render_directory_page(
        "lunch",
        [LISTINGS[0]],
        ["رستوران"],
        ["مرکز شهر"],
        lang="en",
        recommendation=recommendation,
    )
    assert "Short recommendation" in english
    assert "Based on the numbered sources below" in english
    assert '<a class="cite" href="#result-1">[1]</a>' in english


def test_render_directory_recommendation_highlights_unsupported_sentences():
    source = AnswerSource(
        index=1,
        id=uuid.UUID("11111111-1111-1111-1111-111111111111"),
        external_id="biz-a",
        score=0.9,
        fields=LISTINGS[0],
    )
    recommendation = AnswerPayload(
        query="ناهار سنتی",
        status="ok",
        answer="باغ بهار در مرکز شهر است [1]. باغ بهار پارکینگ دارد [1].",
        provider="cloud",
        citations=[source],
        sources=[source],
        verification=[
            {
                "sentence_index": 0,
                "text": "باغ بهار در مرکز شهر است [1].",
                "verdict": "supported",
            },
            {
                "sentence_index": 1,
                "text": "باغ بهار پارکینگ دارد [1].",
                "verdict": "not_entailed",
            },
        ],
    )
    page = render_directory_page(
        "ناهار سنتی",
        [LISTINGS[0]],
        ["رستوران"],
        ["مرکز شهر"],
        lang="fa",
        recommendation=recommendation,
    )
    assert 'class="sentence sentence-unsupported"' in page
    assert "پشتیبانی‌نشده" in page
    assert '<a class="cite" href="#result-1">[۱]</a>' in page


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

    def test_directory_recommendation_is_cited_above_results_and_recorded(
        self, conn, embedder, client
    ):
        seed_directory(conn, embedder, LISTINGS)
        provider = FakeProvider()
        client.app.state.fallback_generator = FallbackGenerator(cloud=provider)

        searched = client.get("/directory", params={"q": "غذای دریایی"})
        assert searched.status_code == 200
        assert "باغ بهار شعبه شمال" in searched.text
        assert 'class="recommendation"' in searched.text
        assert "پیشنهاد کوتاه" in searched.text
        assert '<a class="cite" href="#result-1">[۱]</a>' in searched.text
        assert 'id="result-1"' in searched.text
        assert searched.text.index('class="recommendation"') < searched.text.index(
            'class="grid"'
        )
        assert len(provider.calls) == 1
        prompt = "\n".join(message.content for message in provider.calls[0])
        assert "غذای دریایی" in prompt
        assert "[1]" in prompt
        assert "باغ بهار شعبه شمال" in prompt
        usage = conn.execute(
            "SELECT provider, model, total_tokens FROM llm_usage"
        ).fetchall()
        assert usage == [("cloud", "fake/cloud", 15)]

        # Uncited or refusing answers are hidden; results stay visible.
        provider.text = "نمی‌دانم"
        refused = client.get("/directory", params={"q": "غذای دریایی"})
        assert refused.status_code == 200
        assert "باغ بهار شعبه شمال" in refused.text
        assert 'class="recommendation"' not in refused.text

        # No configured provider and no results: results-only, no recommendation.
        client.app.state.fallback_generator = FallbackGenerator()
        results_only = client.get("/directory", params={"q": "غذای دریایی"})
        assert results_only.status_code == 200
        assert "باغ بهار شعبه شمال" in results_only.text
        assert 'class="recommendation"' not in results_only.text
        empty = client.get("/directory", params={"q": "zzzznotfound"})
        assert empty.status_code == 200
        assert 'class="recommendation"' not in empty.text
        assert client.get("/directory", params={"q": "غذای دریایی"}).status_code == 200
