"""End-to-end freshness test: push via API, index, retrieve, price update.

Skipped unless BEHYAAB_TEST_DATABASE_URL points at a disposable database.
"""

import json
import os
import time
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from behyaab.api_keys import create_api_key
from behyaab.db import apply_migrations, get_db
from behyaab.main import create_app
from behyaab.normalize import normalize_persian
from behyaab.worker import Worker

TEST_DB_URL = os.environ.get("BEHYAAB_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not TEST_DB_URL, reason="BEHYAAB_TEST_DATABASE_URL is not set"
)


class FakeEmbedder:
    model_id = "fake/freshness"
    dimensions = 3

    def __init__(self):
        self.embedded_documents: list[list[str]] = []

    def embed_documents(self, texts):
        self.embedded_documents.append(list(texts))
        return [
            [1.0, 0.0, 0.0] if "رگولاتور" in text else [0.0, 1.0, 0.0] for text in texts
        ]

    def embed_query(self, text):
        return [1.0, 0.0, 0.0] if "رگولاتور" in text else [0.0, 1.0, 0.0]


def _search(conn, collection_id, query: str) -> list[tuple[str, Any]]:
    vector = json.dumps(FakeEmbedder().embed_query(query))
    return conn.execute(
        "SELECT i.external_id, min(v.embedding <=> %s::vector) AS distance"
        " FROM vectors v"
        " JOIN chunks c ON c.id = v.chunk_id"
        " JOIN items i ON i.id = c.item_id"
        " WHERE i.collection_id = %s AND v.model = %s"
        " GROUP BY i.id, i.external_id ORDER BY distance",
        (vector, collection_id, FakeEmbedder.model_id),
    ).fetchall()


@pytest.fixture(scope="module", autouse=True)
def migrated_db():
    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        apply_migrations(conn)


@pytest.fixture()
def conn():
    with psycopg.connect(TEST_DB_URL, autocommit=True) as connection:
        connection.execute("DELETE FROM jobs")
        yield connection


@pytest.fixture()
def client():
    app = create_app()

    def override_get_db():
        with psycopg.connect(TEST_DB_URL, autocommit=True) as connection:
            yield connection

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client


def _collection(conn) -> tuple[str, str]:
    workspace_id = conn.execute(
        "INSERT INTO workspaces (name) VALUES (gen_random_uuid()::text) RETURNING id"
    ).fetchone()[0]
    collection_id = conn.execute(
        "INSERT INTO collections (workspace_id, name)"
        " VALUES (%s, gen_random_uuid()::text) RETURNING id",
        (workspace_id,),
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO collection_fields"
        " (collection_id, name, field_type, searchable, ordinal)"
        " VALUES (%s, 'name', 'text', true, 1), (%s, 'price', 'number', false, 2)",
        (collection_id, collection_id),
    )
    return workspace_id, str(collection_id)


def _latest_job_status(conn, collection_id: str) -> str:
    return conn.execute(
        "SELECT status FROM jobs WHERE collection_id = %s"
        " ORDER BY created_at DESC, id DESC LIMIT 1",
        (collection_id,),
    ).fetchone()[0]


def test_pushed_item_searchable_within_60s_and_price_change_reuses_embedding(
    client, conn
):
    workspace_id, collection_id = _collection(conn)
    _, token = create_api_key(conn, workspace_id, "freshness-write", ["write"])
    client.headers["X-API-Key"] = token
    embedder = FakeEmbedder()
    worker = Worker(embedder=embedder)
    url = f"/collections/{collection_id}/items"

    assert _search(conn, collection_id, "رگولاتور ولتاژ") == []
    pushed_at = time.monotonic()
    response = client.post(
        url,
        json={
            "external_id": "SKU-1",
            "fields": {"name": "رگولاتور ولتاژ ۵ ولت", "price": 100},
        },
    )
    assert response.status_code == 200
    item_id = response.json()["id"]
    assert _latest_job_status(conn, collection_id) == "queued"

    assert worker.process_next(conn) is True
    elapsed = time.monotonic() - pushed_at
    assert elapsed < 60
    assert _latest_job_status(conn, collection_id) == "done"
    results = _search(conn, collection_id, "رگولاتور ولتاژ")
    assert results[0][0] == "SKU-1"
    assert results[0][1] == pytest.approx(0.0, abs=1e-6)
    expected_text = normalize_persian("رگولاتور ولتاژ ۵ ولت")
    assert embedder.embedded_documents == [[expected_text]]

    chunks_before = conn.execute(
        "SELECT id, chunk_index, text FROM chunks WHERE item_id = %s ORDER BY chunk_index",
        (item_id,),
    ).fetchall()
    hash_before = conn.execute(
        "SELECT content_hash FROM items WHERE id = %s", (item_id,)
    ).fetchone()[0]

    updated = client.post(
        url,
        json={
            "external_id": "SKU-1",
            "fields": {"name": "رگولاتور ولتاژ ۵ ولت", "price": 120},
        },
    )
    assert updated.status_code == 200
    assert updated.json()["id"] == item_id
    assert _latest_job_status(conn, collection_id) == "queued"
    assert worker.process_next(conn) is True

    assert _latest_job_status(conn, collection_id) == "done"
    assert embedder.embedded_documents == [[expected_text]]
    chunks_after = conn.execute(
        "SELECT id, chunk_index, text FROM chunks WHERE item_id = %s ORDER BY chunk_index",
        (item_id,),
    ).fetchall()
    assert chunks_after == chunks_before
    assert (
        conn.execute(
            "SELECT content_hash FROM items WHERE id = %s", (item_id,)
        ).fetchone()[0]
        == hash_before
    )
    assert (
        conn.execute(
            "SELECT fields ->> 'price' FROM items WHERE id = %s", (item_id,)
        ).fetchone()[0]
        == "120"
    )
    results = _search(conn, collection_id, "رگولاتور ولتاژ")
    assert results[0][0] == "SKU-1"
