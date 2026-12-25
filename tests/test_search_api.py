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

from behyaab.db import apply_migrations, get_db
from behyaab.main import create_app
from behyaab.search import SearchRequest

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
        {"query": "  رگولاتور  ", "filters": {"price": 100}, "limit": 5}
    )
    assert request.query == "رگولاتور"
    assert request.filters == {"price": 100}
    for bad in (
        {"query": "   "},
        {"query": ""},
        {"query": "x", "limit": 0},
        {"query": "x", "limit": 101},
        {"query": "x", "filters": {"price": [100]}},
    ):
        with pytest.raises(ValidationError):
            SearchRequest.model_validate(bad)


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
    ):
        chunk_id = conn.execute(
            "INSERT INTO chunks (item_id, chunk_index, text) VALUES (%s, %s, %s)"
            " RETURNING id",
            (item_id, chunk_index, str(item_id)),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO vectors (chunk_id, model, embedding)"
            " VALUES (%s, %s, %s::vector)",
            (chunk_id, model, json.dumps(vector)),
        )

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
    ):
        item_id = conn.execute(
            "INSERT INTO items (collection_id, external_id, fields)"
            " VALUES (%s, %s, %s) RETURNING id",
            (collection_id, external_id, json.dumps(fields)),
        ).fetchone()[0]
        cls._chunk(conn, item_id, vector, model=model)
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
        url = f"/collections/{collection_id}/search"

        response = client.post(url, json={"query": "رگولاتور"})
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

        limited = client.post(url, json={"query": "رگولاتور", "limit": 2})
        assert limited.status_code == 200
        assert [row["external_id"] for row in limited.json()] == ["SKU-1", "SKU-2"]

        filtered = client.post(
            url, json={"query": "رگولاتور", "filters": {"category": "eq"}}
        )
        assert filtered.status_code == 200
        assert [row["external_id"] for row in filtered.json()] == ["SKU-1", "SKU-2"]

        exact = client.post(
            url,
            json={
                "query": "رگولاتور",
                "filters": {"category": "eq", "price": 100},
            },
        )
        assert exact.status_code == 200
        assert [row["external_id"] for row in exact.json()] == ["SKU-1"]

    def test_search_validates_filters_body_and_collection(self, client, conn):
        collection_id = self._collection(
            conn, fields=[("name", "text", True, False, True, False)]
        )
        url = f"/collections/{collection_id}/search"

        assert client.post(url, json={"query": "x"}).json() == []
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
