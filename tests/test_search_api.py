"""Integration tests for vector search with filters against Postgres.

Skipped unless BEHYAAB_TEST_DATABASE_URL points at a disposable database.
"""

import json
import os
import uuid
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from behyaab.api_keys import create_api_key
from behyaab.db import apply_migrations, get_db
from behyaab.main import create_app
from behyaab.search import (
    RRF_K,
    SearchRequest,
    SearchResult,
    _lexical_search,
    _rrf_fuse,
    execute_search,
)

TEST_DB_URL = os.environ.get("BEHYAAB_TEST_DATABASE_URL")
requires_db = pytest.mark.skipif(
    not TEST_DB_URL, reason="BEHYAAB_TEST_DATABASE_URL is not set"
)


class FakeEmbedder:
    model_id = "fake/model"
    dimensions = 3

    def __init__(self):
        self.queries: list[str] = []

    def embed_documents(self, texts):
        raise AssertionError("search must only embed queries")

    def embed_query(self, text):
        self.queries.append(text)
        return [1.0, 0.0, 0.0]


def test_search_request_strips_query_and_validates_fields():
    request = SearchRequest.model_validate(
        {
            "query": "  رگولاتور  ",
            "filters": {"price": 100},
            "limit": 5,
            "mode": "lexical",
        }
    )
    assert request.query == "رگولاتور"
    assert request.filters == {"price": 100}
    assert request.mode == "lexical"
    assert request.rerank is False
    assert request.rewrite is True
    default = SearchRequest.model_validate({"query": "x"})
    assert default.mode == "hybrid"
    assert default.rerank is False
    assert default.rewrite is True
    assert SearchRequest.model_validate({"query": "x", "rerank": True}).rerank is True
    assert (
        SearchRequest.model_validate({"query": "x", "rewrite": False}).rewrite is False
    )
    for bad in (
        {"query": "   "},
        {"query": ""},
        {"query": "x", "limit": 0},
        {"query": "x", "limit": 101},
        {"query": "x", "filters": {"price": [100]}},
        {"query": "x", "mode": "fuzzy"},
    ):
        with pytest.raises(ValidationError):
            SearchRequest.model_validate(bad)


def test_weighted_rrf_fusion_uses_weights_and_skips_zero_weight_lists():
    def result(name):
        return SearchResult(
            id=uuid.uuid5(uuid.NAMESPACE_DNS, name),
            external_id=name,
            fields={},
            score=0.0,
        )

    vector = [result("vector-first"), result("shared")]
    lexical = [result("lexical-first"), result("shared")]
    equal = _rrf_fuse([vector, lexical], 10)
    assert [row.external_id for row in equal] == [
        "shared",
        "vector-first",
        "lexical-first",
    ]
    assert equal[0].score == pytest.approx(2 / (RRF_K + 2))

    weighted = _rrf_fuse([vector, lexical], 10, [2.0, 1.0])
    assert [row.external_id for row in weighted] == [
        "shared",
        "vector-first",
        "lexical-first",
    ]
    assert weighted[1].score == pytest.approx(2.0 / (RRF_K + 1))

    lexical_only = _rrf_fuse([vector, lexical], 1, [0.0, 1.0])
    assert [row.external_id for row in lexical_only] == ["lexical-first"]
    assert lexical_only[0].score == pytest.approx(1 / (RRF_K + 1))

    with pytest.raises(ValueError):
        _rrf_fuse([vector, lexical], 10, [1.0])
    with pytest.raises(ValueError):
        _rrf_fuse([vector, lexical], 10, [-1.0, 1.0])

    with pytest.raises(ValueError, match="unknown lexical method"):
        _lexical_search(
            None, uuid.uuid4(), SearchRequest(query="x"), set(), 10, "bogus"
        )


