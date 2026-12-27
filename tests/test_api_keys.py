"""Integration tests for API key management, scopes and restricted fields.

Skipped unless BEHYAAB_TEST_DATABASE_URL points at a disposable database.
"""

import json
import os
import uuid
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from behyaab import api_keys as api_keys_module
from behyaab.api_keys import create_api_key, hash_api_key, reset_rate_limits
from behyaab.db import apply_migrations, get_db
from behyaab.main import create_app

TEST_DB_URL = os.environ.get("BEHYAAB_TEST_DATABASE_URL")
requires_db = pytest.mark.skipif(
    not TEST_DB_URL, reason="BEHYAAB_TEST_DATABASE_URL is not set"
)


class FakeEmbedder:
    model_id = "fake/model"
    dimensions = 3

    def embed_documents(self, texts):
        return [[1.0, 0.0, 0.0] for _ in texts]

    def embed_query(self, text):
        return [1.0, 0.0, 0.0]


@requires_db
class TestApiKeysDatabase:
    @pytest.fixture(scope="class", autouse=True)
    @staticmethod
    def migrated_db():
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            apply_migrations(conn)

    @pytest.fixture(autouse=True)
    def cleanup(self):
        yield
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            conn.execute("DELETE FROM workspaces WHERE name LIKE 'api-keys-test-%'")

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
    def _workspace(conn) -> str:
        return str(
            conn.execute(
                "INSERT INTO workspaces (name)"
                " VALUES ('api-keys-test-' || gen_random_uuid()::text)"
                " RETURNING id"
            ).fetchone()[0]
        )

    @classmethod
    def _collection(cls, conn, workspace_id: str, fields=None) -> str:
        collection_id = str(
            conn.execute(
                "INSERT INTO collections (workspace_id, name)"
                " VALUES (%s, gen_random_uuid()::text) RETURNING id",
                (workspace_id,),
            ).fetchone()[0]
        )
        for ordinal, (
            name,
            field_type,
            searchable,
            filterable,
            returned,
            restricted,
        ) in enumerate(fields or [], start=1):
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
        return collection_id

    @classmethod
    def _item(cls, conn, collection_id: str, fields: dict[str, Any]) -> None:
        item_id = conn.execute(
            "INSERT INTO items (collection_id, external_id, fields)"
            " VALUES (%s, 'SKU-1', %s) RETURNING id",
            (collection_id, json.dumps(fields)),
        ).fetchone()[0]
        chunk_id = conn.execute(
            "INSERT INTO chunks (item_id, chunk_index, text)"
            " VALUES (%s, 0, 'رگولاتور') RETURNING id",
            (item_id,),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO vectors (chunk_id, model, embedding)"
            " VALUES (%s, 'fake/model', '[1,0,0]'::vector)",
            (chunk_id,),
        )

    @staticmethod
    def _admin_headers(conn, workspace_id: str) -> dict[str, str]:
        _, token = create_api_key(
            conn, uuid.UUID(workspace_id), "admin-bootstrap", ["admin"]
        )
        return {"X-API-Key": token}

    def _create_key(self, client, conn, workspace_id: str, scopes=None) -> dict:
        body = {"name": "test"}
        if scopes is not None:
            body["scopes"] = scopes
        response = client.post(
            f"/workspaces/{workspace_id}/api-keys",
            json=body,
            headers=self._admin_headers(conn, workspace_id),
        )
        assert response.status_code == 201
        return response.json()

    def test_create_and_revoke_api_key(self, client, conn):
        workspace_id = self._workspace(conn)
        admin_headers = self._admin_headers(conn, workspace_id)
        created = self._create_key(client, conn, workspace_id)
        token = created["token"]
        assert token.startswith("bhk_")
        assert created["key_prefix"] == token[:12]
        assert created["scopes"] == ["search"]
        row = conn.execute(
            "SELECT key_hash, key_prefix, scopes, revoked_at FROM api_keys"
            " WHERE id = %s",
            (created["id"],),
        ).fetchone()
        assert row == (hash_api_key(token), token[:12], ["search"], None)
        assert token not in json.dumps(row[:3])
        assert token != row[0]

        for body in (
            {"name": "   "},
            {"name": "x", "scopes": []},
            {"name": "x", "scopes": ["bogus"]},
        ):
            response = client.post(
                f"/workspaces/{workspace_id}/api-keys", json=body, headers=admin_headers
            )
            assert response.status_code == 422
        assert (
            client.post(
                f"/workspaces/{workspace_id}/api-keys", json={"name": "x"}
            ).status_code
            == 401
        )
        assert (
            client.post(
                f"/workspaces/{workspace_id}/api-keys",
                json={"name": "x"},
                headers={"X-API-Key": token},
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/workspaces/{uuid.uuid4()}/api-keys",
                json={"name": "x"},
                headers=admin_headers,
            ).status_code
            == 404
        )

        other_workspace = self._workspace(conn)
        other_admin = self._admin_headers(conn, other_workspace)
        assert (
            client.delete(
                f"/workspaces/{other_workspace}/api-keys/{created['id']}",
                headers=admin_headers,
            ).status_code
            == 404
        )
        assert (
            client.delete(
                f"/workspaces/{workspace_id}/api-keys/{created['id']}",
                headers=other_admin,
            ).status_code
            == 404
        )
        url = f"/workspaces/{workspace_id}/api-keys/{created['id']}"
        assert client.delete(url, headers=admin_headers).status_code == 204
        assert (
            conn.execute(
                "SELECT revoked_at IS NOT NULL FROM api_keys WHERE id = %s",
                (created["id"],),
            ).fetchone()[0]
            is True
        )
        assert client.delete(url, headers=admin_headers).status_code == 204
        assert (
            client.delete(
                f"/workspaces/{workspace_id}/api-keys/{uuid.uuid4()}",
                headers=admin_headers,
            ).status_code
            == 404
        )

    def test_public_key_never_receives_restricted_fields(self, client, conn):
        workspace_id = self._workspace(conn)
        collection_id = self._collection(
            conn,
            workspace_id,
            [
                ("name", "text", True, False, True, False),
                ("category", "text", False, True, True, False),
                ("purchase_price", "number", False, True, True, True),
                ("secret_note", "text", True, False, True, True),
            ],
        )
        self._item(
            conn,
            collection_id,
            {
                "name": "رگولاتور",
                "category": "eq",
                "purchase_price": 500,
                "secret_note": "internal",
            },
        )
        admin_headers = self._admin_headers(conn, workspace_id)
        public = self._create_key(client, conn, workspace_id)
        url = f"/collections/{collection_id}/search"
        headers = {"X-API-Key": public["token"]}

        response = client.post(url, json={"query": "رگولاتور"}, headers=headers)
        assert response.status_code == 200
        rows = response.json()
        assert rows[0]["external_id"] == "SKU-1"
        assert rows[0]["fields"] == {"name": "رگولاتور", "category": "eq"}
        assert "purchase_price" not in response.text
        assert "secret_note" not in response.text
        assert (
            client.post(
                url,
                json={"query": "رگولاتور", "filters": {"purchase_price": 500}},
                headers=headers,
            ).status_code
            == 422
        )

        private = self._create_key(
            client, conn, workspace_id, scopes=["search", "restricted"]
        )
        private_headers = {"X-API-Key": private["token"]}
        private_result = client.post(
            url,
            json={"query": "رگولاتور", "filters": {"purchase_price": 500}},
            headers=private_headers,
        )
        assert private_result.status_code == 200
        assert private_result.json()[0]["fields"] == {
            "name": "رگولاتور",
            "category": "eq",
            "purchase_price": 500,
            "secret_note": "internal",
        }

        restricted_only = self._create_key(
            client, conn, workspace_id, scopes=["restricted"]
        )
        assert (
            client.post(
                url,
                json={"query": "رگولاتور"},
                headers={"X-API-Key": restricted_only["token"]},
            ).status_code
            == 403
        )

        other_workspace = self._workspace(conn)
        foreign = self._create_key(client, conn, other_workspace)
        assert (
            client.post(
                url,
                json={"query": "رگولاتور"},
                headers={"X-API-Key": foreign["token"]},
            ).status_code
            == 404
        )

        assert client.post(url, json={"query": "رگولاتور"}).status_code == 401
        assert (
            client.post(
                url,
                json={"query": "رگولاتور"},
                headers={"X-API-Key": "bhk_invalid"},
            ).status_code
            == 401
        )
        assert (
            client.delete(
                f"/workspaces/{workspace_id}/api-keys/{public['id']}",
                headers=admin_headers,
            ).status_code
            == 204
        )
        assert (
            client.post(url, json={"query": "رگولاتور"}, headers=headers).status_code
            == 401
        )

    def test_rate_limit_per_key_and_reset(self, client, conn, monkeypatch):
        workspace_id = self._workspace(conn)
        collection_id = self._collection(
            conn,
            workspace_id,
            [("name", "text", True, False, True, False)],
        )
        first = self._create_key(client, conn, workspace_id, ["search"])
        second = self._create_key(client, conn, workspace_id, ["search"])
        monkeypatch.setattr(
            api_keys_module,
            "settings",
            SimpleNamespace(api_rate_limit_per_minute=2),
        )
        reset_rate_limits()
        url = f"/collections/{collection_id}/search"
        payload = {"query": "رگولاتور", "mode": "lexical"}
        try:
            for _ in range(2):
                response = client.post(
                    url,
                    json=payload,
                    headers={"X-API-Key": first["token"]},
                )
                assert response.status_code == 200
            blocked = client.post(
                url,
                json=payload,
                headers={"X-API-Key": first["token"]},
            )
            assert blocked.status_code == 429
            assert blocked.json()["detail"] == "rate limit exceeded"
            assert int(blocked.headers["retry-after"]) >= 1

            other = client.post(
                url,
                json=payload,
                headers={"X-API-Key": second["token"]},
            )
            assert other.status_code == 200

            reset_rate_limits()
            assert (
                client.post(
                    url,
                    json=payload,
                    headers={"X-API-Key": first["token"]},
                ).status_code
                == 200
            )
        finally:
            reset_rate_limits()
