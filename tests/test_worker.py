"""Integration tests for the background worker against Postgres.

Skipped unless BEHYAAB_TEST_DATABASE_URL points at a disposable database.
"""

import hashlib
import os

import psycopg
import pytest
from psycopg.types.json import Jsonb

from behyaab.db import apply_migrations
from behyaab.jobs import enqueue_item_job
from behyaab.normalize import normalize_persian
from behyaab.worker import Worker

TEST_DB_URL = os.environ.get("BEHYAAB_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not TEST_DB_URL, reason="BEHYAAB_TEST_DATABASE_URL is not set"
)


@pytest.fixture(scope="session", autouse=True)
def migrated_db():
    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        apply_migrations(conn)


@pytest.fixture()
def conn():
    with psycopg.connect(TEST_DB_URL, autocommit=True) as connection:
        connection.execute("DELETE FROM jobs")
        yield connection


class FakeEmbedder:
    model_id = "fake/model"
    dimensions = 3

    def __init__(self):
        self.calls: list[list[str]] = []

    def embed_documents(self, texts):
        self.calls.append(list(texts))
        return [[float(len(text)), 1.0, 0.0] for text in texts]

    def embed_query(self, text):
        raise AssertionError("worker must only embed documents")


class FailingEmbedder(FakeEmbedder):
    def __init__(self):
        super().__init__()
        self.attempts = 0

    def embed_documents(self, texts):
        self.attempts += 1
        raise RuntimeError("boom")


def _make_collection(conn, fields):
    workspace_id = conn.execute(
        "INSERT INTO workspaces (name) VALUES (gen_random_uuid()::text) RETURNING id"
    ).fetchone()[0]
    collection_id = conn.execute(
        "INSERT INTO collections (workspace_id, name)"
        " VALUES (%s, gen_random_uuid()::text) RETURNING id",
        (workspace_id,),
    ).fetchone()[0]
    for ordinal, (name, searchable, restricted) in enumerate(fields, start=1):
        conn.execute(
            "INSERT INTO collection_fields"
            " (collection_id, name, field_type, searchable, restricted, ordinal)"
            " VALUES (%s, %s, 'text', %s, %s, %s)",
            (collection_id, name, searchable, restricted, ordinal),
        )
    return workspace_id, collection_id


def _make_item(conn, collection_id, fields, external_id="SKU-1"):
    return conn.execute(
        "INSERT INTO items (collection_id, external_id, fields) VALUES (%s, %s, %s)"
        " RETURNING id",
        (collection_id, external_id, Jsonb(fields)),
    ).fetchone()[0]


def _job(conn, job_id):
    return conn.execute(
        "SELECT status, attempts, error, finished_at, run_after > now()"
        " FROM jobs WHERE id = %s",
        (job_id,),
    ).fetchone()


def test_worker_indexes_searchable_fields_into_chunks_and_vectors(conn):
    _, collection_id = _make_collection(
        conn,
        [
            ("name", True, False),
            ("description", True, False),
            ("price", False, False),
            ("secret", True, True),
        ],
    )
    item_id = _make_item(
        conn,
        collection_id,
        {
            "name": "رگولاتور ولتاژ",
            "description": "مدار تغذیه",
            "price": 100,
            "secret": "hidden",
        },
    )
    job_id = enqueue_item_job(conn, collection_id, item_id)
    embedder = FakeEmbedder()
    worker = Worker(embedder=embedder)

    assert worker.process_next(conn) is True
    assert worker.process_next(conn) is False

    status, attempts, error, finished_at, _ = _job(conn, job_id)
    assert (status, attempts, error) == ("done", 1, None)
    assert finished_at is not None

    expected_text = normalize_persian("رگولاتور ولتاژ\nمدار تغذیه")
    content_hash = conn.execute(
        "SELECT content_hash FROM items WHERE id = %s", (item_id,)
    ).fetchone()[0]
    assert content_hash == hashlib.sha256(expected_text.encode()).hexdigest()

    chunks = conn.execute(
        "SELECT chunk_index, text FROM chunks WHERE item_id = %s ORDER BY chunk_index",
        (item_id,),
    ).fetchall()
    assert chunks == [(0, expected_text)]
    assert embedder.calls == [[expected_text]]
    assert "hidden" not in embedder.calls[0][0]

    vectors = conn.execute(
        "SELECT model, embedding::text FROM vectors v"
        " JOIN chunks c ON c.id = v.chunk_id WHERE c.item_id = %s",
        (item_id,),
    ).fetchall()
    assert vectors == [("fake/model", f"[{len(expected_text)},1,0]")]