@requires_db
class TestSearchDatabase:
    @pytest.fixture(scope="class", autouse=True)
    @staticmethod
    def migrated_db():
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            apply_migrations(conn)

    @pytest.fixture()
    def conn(self):
        with psycopg.connect(TEST_DB_URL, autocommit=True) as connection:
            yield connection

    @pytest.fixture()
    def client(self):
        app = create_app(embedder=FakeEmbedder())

        def override_get_db():
            with psycopg.connect(TEST_DB_URL, autocommit=True) as connection:
                yield connection

        app.dependency_overrides[get_db] = override_get_db
        with TestClient(app) as test_client:
            yield test_client

    @staticmethod
    def _collection(conn, fields=()) -> str:
        workspace_id = conn.execute(
            "INSERT INTO workspaces (name) VALUES (gen_random_uuid()::text) RETURNING id"
        ).fetchone()[0]
        collection_id = conn.execute(
            "INSERT INTO collections (workspace_id, name)"
            " VALUES (%s, gen_random_uuid()::text) RETURNING id",
            (workspace_id,),
        ).fetchone()[0]
        default_fields = [
            ("name", "text", True, False, True, False),
            ("price", "number", False, True, True, False),
            ("category", "text", False, True, True, False),
            ("secret", "text", True, True, True, True),
            ("note", "text", False, False, False, False),
        ]
        for ordinal, (
            name,
            field_type,
            searchable,
            filterable,
            returned,
            restricted,
        ) in enumerate(fields or default_fields, start=1):
            conn.execute(
                "INSERT INTO collection_fields"
                " (collection_id, name, field_type, searchable, filterable,"
                " returned, restricted, ordinal)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    collection_id,
                    name,
                    field_type,
                    searchable,
                    filterable,
                    returned,
                    restricted,
                    ordinal,
                ),
            )
        return str(collection_id)

    @staticmethod
    def _chunk(
        conn,
        item_id,
        vector: list[float],
        *,
        model: str = "fake/model",
        chunk_index: int = 0,
        text: str | None = None,
    ):
        chunk_id = conn.execute(
            "INSERT INTO chunks (item_id, chunk_index, text) VALUES (%s, %s, %s)"
            " RETURNING id",
            (item_id, chunk_index, str(item_id) if text is None else text),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO vectors (chunk_id, model, embedding)"
            " VALUES (%s, %s, %s::vector)",
            (chunk_id, model, json.dumps(vector)),
        )

    @staticmethod
    def _authorize(client, conn, collection_id: str, scopes=("search",)) -> None:
        workspace_id = conn.execute(
            "SELECT workspace_id FROM collections WHERE id = %s", (collection_id,)
        ).fetchone()[0]
        _, token = create_api_key(conn, workspace_id, "test", list(scopes))
        client.headers["X-API-Key"] = token

    @staticmethod
    def _text_chunk(conn, item_id, text: str, *, chunk_index: int = 0):
        return conn.execute(
            "INSERT INTO chunks (item_id, chunk_index, text) VALUES (%s, %s, %s)"
            " RETURNING id",
            (item_id, chunk_index, text),
        ).fetchone()[0]

    @classmethod
    def _lexical_item(
        cls,
        conn,
        collection_id: str,
        external_id: str,
        fields: dict[str, Any],
        text: str,
    ):
        item_id = conn.execute(
            "INSERT INTO items (collection_id, external_id, fields)"
            " VALUES (%s, %s, %s) RETURNING id",
            (collection_id, external_id, json.dumps(fields)),
        ).fetchone()[0]
        cls._text_chunk(conn, item_id, text)
        return item_id

    @classmethod
    def _item(
        cls,
        conn,
        collection_id: str,
        external_id: str,
        fields: dict[str, Any],
        vector: list[float],
        *,
        model: str = "fake/model",
        text: str | None = None,
    ):
        item_id = conn.execute(
            "INSERT INTO items (collection_id, external_id, fields)"
            " VALUES (%s, %s, %s) RETURNING id",
            (collection_id, external_id, json.dumps(fields)),
        ).fetchone()[0]
        cls._chunk(conn, item_id, vector, model=model, text=text)
        return item_id

    def test_vector_search_orders_scores_filters_and_hides_fields(self, client, conn):
        collection_id = self._collection(conn)
        sku1_id = self._item(
            conn,
            collection_id,
            "SKU-1",
            {
                "name": "رگولاتور",
                "price": 100,
                "category": "eq",
                "secret": "s",
                "note": "n",
            },
            [1.0, 0.0, 0.0],
        )
        self._chunk(conn, sku1_id, [0.0, 1.0, 0.0], chunk_index=1)
        self._item(
            conn,
            collection_id,
            "SKU-2",
            {"name": "منبع", "price": 200, "category": "eq"},
            [0.8, 0.6, 0.0],
        )
        self._item(
            conn,
            collection_id,
            "SKU-3",
            {"name": "خازن", "price": 300, "category": "other"},
            [0.0, 1.0, 0.0],
        )
        self._item(
            conn,
            collection_id,
            "SKU-4",
            {"name": "رگولاتور دیگر", "price": 400, "category": "eq"},
            [1.0, 0.0, 0.0],
            model="other/model",
        )
        self._authorize(client, conn, collection_id)
        url = f"/collections/{collection_id}/search"

        response = client.post(url, json={"query": "رگولاتور", "mode": "vector"})
        assert response.status_code == 200
        results = response.json()
        assert [row["external_id"] for row in results] == ["SKU-1", "SKU-2", "SKU-3"]
        assert results[0]["score"] == pytest.approx(1.0)
        assert results[1]["score"] == pytest.approx(0.8)
        assert results[2]["score"] == pytest.approx(0.0)
        assert results[0]["fields"] == {
            "name": "رگولاتور",
            "price": 100,
            "category": "eq",
        }
        assert client.app.state.embedder.queries == ["رگولاتور"]

        limited = client.post(
            url, json={"query": "رگولاتور", "mode": "vector", "limit": 2}
        )
        assert limited.status_code == 200
        assert [row["external_id"] for row in limited.json()] == ["SKU-1", "SKU-2"]

        filtered = client.post(
            url,
            json={"query": "رگولاتور", "mode": "vector", "filters": {"category": "eq"}},
        )
        assert filtered.status_code == 200
        assert [row["external_id"] for row in filtered.json()] == ["SKU-1", "SKU-2"]

        exact = client.post(
            url,
            json={
                "query": "رگولاتور",
                "mode": "vector",
                "filters": {"category": "eq", "price": 100},
            },
        )
        assert exact.status_code == 200
        assert [row["external_id"] for row in exact.json()] == ["SKU-1"]

    def test_search_validates_filters_body_and_collection(self, client, conn):
        collection_id = self._collection(
            conn, fields=[("name", "text", True, False, True, False)]
        )
        self._authorize(client, conn, collection_id)
        url = f"/collections/{collection_id}/search"

        assert client.post(url, json={"query": "x", "mode": "vector"}).json() == []
        for filters in (
            {"name": "x"},
            {"unknown": "x"},
            {"secret": "x"},
        ):
            response = client.post(url, json={"query": "x", "filters": filters})
            assert response.status_code == 422

        assert client.post(url, json={"query": "   "}).status_code == 422
        assert client.post(url, json={"query": "x", "limit": 0}).status_code == 422
        assert (
            client.post(
                f"/collections/{uuid.uuid4()}/search", json={"query": "x"}
            ).status_code
            == 404
        )

    def test_lexical_search_words_trigrams_codes_filters_and_field_hiding(
        self, client, conn
    ):
        collection_id = self._collection(
            conn,
            fields=[
                ("name", "text", True, False, True, False),
                ("part_code", "code", True, False, True, False),
                ("category", "text", False, True, True, False),
                ("secret_code", "code", True, False, True, True),
                ("secret_note", "text", True, False, True, True),
            ],
        )
        self._lexical_item(
            conn,
            collection_id,
            "SKU-1",
            {
                "name": "رگولاتور ولتاژ",
                "part_code": "LM2596",
                "category": "eq",
                "secret_code": "TOP-SECRET",
                "secret_note": "top-secret-note",
            },
            "رگولاتور ولتاژ",
        )
        self._lexical_item(
            conn,
            collection_id,
            "SKU-2",
            {"name": "دیود شاتکی", "part_code": "1N5819", "category": "eq"},
            "دیود شاتکی",
        )
        self._lexical_item(
            conn,
            collection_id,
            "SKU-3",
            {"name": "رگولاتور دیگر", "part_code": "AMS1117", "category": "other"},
            "رگولاتور دیگر",
        )
        self._lexical_item(
            conn,
            collection_id,
            "SKU-4",
            {"name": "خازن", "part_code": "NE555", "category": "other"},
            "خازن",
        )
        self._authorize(client, conn, collection_id)
        url = f"/collections/{collection_id}/search"

        def search(query, **extra):
            response = client.post(
                url, json={"query": query, "mode": "lexical", **extra}
            )
            assert response.status_code == 200
            return response.json()

        words = search("رگولاتور ولتاژ")
        assert words[0]["external_id"] == "SKU-1"
        assert words[0]["score"] > words[1]["score"] > 0
        assert words[0]["fields"] == {
            "name": "رگولاتور ولتاژ",
            "part_code": "LM2596",
            "category": "eq",
        }

        typo = search("رگلاتور")
        assert "SKU-1" in [row["external_id"] for row in typo]

        arabic_variant = search("ديود")
        assert [row["external_id"] for row in arabic_variant] == ["SKU-2"]

        exact_code = search("lm2596")
        assert [row["external_id"] for row in exact_code] == ["SKU-1"]
        mixed = search("رگولاتور LM2596")
        assert mixed[0]["external_id"] == "SKU-1"

        fuzzy_code = search("LM2595")
        assert "SKU-1" in [row["external_id"] for row in fuzzy_code]

        filtered = search("رگولاتور", filters={"category": "other"})
        assert filtered == [
            {
                "id": filtered[0]["id"],
                "external_id": "SKU-3",
                "fields": {
                    "name": "رگولاتور دیگر",
                    "part_code": "AMS1117",
                    "category": "other",
                },
                "score": filtered[0]["score"],
            }
        ]
        limited = search("رگولاتور", limit=1)
        assert len(limited) == 1
        assert limited[0]["external_id"] in {"SKU-1", "SKU-3"}

        assert search("TOP-SECRET") == []
        assert client.app.state.embedder.queries == []

    def test_vague_persian_numbers_and_latin_codes_in_text(self, client, conn):
        collection_id = self._collection(
            conn,
            fields=[
                ("name", "text", True, False, True, False),
                ("part_code", "code", True, False, True, False),
            ],
        )
        self._lexical_item(
            conn,
            collection_id,
            "SKU-1",
            {
                "name": "رگولاتور ولتاژ خطی 5 ولت 78L05",
                "part_code": "78L05",
            },
            "رگولاتور ولتاژ خطی 5 ولت 78L05",
        )
        self._lexical_item(
            conn,
            collection_id,
            "SKU-2",
            {
                "name": "خازن الکترولیتی 470 میکروفاراد",
                "part_code": "CAP-470",
            },
            "خازن الکترولیتی 470 میکروفاراد",
        )
        self._lexical_item(
            conn,
            collection_id,
            "SKU-3",
            {"name": "رگولاتور LDO 5 ولت", "part_code": "AMS1117-5.0"},
            "رگولاتور LDO 5 ولت AMS1117-5.0",
        )
        self._lexical_item(
            conn,
            collection_id,
            "SKU-4",
            {"name": "مبدل کاهنده 12 ولت", "part_code": "LM2596"},
            "مبدل کاهنده 12 ولت LM2596",
        )
        self._authorize(client, conn, collection_id)
        url = f"/collections/{collection_id}/search"

        def search(query):
            response = client.post(url, json={"query": query, "mode": "lexical"})
            assert response.status_code == 200
            return [row["external_id"] for row in response.json()]

        vague = search("رگولاتور پنج ولت")
        assert set(vague[:2]) == {"SKU-1", "SKU-3"}
        assert "SKU-1" in vague

        embedded_code = search("قیمت 78L05. رو بگو")
        assert embedded_code[0] == "SKU-1"
        assert "SKU-2" not in embedded_code

        full_code = search("لطفاً قیمت AMS1117-5.0 رو بگو")
        assert full_code[0] == "SKU-3"

        partial_code = search("قیمت lm2595 رو بگو")
        assert "SKU-4" in partial_code

    def test_lexical_search_validates_filters_mode_and_collection(self, client, conn):
        collection_id = self._collection(
            conn, fields=[("name", "text", True, False, True, False)]
        )
        self._authorize(client, conn, collection_id)
        url = f"/collections/{collection_id}/search"
        for filters in ({"name": "x"}, {"missing": "x"}):
            assert (
                client.post(
                    url,
                    json={"query": "x", "mode": "lexical", "filters": filters},
                ).status_code
                == 422
            )
        assert client.post(url, json={"query": "x", "mode": "bogus"}).status_code == 422
        assert (
            client.post(
                f"/collections/{uuid.uuid4()}/search",
                json={"query": "x", "mode": "lexical"},
            ).status_code
            == 404
        )

    def test_hybrid_rrf_fuses_vector_and_lexical_rankings(self, client, conn):
        collection_id = self._collection(
            conn,
            fields=[
                ("name", "text", True, False, True, False),
                ("part_code", "code", True, False, True, False),
                ("category", "text", False, True, True, False),
                ("secret", "text", True, False, True, True),
            ],
        )
        self._item(
            conn,
            collection_id,
            "SEM-1",
            {
                "name": "منبع تغذیه",
                "part_code": "NE555",
                "category": "eq",
                "secret": "s",
            },
            [1.0, 0.0, 0.0],
            text="منبع تغذیه",
        )
        self._item(
            conn,
            collection_id,
            "CODE-1",
            {
                "name": "رگولاتور",
                "part_code": "LM2596",
                "category": "eq",
                "secret": "s",
            },
            [0.8, 0.6, 0.0],
            text="رگولاتور",
        )
        self._item(
            conn,
            collection_id,
            "TEXT-1",
            {"name": "LM2596 ماژول", "part_code": "AMS1117", "category": "other"},
            [0.0, 1.0, 0.0],
            text="lm2596 ماژول",
        )
        self._authorize(client, conn, collection_id)
        url = f"/collections/{collection_id}/search"

        vector = client.post(url, json={"query": "LM2596", "mode": "vector"})
        assert vector.status_code == 200
        assert [row["external_id"] for row in vector.json()] == [
            "SEM-1",
            "CODE-1",
            "TEXT-1",
        ]
        lexical = client.post(url, json={"query": "LM2596", "mode": "lexical"})
        assert lexical.status_code == 200
        assert [row["external_id"] for row in lexical.json()] == ["CODE-1", "TEXT-1"]
        assert client.app.state.embedder.queries == ["LM2596"]

        hybrid = client.post(url, json={"query": "LM2596"})
        assert hybrid.status_code == 200
        rows = hybrid.json()
        assert [row["external_id"] for row in rows] == ["CODE-1", "TEXT-1", "SEM-1"]
        expected = {
            "CODE-1": 1 / (RRF_K + 2) + 1 / (RRF_K + 1),
            "TEXT-1": 1 / (RRF_K + 3) + 1 / (RRF_K + 2),
            "SEM-1": 1 / (RRF_K + 1),
        }
        for row in rows:
            assert row["score"] == pytest.approx(expected[row["external_id"]])
        assert rows[0]["fields"] == {
            "name": "رگولاتور",
            "part_code": "LM2596",
            "category": "eq",
        }
        assert client.app.state.embedder.queries == ["LM2596", "LM2596"]

        limited = client.post(url, json={"query": "LM2596", "limit": 1})
        assert [row["external_id"] for row in limited.json()] == ["CODE-1"]

        filtered = client.post(
            url, json={"query": "LM2596", "filters": {"category": "other"}}
        )
        assert [row["external_id"] for row in filtered.json()] == ["TEXT-1"]

    def test_rerank_reorders_candidates_and_only_sees_searchable_chunks(
        self, client, conn
    ):
        class FakeReranker:
            model_id = "fake/reranker"

            def __init__(self):
                self.calls = []

            def rerank(self, query, documents):
                docs = list(documents)
                self.calls.append((query, docs))
                return [
                    10.0 if "خازن" in doc else (5.0 if "مطلوب" in doc else 0.0)
                    for doc in docs
                ]

        collection_id = self._collection(conn)
        self._item(
            conn,
            collection_id,
            "SKU-1",
            {
                "name": "رگولاتور ولتاژ",
                "price": 100,
                "category": "eq",
                "secret": "top-secret",
                "note": "n",
            },
            [1.0, 0.0, 0.0],
            text="رگولاتور ولتاژ",
        )
        self._item(
            conn,
            collection_id,
            "SKU-2",
            {
                "name": "رگولاتور مطلوب",
                "price": 200,
                "category": "eq",
                "secret": "top-secret",
                "note": "n",
            },
            [0.8, 0.6, 0.0],
            text="رگولاتور مطلوب",
        )
        self._item(
            conn,
            collection_id,
            "SKU-3",
            {
                "name": "خازن",
                "price": 300,
                "category": "other",
                "secret": "top-secret",
                "note": "n",
            },
            [0.0, 1.0, 0.0],
            text="خازن",
        )
        self._authorize(client, conn, collection_id)
        url = f"/collections/{collection_id}/search"
        fake = FakeReranker()
        client.app.state.reranker = fake

        baseline = client.post(url, json={"query": "رگولاتور", "mode": "hybrid"})
        assert baseline.status_code == 200
        assert fake.calls == []
        baseline_rows = baseline.json()
        assert baseline_rows[0]["external_id"] in {"SKU-1", "SKU-2"}
        assert [row["external_id"] for row in baseline_rows][-1] == "SKU-3"
        assert baseline_rows[-1]["score"] != 10.0

        response = client.post(
            url, json={"query": "رگولاتور", "mode": "hybrid", "rerank": True}
        )
        assert response.status_code == 200
        rows = response.json()
        assert [row["external_id"] for row in rows] == ["SKU-3", "SKU-2", "SKU-1"]
        assert [row["score"] for row in rows] == [10.0, 5.0, 0.0]
        assert rows[0]["fields"] == {
            "name": "خازن",
            "price": 300,
            "category": "other",
        }
        assert len(fake.calls) == 1
        query_sent, documents = fake.calls[0]
        assert query_sent == "رگولاتور"
        assert len(documents) == 3
        assert "رگولاتور ولتاژ" in documents
        assert "رگولاتور مطلوب" in documents
        assert all("top-secret" not in document for document in documents)

        limited = client.post(
            url, json={"query": "رگولاتور", "limit": 1, "rerank": True}
        )
        assert [row["external_id"] for row in limited.json()] == ["SKU-3"]

        lexical = client.post(
            url, json={"query": "رگولاتور", "mode": "lexical", "rerank": True}
        )
        assert lexical.status_code == 200
        assert [row["external_id"] for row in lexical.json()] == ["SKU-2", "SKU-1"]

        vector = client.post(
            url, json={"query": "رگولاتور", "mode": "vector", "rerank": True}
        )
        assert vector.status_code == 200
        assert [row["external_id"] for row in vector.json()] == [
            "SKU-3",
            "SKU-2",
            "SKU-1",
        ]

        with pytest.raises(ValueError, match="reranker is required"):
            execute_search(
                conn,
                uuid.UUID(collection_id),
                SearchRequest(query="رگولاتور", rerank=True),
                lambda: FakeEmbedder(),
                allow_restricted=False,
            )
        with pytest.raises(ValueError, match="rerank_candidates"):
            execute_search(
                conn,
                uuid.UUID(collection_id),
                SearchRequest(query="رگولاتور"),
                lambda: FakeEmbedder(),
                allow_restricted=False,
                reranker=fake,
                rerank_candidates=0,
            )

    def test_query_rewrite_aliases_synonyms_and_disable_flag(self, client, conn):
        collection_id = self._collection(
            conn,
            fields=[("name", "text", True, False, True, False)],
        )
        self._lexical_item(
            conn,
            collection_id,
            "CAP-470",
            {"name": "خازن الکترولیتی 470 میکروفاراد"},
            "خازن الکترولیتی 470 میکروفاراد",
        )
        self._lexical_item(
            conn,
            collection_id,
            "DOC-1",
            {"name": "مطب پزشک عمومی"},
            "مطب پزشک عمومی",
        )
        self._lexical_item(
            conn,
            collection_id,
            "BAKERY-1",
            {"name": "نان و شیرینی سنتی"},
            "نان و شیرینی سنتی",
        )
        self._authorize(client, conn, collection_id)
        url = f"/collections/{collection_id}/search"

        finglish = client.post(
            url,
            json={
                "query": "khazen electroliti microfarad",
                "mode": "lexical",
            },
        )
        assert finglish.status_code == 200
        assert [row["external_id"] for row in finglish.json()] == ["CAP-470"]
        assert client.app.state.embedder.queries == []

        without_rewrite = client.post(
            url,
            json={
                "query": "khazen electroliti microfarad",
                "mode": "lexical",
                "rewrite": False,
            },
        )
        assert without_rewrite.status_code == 200
        assert without_rewrite.json() == []

        synonym = client.post(url, json={"query": "دکتر", "mode": "lexical"})
        assert synonym.status_code == 200
        assert [row["external_id"] for row in synonym.json()] == ["DOC-1"]
        no_synonym = client.post(
            url,
            json={"query": "دکتر", "mode": "lexical", "rewrite": False},
        )
        assert no_synonym.json() == []

        bakery = client.post(url, json={"query": "قنادی سنتی", "mode": "lexical"})
        assert [row["external_id"] for row in bakery.json()] == ["BAKERY-1"]

        vector = client.post(
            url,
            json={"query": "khazen electroliti microfarad", "mode": "vector"},
        )
        assert vector.status_code == 200
        assert client.app.state.embedder.queries[-1] == "خازن الکترولیتی میکروفاراد"
        client.post(
            url,
            json={
                "query": "khazen electroliti microfarad",
                "mode": "vector",
                "rewrite": False,
            },
        )
        assert client.app.state.embedder.queries[-1] == "khazen electroliti microfarad"

        direct = execute_search(
            conn,
            uuid.UUID(collection_id),
            SearchRequest(query="khazen electroliti microfarad", mode="lexical"),
            lambda: FakeEmbedder(),
            allow_restricted=False,
            query_rewrite=False,
        )
        assert direct == []
