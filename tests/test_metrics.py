"""Tests for latency, cost, fallback-rate and index-freshness metrics (P7.3)."""

from __future__ import annotations

import os
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from behyaab.auth import COOKIE_NAME, create_session, create_user
from behyaab.db import apply_migrations, get_db
from behyaab.events import record_event
from behyaab.i18n import LANG_COOKIE
from behyaab.main import create_app
from behyaab.metrics import (
    answer_latency,
    collection_freshness,
    search_latency,
    usage_summary,
)
from behyaab.usage import Usage, record_usage

TEST_DB_URL = os.environ.get("BEHYAAB_TEST_DATABASE_URL")
requires_db = pytest.mark.skipif(
    not TEST_DB_URL, reason="BEHYAAB_TEST_DATABASE_URL is not set"
)


def _usage(
    *,
    provider: str,
    attempts: tuple[str, ...],
    latency_ms: int,
    cost_usd: float = 0.0,
    total_tokens: int = 10,
) -> Usage:
    return Usage(
        provider=provider,
        model="test-model",
        prompt_tokens=total_tokens // 2,
        completion_tokens=total_tokens - total_tokens // 2,
        total_tokens=total_tokens,
        cost_usd=cost_usd,
        latency_ms=latency_ms,
        estimated=False,
        attempts=attempts,
    )


