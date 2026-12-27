"""Integration tests for the items API against Postgres.

Skipped unless BEHYAAB_TEST_DATABASE_URL points at a disposable database.
"""

import os
import uuid

import psycopg
import pytest
from fastapi.testclient import TestClient

from behyaab.api_keys import create_api_key, hash_api_key
from behyaab.db import apply_migrations, get_db
from behyaab.main import create_app

TEST_DB_URL = os.environ.get("BEHYAAB_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not TEST_DB_URL, reason="BEHYAAB_TEST_DATABASE_URL is not set"
)


@pytest.fixture(scope="session", autouse=True)
def migrated_db():
    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        apply_migrations(conn)


@pytest.fixture()
def client():
    app = create_app()

    def override_get_db():
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            yield conn

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def _collection() -> tuple[str, str]:
    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        workspace_id = conn.execute(
            "INSERT INTO workspaces (name) VALUES (gen_random_uuid()::text) RETURNING id"
        ).fetchone()[0]
        collection_id = conn.execute(
            "INSERT INTO collections (workspace_id, name)"
            " VALUES (%s, gen_random_uuid()::text) RETURNING id",
            (workspace_id,),
        ).fetchone()[0]
    return str(workspace_id), str(collection_id)


def _token(workspace_id: str, scopes: list[str] | None = None) -> str:
    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        _, token = create_api_key(
            conn, uuid.UUID(workspace_id), "items-test", scopes or ["write"]
        )
    return token


def _auth(client, workspace_id: str, scopes: list[str] | None = None) -> str:
    token = _token(workspace_id, scopes)
    client.headers["X-API-Key"] = token
    return token


def _count_items(collection_id: str) -> int:
    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        return conn.execute(
            "SELECT count(*) FROM items WHERE collection_id = %s", (collection_id,)
        ).fetchone()[0]


def test_upsert_is_idempotent_by_external_id(client):
    workspace_id, collection_id = _collection()
    _auth(client, workspace_id)
    url = f"/collections/{collection_id}/items"
    first = client.post(url, json={"external_id": "SKU-1", "fields": {"price": 100}})
    assert first.status_code == 200
    item = first.json()
    assert item["external_id"] == "SKU-1"
    assert item["fields"] == {"price": 100}

    second = client.post(url, json={"external_id": " SKU-1 ", "fields": {"price": 120}})
    assert second.status_code == 200
    updated = second.json()
    assert updated["id"] == item["id"]
    assert updated["created_at"] == item["created_at"]
    assert updated["fields"] == {"price": 120}
    assert _count_items(collection_id) == 1


def test_upsert_validates_body(client):
    workspace_id, collection_id = _collection()
    _auth(client, workspace_id)
    url = f"/collections/{collection_id}/items"
    assert client.post(url, json={"external_id": "  "}).status_code == 422
    assert client.post(url, json={"fields": {}}).status_code == 422
    assert (
        client.post(url, json={"external_id": "SKU-1", "fields": []}).status_code == 422
    )
    assert _count_items(collection_id) == 0


def test_upsert_unknown_collection_returns_404(client):
    workspace_id, _ = _collection()
    _auth(client, workspace_id)
    response = client.post(
        f"/collections/{uuid.uuid4()}/items",
        json={"external_id": "SKU-1", "fields": {}},
    )
    assert response.status_code == 404


def test_delete_by_external_id_is_idempotent(client):
    workspace_id, collection_id = _collection()
    _auth(client, workspace_id)
    url = f"/collections/{collection_id}/items"
    client.post(url, json={"external_id": "SKU-1", "fields": {"name": "رگولاتور"}})
    assert _count_items(collection_id) == 1

    delete_url = f"{url}/SKU-1"
    assert client.delete(delete_url).status_code == 204
    assert client.delete(delete_url).status_code == 204
    assert _count_items(collection_id) == 0


