"""Tests for the seller search page."""

from __future__ import annotations

import json
import os
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from behyaab.db import apply_migrations, get_db
from behyaab.main import create_app
from behyaab.search import SearchResult
from behyaab.seller import render_seller_page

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
        return [[1.0, 0.0, 0.0] for _ in texts]

    def embed_query(self, text):
        self.queries.append(text)
        return [1.0, 0.0, 0.0]


def test_render_seller_page_formats_prices_and_escapes_html():
    collection_id = "11111111-1111-1111-1111-111111111111"
    results = [
        SearchResult(
            id=uuid4(),
            external_id="SKU-000001",
            fields={
                "name": "رگولاتور <script>alert(1)</script>",
                "part_code": "78L05",
                "shelf": "B-14",
                "purchase_price": 4000,
                "sale_price": 9999,
            },
            score=1.0,
        )
    ]
    page = render_seller_page(collection_id, "رگولاتور", results)
    for label in ("نام قطعه", "شماره قطعه", "قفسه", "قیمت خرید", "قیمت فروش"):
        assert f"<th>{label}</th>" in page
    assert "رگولاتور &lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "<script>alert(1)</script>" not in page
    assert "78L05" in page
    assert "B-14" in page
    assert "۴٬۰۰۰ تومان" in page
    assert "۶٬۰۰۰ تومان" in page
    assert "۱ نتیجه" in page
    assert f"/seller/{collection_id}?q=" in page

    customer = render_seller_page(collection_id, "رگولاتور", results, "customer")
    assert "<th>قیمت خرید</th>" not in customer
    assert "<th>قیمت فروش</th>" in customer
    assert "۴٬۰۰۰" not in customer
    assert "۶٬۰۰۰ تومان" in customer
    assert "۴۵٪" in customer

    reseller = render_seller_page(collection_id, "رگولاتور", results, "reseller")
    assert "<th>قیمت خرید</th>" not in reseller
    assert "۵٬۰۰۰ تومان" in reseller
    assert "۲۵٪" in reseller

    empty = render_seller_page(collection_id, "", None)
    assert "نام قطعه، شماره قطعه" in empty
    assert "<table>" not in empty