@requires_db
class TestMetrics:
    @pytest.fixture(scope="class", autouse=True)
    @staticmethod
    def migrated_db():
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            apply_migrations(conn)

    @pytest.fixture(autouse=True)
    def cleanup(self):
        yield
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            conn.execute("DELETE FROM workspaces WHERE name LIKE 'metrics-test-%'")

    @pytest.fixture()
    def conn(self):
        with psycopg.connect(TEST_DB_URL, autocommit=True) as connection:
            yield connection

    @pytest.fixture()
    def workspace(self, conn):
        return conn.execute(
            "INSERT INTO workspaces (name)"
            " VALUES ('metrics-test-' || gen_random_uuid()::text) RETURNING id"
        ).fetchone()[0]

    @pytest.fixture()
    def collection(self, conn, workspace):
        return conn.execute(
            "INSERT INTO collections (workspace_id, name)"
            " VALUES (%s, gen_random_uuid()::text) RETURNING id",
            (workspace,),
        ).fetchone()[0]

    @pytest.fixture()
    def client(self):
        app = create_app()

        def override_get_db():
            with psycopg.connect(TEST_DB_URL, autocommit=True) as connection:
                yield connection

        app.dependency_overrides[get_db] = override_get_db
        with TestClient(app) as test_client:
            yield test_client

    def test_usage_latency_cost_and_fallback_summary(self, conn, workspace, collection):
        record_usage(
            conn,
            workspace,
            collection,
            _usage(
                provider="cloud",
                attempts=("cloud",),
                latency_ms=100,
                cost_usd=0.001,
                total_tokens=10,
            ),
            status="ok",
        )
        record_usage(
            conn,
            workspace,
            collection,
            _usage(
                provider="local",
                attempts=("cloud", "local"),
                latency_ms=200,
                total_tokens=20,
            ),
            status="ok",
        )
        record_usage(
            conn,
            workspace,
            collection,
            _usage(
                provider="results-only",
                attempts=("cloud",),
                latency_ms=300,
                total_tokens=0,
            ),
            status="results_only",
        )
        stored = conn.execute(
            "SELECT provider, attempts FROM llm_usage"
            " WHERE workspace_id = %s ORDER BY latency_ms",
            (workspace,),
        ).fetchall()
        assert stored == [
            ("cloud", ["cloud"]),
            ("local", ["cloud", "local"]),
            ("results-only", ["cloud"]),
        ]
        conn.execute(
            "INSERT INTO llm_usage"
            " (workspace_id, collection_id, provider, model, latency_ms,"
            "  cost_usd, total_tokens, status, attempts, created_at)"
            " VALUES (%s, %s, 'cloud', 'old', 999, 9.0, 999, 'ok',"
            "  ARRAY['cloud','local'], now() - interval '31 days')",
            (workspace, collection),
        )

        for event_latency in (40, 60):
            record_event(
                conn,
                workspace,
                "search",
                {"query": "x", "latency_ms": event_latency},
                collection_id=collection,
            )
        record_event(conn, workspace, "search", {"query": "no-latency"})
        conn.execute(
            "INSERT INTO events (workspace_id, event_type, payload, created_at)"
            " VALUES (%s, 'search', '{\"latency_ms\": 500}',"
            " now() - interval '31 days')",
            (workspace,),
        )

        latency = answer_latency(conn, workspace)
        assert latency.samples == 3
        assert latency.average_ms == pytest.approx(200.0)
        assert latency.p50_ms == pytest.approx(200.0)
        assert latency.p95_ms == pytest.approx(290.0)

        search = search_latency(conn, workspace)
        assert search.samples == 2
        assert search.average_ms == pytest.approx(50.0)
        assert search.p50_ms == pytest.approx(50.0)
        assert search.p95_ms == pytest.approx(59.0)

        usage = usage_summary(conn, workspace)
        assert usage.answer_count == 3
        assert usage.fallback_count == 2
        assert usage.fallback_rate == pytest.approx(66.67, abs=0.01)
        assert usage.cost_usd == pytest.approx(0.001)
        assert usage.total_tokens == 30

        empty_ws = conn.execute(
            "INSERT INTO workspaces (name)"
            " VALUES ('metrics-test-empty-' || gen_random_uuid()::text) RETURNING id"
        ).fetchone()[0]
        assert answer_latency(conn, empty_ws).samples == 0
        assert usage_summary(conn, empty_ws).fallback_rate is None
        with pytest.raises(ValueError):
            answer_latency(conn, workspace, days=0)

    def test_collection_freshness_counts_and_last_indexed(self, conn, workspace):
        first = conn.execute(
            "INSERT INTO collections (workspace_id, name)"
            " VALUES (%s, 'First') RETURNING id",
            (workspace,),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO collections (workspace_id, name) VALUES (%s, 'Second')",
            (workspace,),
        )
        for external_id, content_hash in (
            ("SKU-1", "h1"),
            ("SKU-2", None),
            ("SKU-3", "h3"),
        ):
            conn.execute(
                "INSERT INTO items (collection_id, external_id, content_hash)"
                " VALUES (%s, %s, %s)",
                (first, external_id, content_hash),
            )
        job_rows = [
            ("done", "index_item", "now() - interval '5 minutes'"),
            ("queued", "index_item", None),
            ("running", "index_item", None),
            ("failed", "index_item", None),
            ("done", "crawl_source", "now()"),
        ]
        for status, kind, finished in job_rows:
            finished_sql = finished or "NULL"
            conn.execute(
                "INSERT INTO jobs"
                " (workspace_id, collection_id, kind, status, finished_at)"
                f" VALUES (%s, %s, %s, %s, {finished_sql})",
                (workspace, first, kind, status),
            )
        rows = {
            row.collection_name: row for row in collection_freshness(conn, workspace)
        }
        assert set(rows) == {"First", "Second"}
        assert rows["First"].item_count == 3
        assert rows["First"].unindexed_items == 1
        assert rows["First"].queued_jobs == 1
        assert rows["First"].running_jobs == 1
        assert rows["First"].failed_jobs == 1
        assert rows["First"].last_indexed_at is not None
        assert rows["Second"].item_count == 0
        assert rows["Second"].last_indexed_at is None
        assert rows["Second"].queued_jobs == 0

    def test_analytics_dashboard_shows_operational_metrics(
        self, client, conn, workspace, collection
    ):
        owner = create_user(
            conn,
            workspace,
            f"owner-{uuid4().hex}@metrics-test.example",
            "secret-pass-123",
            role="owner",
        )
        client.cookies.set(COOKIE_NAME, create_session(conn, owner.id))
        record_usage(
            conn,
            workspace,
            collection,
            _usage(
                provider="local",
                attempts=("cloud", "local"),
                latency_ms=120,
                total_tokens=15,
            ),
            status="ok",
        )
        record_event(
            conn,
            workspace,
            "search",
            {"query": "regulator", "latency_ms": 25, "zero_results": False},
            collection_id=collection,
        )
        conn.execute(
            "INSERT INTO items (collection_id, external_id, content_hash)"
            " VALUES (%s, 'SKU-1', 'h1'), (%s, 'SKU-2', NULL)",
            (collection, collection),
        )
        conn.execute(
            "INSERT INTO jobs (workspace_id, collection_id, kind, status, finished_at)"
            " VALUES (%s, %s, 'index_item', 'done', now())",
            (workspace, collection),
        )
        collection_name = conn.execute(
            "SELECT name FROM collections WHERE id = %s", (collection,)
        ).fetchone()[0]

        page = client.get("/dashboard/analytics?lang=en")
        assert page.status_code == 200
        for text in (
            "Latency",
            "Average (ms)",
            "120.0",
            "25.0",
            "Cost & fallback rate",
            "Fallbacks",
            "1 (100.0%)",
            "Cost (USD)",
            "$0.0000",
            "Index freshness",
            "Unindexed",
            collection_name,
        ):
            assert text in page.text

        client.cookies.set(LANG_COOKIE, "fa")
        persian = client.get("/dashboard/analytics")
        for text in ("تأخیر", "هزینه و نرخ جایگزینی", "تازگی نمایه‌سازی", "۱۲۰.۰"):
            assert text in persian.text