def test_bulk_upsert_is_idempotent_and_deduplicates_batch(client):
    workspace_id, collection_id = _collection()
    _auth(client, workspace_id)
    bulk_url = f"/collections/{collection_id}/items/bulk"
    payload = {
        "items": [
            {"external_id": "SKU-1", "fields": {"price": 100}},
            {"external_id": "SKU-2", "fields": {"price": 200}},
            {"external_id": "SKU-1", "fields": {"price": 150}},
        ]
    }
    first = client.post(bulk_url, json=payload)
    assert first.status_code == 200
    rows = first.json()
    assert len(rows) == 3
    assert rows[0]["id"] == rows[2]["id"]
    assert rows[2]["fields"] == {"price": 150}
    assert _count_items(collection_id) == 2

    second = client.post(
        bulk_url,
        json={"items": [{"external_id": "SKU-2", "fields": {"price": 250}}]},
    )
    assert second.status_code == 200
    assert second.json()[0]["id"] == rows[1]["id"]
    assert second.json()[0]["fields"] == {"price": 250}
    assert _count_items(collection_id) == 2


def test_upsert_enqueues_job_and_exposes_status(client):
    workspace_id, collection_id = _collection()
    _auth(client, workspace_id)
    upsert = client.post(
        f"/collections/{collection_id}/items",
        json={"external_id": "SKU-1", "fields": {"name": "رگولاتور"}},
    )
    assert upsert.status_code == 200
    item_id = upsert.json()["id"]
    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        job = conn.execute(
            "SELECT id, kind, status, payload FROM jobs"
            " WHERE collection_id = %s ORDER BY created_at DESC LIMIT 1",
            (collection_id,),
        ).fetchone()
    assert job[1:] == ("index_item", "queued", {"item_id": item_id})

    response = client.get(f"/jobs/{job[0]}")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "queued"
    assert body["kind"] == "index_item"
    assert body["payload"] == {"item_id": item_id}
    assert client.get(f"/jobs/{uuid.uuid4()}").status_code == 404


def test_bulk_upsert_enqueues_one_job_per_item(client):
    workspace_id, collection_id = _collection()
    _auth(client, workspace_id)
    response = client.post(
        f"/collections/{collection_id}/items/bulk",
        json={
            "items": [
                {"external_id": "SKU-1", "fields": {}},
                {"external_id": "SKU-2", "fields": {}},
                {"external_id": "SKU-1", "fields": {"x": 1}},
            ]
        },
    )
    assert response.status_code == 200
    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        count = conn.execute(
            "SELECT count(*) FROM jobs WHERE collection_id = %s", (collection_id,)
        ).fetchone()[0]
    assert count == 2


def test_bulk_unknown_collection_returns_404(client):
    workspace_id, _ = _collection()
    _auth(client, workspace_id)
    response = client.post(
        f"/collections/{uuid.uuid4()}/items/bulk",
        json={"items": [{"external_id": "SKU-1", "fields": {}}]},
    )
    assert response.status_code == 404


def test_items_and_jobs_require_write_scope_and_workspace(client):
    workspace_id, collection_id = _collection()
    url = f"/collections/{collection_id}/items"
    body = {"external_id": "SKU-1", "fields": {"name": "رگولاتور"}}

    assert client.post(url, json=body).status_code == 401
    _auth(client, workspace_id, ["search"])
    assert client.post(url, json=body).status_code == 403
    assert client.delete(f"{url}/SKU-1").status_code == 403
    assert client.get(f"/jobs/{uuid.uuid4()}").status_code == 403

    write_token = _auth(client, workspace_id, ["write"])
    created = client.post(url, json=body)
    assert created.status_code == 200
    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        job_id = conn.execute(
            "SELECT id FROM jobs WHERE collection_id = %s ORDER BY created_at DESC"
            " LIMIT 1",
            (collection_id,),
        ).fetchone()[0]
        conn.execute(
            "UPDATE api_keys SET revoked_at = now() WHERE key_hash = %s",
            (hash_api_key(write_token),),
        )
    assert client.get(f"/jobs/{job_id}").status_code == 401

    other_workspace_id, _ = _collection()
    _auth(client, other_workspace_id, ["write"])
    assert client.post(url, json=body).status_code == 404
    assert client.post(f"{url}/bulk", json={"items": [body]}).status_code == 404
    assert client.delete(f"{url}/SKU-1").status_code == 404
    assert client.get(f"/jobs/{job_id}").status_code == 404