def test_worker_skips_reembedding_when_only_non_searchable_field_changes(conn):
    _, collection_id = _make_collection(
        conn, [("name", True, False), ("price", False, False)]
    )
    item_id = _make_item(conn, collection_id, {"name": "رگولاتور", "price": 100})
    enqueue_item_job(conn, collection_id, item_id)
    embedder = FakeEmbedder()
    worker = Worker(embedder=embedder)
    assert worker.process_next(conn) is True
    original_chunks = conn.execute(
        "SELECT id, text FROM chunks WHERE item_id = %s", (item_id,)
    ).fetchall()
    assert len(embedder.calls) == 1

    conn.execute(
        "UPDATE items SET fields = %s, updated_at = now() WHERE id = %s",
        (Jsonb({"name": "رگولاتور", "price": 120}), item_id),
    )
    enqueue_item_job(conn, collection_id, item_id)
    assert worker.process_next(conn) is True

    assert len(embedder.calls) == 1
    assert (
        conn.execute(
            "SELECT id, text FROM chunks WHERE item_id = %s", (item_id,)
        ).fetchall()
        == original_chunks
    )
    vector_count = conn.execute(
        "SELECT count(*) FROM vectors v JOIN chunks c ON c.id = v.chunk_id"
        " WHERE c.item_id = %s",
        (item_id,),
    ).fetchone()[0]
    assert vector_count == len(original_chunks)


def test_worker_reembeds_when_searchable_field_changes(conn):
    _, collection_id = _make_collection(conn, [("name", True, False)])
    item_id = _make_item(conn, collection_id, {"name": "رگولاتور"})
    enqueue_item_job(conn, collection_id, item_id)
    embedder = FakeEmbedder()
    worker = Worker(embedder=embedder)
    assert worker.process_next(conn) is True
    old_hash = conn.execute(
        "SELECT content_hash FROM items WHERE id = %s", (item_id,)
    ).fetchone()[0]

    conn.execute(
        "UPDATE items SET fields = %s, updated_at = now() WHERE id = %s",
        (Jsonb({"name": "منبع تغذیه"}), item_id),
    )
    enqueue_item_job(conn, collection_id, item_id)
    assert worker.process_next(conn) is True

    assert len(embedder.calls) == 2
    assert embedder.calls[1] == ["منبع تغذیه"]
    new_hash = conn.execute(
        "SELECT content_hash FROM items WHERE id = %s", (item_id,)
    ).fetchone()[0]
    assert new_hash != old_hash
    chunks = conn.execute(
        "SELECT chunk_index, text FROM chunks WHERE item_id = %s", (item_id,)
    ).fetchall()
    assert chunks == [(0, "منبع تغذیه")]
    vectors = conn.execute(
        "SELECT count(*) FROM vectors v JOIN chunks c ON c.id = v.chunk_id"
        " WHERE c.item_id = %s",
        (item_id,),
    ).fetchone()[0]
    assert vectors == 1


def test_worker_retries_with_backoff_then_fails(conn):
    _, collection_id = _make_collection(conn, [("name", True, False)])
    item_id = _make_item(conn, collection_id, {"name": "رگولاتور"})
    job_id = enqueue_item_job(conn, collection_id, item_id)
    embedder = FailingEmbedder()
    worker = Worker(embedder=embedder, retry_backoff_seconds=5.0)

    assert worker.process_next(conn) is True
    status, attempts, error, finished_at, run_after_future = _job(conn, job_id)
    assert (status, attempts) == ("queued", 1)
    assert "RuntimeError: boom" in error
    assert finished_at is None
    assert run_after_future is True
    assert worker.process_next(conn) is False

    conn.execute("UPDATE jobs SET run_after = now() WHERE id = %s", (job_id,))
    assert worker.process_next(conn) is True
    status, attempts, error, finished_at, run_after_future = _job(conn, job_id)
    assert (status, attempts) == ("queued", 2)
    assert run_after_future is True

    conn.execute("UPDATE jobs SET run_after = now() WHERE id = %s", (job_id,))
    assert worker.process_next(conn) is True
    status, attempts, error, finished_at, run_after_future = _job(conn, job_id)
    assert (status, attempts) == ("failed", 3)
    assert "RuntimeError: boom" in error
    assert finished_at is not None
    assert embedder.attempts == 3
    assert (
        conn.execute(
            "SELECT count(*) FROM chunks WHERE item_id = %s", (item_id,)
        ).fetchone()[0]
        == 0
    )
    assert (
        conn.execute(
            "SELECT content_hash FROM items WHERE id = %s", (item_id,)
        ).fetchone()[0]
        is None
    )
    assert worker.process_next(conn) is False


def test_worker_finishes_job_when_item_was_deleted(conn):
    _, collection_id = _make_collection(conn, [("name", True, False)])
    item_id = _make_item(conn, collection_id, {"name": "رگولاتور"})
    job_id = enqueue_item_job(conn, collection_id, item_id)
    conn.execute("DELETE FROM items WHERE id = %s", (item_id,))
    worker = Worker(embedder=FakeEmbedder())

    assert worker.process_next(conn) is True
    status, attempts, error, finished_at, _ = _job(conn, job_id)
    assert (status, attempts, error) == ("done", 1, None)
    assert finished_at is not None
    assert (
        conn.execute(
            "SELECT count(*) FROM chunks WHERE item_id = %s", (item_id,)
        ).fetchone()[0]
        == 0
    )
