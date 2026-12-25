"""Integration tests for the data model and migration runner.

Requires BEHYAAB_TEST_DATABASE_URL pointing at a disposable Postgres database
with pgvector available. Skipped when the variable is not set.
"""

import os

import psycopg
import pytest

from behyaab.db import apply_migrations

TEST_DB_URL = os.environ.get("BEHYAAB_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not TEST_DB_URL, reason="BEHYAAB_TEST_DATABASE_URL is not set"
)

EXPECTED_TABLES = {
    "schema_migrations",
    "workspaces",
    "collections",
    "collection_fields",
    "items",
    "chunks",
    "vectors",
    "sources",
    "jobs",
    "api_keys",
    "roles",
    "events",
}


@pytest.fixture(scope="session", autouse=True)
def migrated_db():
    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        apply_migrations(conn)
    yield


@pytest.fixture()
def conn():
    with psycopg.connect(TEST_DB_URL) as connection:
        yield connection
        connection.rollback()


def _make_collection(conn: psycopg.Connection) -> tuple[str, str]:
    workspace_id = conn.execute(
        "INSERT INTO workspaces (name) VALUES (gen_random_uuid()::text) RETURNING id"
    ).fetchone()[0]
    collection_id = conn.execute(
        "INSERT INTO collections (workspace_id, name) VALUES (%s, 'parts') RETURNING id",
        (workspace_id,),
    ).fetchone()[0]
    return str(workspace_id), str(collection_id)


def test_expected_tables_exist(conn):
    rows = conn.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"
    ).fetchall()
    existing = {row[0] for row in rows}
    assert EXPECTED_TABLES <= existing


def test_migration_recorded_and_idempotent(conn):
    versions = [row[0] for row in conn.execute("SELECT version FROM schema_migrations")]
    assert "0001_initial_schema.sql" in versions
    assert apply_migrations(conn) == []
    count = conn.execute("SELECT count(*) FROM schema_migrations").fetchone()[0]
    assert count == len(versions)


def test_field_flags_defaults(conn):
    _, collection_id = _make_collection(conn)
    conn.execute(
        "INSERT INTO collection_fields (collection_id, name, field_type)"
        " VALUES (%s, 'title', 'text')",
        (collection_id,),
    )
    row = conn.execute(
        "SELECT searchable, filterable, returned, restricted"
        " FROM collection_fields WHERE collection_id = %s AND name = 'title'",
        (collection_id,),
    ).fetchone()
    assert row == (False, False, True, False)


def test_field_flags_round_trip(conn):
    _, collection_id = _make_collection(conn)
    conn.execute(
        "INSERT INTO collection_fields"
        " (collection_id, name, field_type, searchable, filterable, returned, restricted)"
        " VALUES (%s, 'purchase_price', 'number', false, true, false, true),"
        "        (%s, 'name', 'text', true, true, true, false)",
        (collection_id, collection_id),
    )
    rows = conn.execute(
        "SELECT name, searchable, filterable, returned, restricted"
        " FROM collection_fields WHERE collection_id = %s ORDER BY name",
        (collection_id,),
    ).fetchall()
    assert rows == [
        ("name", True, True, True, False),
        ("purchase_price", False, True, False, True),
    ]


def test_field_type_is_checked(conn):
    _, collection_id = _make_collection(conn)
    with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
        conn.execute(
            "INSERT INTO collection_fields (collection_id, name, field_type)"
            " VALUES (%s, 'bad', 'blob')",
            (collection_id,),
        )


def test_item_upsert_by_external_id(conn):
    _, collection_id = _make_collection(conn)
    first = conn.execute(
        "INSERT INTO items (collection_id, external_id, fields, content_hash)"
        " VALUES (%s, 'SKU-1', '{\"price\": 100}', 'h1') RETURNING id",
        (collection_id,),
    ).fetchone()[0]
    row = conn.execute(
        "INSERT INTO items (collection_id, external_id, fields, content_hash)"
        " VALUES (%s, 'SKU-1', '{\"price\": 120}', 'h2')"
        " ON CONFLICT (collection_id, external_id) DO UPDATE"
        " SET fields = EXCLUDED.fields, content_hash = EXCLUDED.content_hash"
        " RETURNING id, fields->>'price'",
        (collection_id,),
    ).fetchone()
    assert row[0] == first
    assert row[1] == "120"

    _other_ws, other_collection = _make_collection(conn)
    conn.execute(
        "INSERT INTO items (collection_id, external_id) VALUES (%s, 'SKU-1')",
        (other_collection,),
    )
    total = conn.execute(
        "SELECT count(*) FROM items"
        " WHERE external_id = 'SKU-1' AND collection_id IN (%s, %s)",
        (collection_id, other_collection),
    ).fetchone()[0]
    assert total == 2


def test_vector_type_and_cascade_delete(conn):
    udt = conn.execute(
        "SELECT a.atttypid::regtype::text FROM pg_attribute a"
        " WHERE a.attrelid = 'vectors'::regclass AND a.attname = 'embedding'"
    ).fetchone()[0]
    assert udt == "vector"

    _, collection_id = _make_collection(conn)
    item_id = conn.execute(
        "INSERT INTO items (collection_id, external_id) VALUES (%s, 'SKU-2') RETURNING id",
        (collection_id,),
    ).fetchone()[0]
    chunk_id = conn.execute(
        "INSERT INTO chunks (item_id, chunk_index, text) VALUES (%s, 0, 'سلام') RETURNING id",
        (item_id,),
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO vectors (chunk_id, model, embedding)"
        " VALUES (%s, 'test-model', '[0.1, 0.2, 0.3]'::vector)",
        (chunk_id,),
    )
    conn.execute("DELETE FROM items WHERE id = %s", (item_id,))
    assert (
        conn.execute(
            "SELECT count(*) FROM chunks WHERE item_id = %s", (item_id,)
        ).fetchone()[0]
        == 0
    )
    assert (
        conn.execute(
            "SELECT count(*) FROM vectors WHERE chunk_id = %s", (chunk_id,)
        ).fetchone()[0]
        == 0
    )


def test_job_queue_defaults_and_status_check(conn):
    row = conn.execute(
        "INSERT INTO jobs (kind) VALUES ('index_item')"
        " RETURNING status, attempts, max_attempts"
    ).fetchone()
    assert row == ("queued", 0, 3)
    with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
        conn.execute("INSERT INTO jobs (kind, status) VALUES ('x', 'bogus')")


def test_event_keeps_history_when_collection_deleted(conn):
    workspace_id, collection_id = _make_collection(conn)
    conn.execute(
        "INSERT INTO events (workspace_id, collection_id, event_type, payload)"
        " VALUES (%s, %s, 'search', '{\"q\": \"رگولاتور\"}')",
        (workspace_id, collection_id),
    )
    conn.execute("DELETE FROM collections WHERE id = %s", (collection_id,))
    row = conn.execute(
        "SELECT collection_id FROM events WHERE workspace_id = %s", (workspace_id,)
    ).fetchone()
    assert row[0] is None