@requires_db
class TestSellerPageDatabase:
    @pytest.fixture(scope="class", autouse=True)
    @staticmethod
    def migrated_db():
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            apply_migrations(conn)

    @pytest.fixture(autouse=True)
    def cleanup(self):
        yield
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            conn.execute("DELETE FROM workspaces WHERE name LIKE 'seller-test-%'")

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
    def _seed_collection(conn: psycopg.Connection, fields: list[tuple]) -> str:
        workspace_id = conn.execute(
            "INSERT INTO workspaces (name)"
            " VALUES ('seller-test-' || gen_random_uuid()::text) RETURNING id"
        ).fetchone()[0]
        collection_id = conn.execute(
            "INSERT INTO collections (workspace_id, name)"
            " VALUES (%s, gen_random_uuid()::text) RETURNING id",
            (workspace_id,),
        ).fetchone()[0]
        for ordinal, (
            name,
            field_type,
            searchable,
            filterable,
            returned,
            restricted,
        ) in enumerate(fields, start=1):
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
    def _seed_item(
        conn: psycopg.Connection,
        collection_id: str,
        external_id: str,
        fields: dict[str, Any],
        text: str,
        vector: list[float],
    ) -> str:
        item_id = conn.execute(
            "INSERT INTO items (collection_id, external_id, fields)"
            " VALUES (%s, %s, %s) RETURNING id",
            (collection_id, external_id, json.dumps(fields)),
        ).fetchone()[0]
        chunk_id = conn.execute(
            "INSERT INTO chunks (item_id, chunk_index, text) VALUES (%s, 0, %s)"
            " RETURNING id",
            (item_id, text),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO vectors (chunk_id, model, embedding)"
            " VALUES (%s, %s, %s::vector)",
            (chunk_id, FakeEmbedder.model_id, json.dumps(vector)),
        )
        return str(item_id)

    @staticmethod
    def _fields() -> list[tuple]:
        return [
            ("name", "text", True, False, True, False),
            ("part_code", "code", True, True, True, False),
            ("shelf", "code", False, True, True, False),
            ("purchase_price", "number", False, True, True, True),
            ("sale_price", "number", False, True, True, False),
            ("description", "text", True, False, True, False),
        ]

    def test_seller_page_shows_seller_columns_and_restricted_purchase_price(
        self, client, conn, embedder
    ):
        collection_id = self._seed_collection(conn, self._fields())
        self._seed_item(
            conn,
            collection_id,
            "SKU-000001",
            {
                "name": "رگولاتور ولتاژ خطی 5 ولت <TO-92>",
                "part_code": "78L05",
                "shelf": "B-14",
                "purchase_price": 4000,
                "sale_price": 12345,
                "description": "رگولاتور ولتاژ 78L05 با بسته TO-92",
            },
            "رگولاتور ولتاژ خطی 5 ولت 78L05 TO-92",
            [1.0, 0.0, 0.0],
        )
        self._seed_item(
            conn,
            collection_id,
            "SKU-000002",
            {
                "name": "خازن الکترولیتی 470 میکروفاراد",
                "part_code": "CAP-470",
                "shelf": "D-07",
                "purchase_price": 1500,
                "sale_price": 3000,
                "description": "خازن الکترولیتی 470 میکروفاراد 25 ولت",
            },
            "خازن الکترولیتی 470 میکروفاراد 25 ولت",
            [0.0, 1.0, 0.0],
        )

        response = client.get(
            f"/seller/{collection_id}", params={"q": "رگولاتور ولتاژ"}
        )
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/html")
        body = response.text
        assert "رگولاتور ولتاژ خطی 5 ولت &lt;TO-92&gt;" in body
        assert "<TO-92>" not in body
        assert "78L05" in body
        assert "B-14" in body
        assert "۴٬۰۰۰ تومان" in body
        assert "۶٬۰۰۰ تومان" in body
        assert "۱۲٬۳۴۵" not in body
        assert "رگولاتور ولتاژ" in embedder.queries

        client.get(f"/seller/{collection_id}", params={"q": "رگولاتور پنج ولت"})
        assert "رگولاتور 5 ولت" in embedder.queries

        customer = client.get(
            f"/seller/{collection_id}",
            params={"q": "رگولاتور ولتاژ", "role": "customer"},
        )
        assert customer.status_code == 200
        assert "<th>قیمت خرید</th>" not in customer.text
        assert "۴٬۰۰۰" not in customer.text
        assert "۶٬۰۰۰ تومان" in customer.text
        assert "۴۵٪" in customer.text

        reseller = client.get(
            f"/seller/{collection_id}",
            params={"q": "رگولاتور ولتاژ", "role": "reseller"},
        )
        assert reseller.status_code == 200
        assert "<th>قیمت خرید</th>" not in reseller.text
        assert "۴٬۰۰۰" not in reseller.text
        assert "۵٬۰۰۰ تومان" in reseller.text
        assert "۲۵٪" in reseller.text

        invalid_role = client.get(
            f"/seller/{collection_id}", params={"q": "رگولاتور", "role": "admin"}
        )
        assert invalid_role.status_code == 422

        code_response = client.get(f"/seller/{collection_id}", params={"q": "78L05"})
        assert code_response.status_code == 200
        assert code_response.text.index(
            "رگولاتور ولتاژ خطی 5 ولت &lt;TO-92&gt;"
        ) < code_response.text.index("خازن الکترولیتی 470 میکروفاراد")

        empty = client.get(f"/seller/{collection_id}")
        assert empty.status_code == 200
        assert "نام قطعه، شماره قطعه" in empty.text
        assert "<table>" not in empty.text

        missing_id = collection_id[:-1] + ("1" if collection_id[-1] != "1" else "2")
        missing = client.get(f"/seller/{missing_id}", params={"q": "x"})
        assert missing.status_code == 404

        logged = conn.execute(
            "SELECT count(*) FROM events WHERE collection_id = %s",
            (UUID(collection_id),),
        ).fetchone()[0]
        assert logged == 0

        failed_query = client.get(
            f"/seller/{collection_id}", params={"q": "zzzznotfound"}
        )
        assert failed_query.status_code == 200
        assert "۲ نتیجه" in failed_query.text
        events = conn.execute(
            "SELECT event_type, payload FROM events WHERE collection_id = %s",
            (UUID(collection_id),),
        ).fetchall()
        assert events == [
            (
                "search_failed",
                {
                    "query": "zzzznotfound",
                    "role": "seller",
                    "reason": "no_lexical_matches",
                },
            )
        ]

    def test_seller_page_escapes_query_and_reports_no_results(self, client, conn):
        collection_id = self._seed_collection(conn, self._fields())
        response = client.get(
            f"/seller/{collection_id}", params={"q": "<script>alert(1)</script>"}
        )
        assert response.status_code == 200
        assert "<script>alert(1)</script>" not in response.text
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in response.text
        assert "نتیجه‌ای پیدا نشد" in response.text

        events = conn.execute(
            "SELECT event_type, payload FROM events WHERE collection_id = %s",
            (UUID(collection_id),),
        ).fetchall()
        assert events == [
            (
                "search_failed",
                {
                    "query": "<script>alert(1)</script>",
                    "role": "seller",
                    "reason": "no_lexical_matches",
                },
            )
        ]

        client.get(f"/seller/{collection_id}")
        count = conn.execute(
            "SELECT count(*) FROM events WHERE collection_id = %s",
            (UUID(collection_id),),
        ).fetchone()[0]
        assert count == 1
