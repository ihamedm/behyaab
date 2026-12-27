"""Operational metrics for latency, cost, fallback rate and index freshness (P7.3)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from behyaab.events import ANALYTICS_WINDOW_DAYS


@dataclass(frozen=True)
class LatencyStats:
    samples: int
    average_ms: float | None
    p50_ms: float | None
    p95_ms: float | None


@dataclass(frozen=True)
class UsageSummary:
    answer_count: int
    fallback_count: int
    cost_usd: float
    total_tokens: int

    @property
    def fallback_rate(self) -> float | None:
        if self.answer_count == 0:
            return None
        return round(100.0 * self.fallback_count / self.answer_count, 2)


@dataclass(frozen=True)
class CollectionFreshness:
    collection_id: UUID
    collection_name: str
    last_indexed_at: datetime | None
    item_count: int
    unindexed_items: int
    queued_jobs: int
    running_jobs: int
    failed_jobs: int


def _validate_days(days: int) -> None:
    if days < 1:
        raise ValueError("metrics window must be at least one day")


def answer_latency(
    conn: psycopg.Connection,
    workspace_id: Any,
    *,
    days: int = ANALYTICS_WINDOW_DAYS,
) -> LatencyStats:
    _validate_days(days)
    row = conn.execute(
        "SELECT count(*), avg(latency_ms)::float8,"
        " percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms)::float8,"
        " percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms)::float8"
        " FROM llm_usage"
        " WHERE workspace_id = %s"
        " AND created_at >= now() - (%s * interval '1 day')",
        (workspace_id, days),
    ).fetchone()
    assert row is not None
    return LatencyStats(
        samples=int(row[0]),
        average_ms=float(row[1]) if row[1] is not None else None,
        p50_ms=float(row[2]) if row[2] is not None else None,
        p95_ms=float(row[3]) if row[3] is not None else None,
    )


def search_latency(
    conn: psycopg.Connection,
    workspace_id: Any,
    *,
    days: int = ANALYTICS_WINDOW_DAYS,
) -> LatencyStats:
    _validate_days(days)
    row = conn.execute(
        "SELECT count(*),"
        " avg((payload->>'latency_ms')::int)::float8,"
        " percentile_cont(0.5) WITHIN GROUP"
        "   (ORDER BY (payload->>'latency_ms')::int)::float8,"
        " percentile_cont(0.95) WITHIN GROUP"
        "   (ORDER BY (payload->>'latency_ms')::int)::float8"
        " FROM events"
        " WHERE workspace_id = %s AND event_type = 'search'"
        " AND payload->>'latency_ms' ~ '^[0-9]+$'"
        " AND created_at >= now() - (%s * interval '1 day')",
        (workspace_id, days),
    ).fetchone()
    assert row is not None
    return LatencyStats(
        samples=int(row[0]),
        average_ms=float(row[1]) if row[1] is not None else None,
        p50_ms=float(row[2]) if row[2] is not None else None,
        p95_ms=float(row[3]) if row[3] is not None else None,
    )


def usage_summary(
    conn: psycopg.Connection,
    workspace_id: Any,
    *,
    days: int = ANALYTICS_WINDOW_DAYS,
) -> UsageSummary:
    _validate_days(days)
    row = conn.execute(
        "SELECT count(*), COALESCE(SUM(cost_usd), 0)::float8,"
        " COALESCE(SUM(total_tokens), 0),"
        " count(*) FILTER ("
        "   WHERE cardinality(attempts) > 1"
        "   OR (status = 'results_only' AND cardinality(attempts) > 0)"
        " )"
        " FROM llm_usage"
        " WHERE workspace_id = %s"
        " AND created_at >= now() - (%s * interval '1 day')",
        (workspace_id, days),
    ).fetchone()
    assert row is not None
    return UsageSummary(
        answer_count=int(row[0]),
        fallback_count=int(row[3]),
        cost_usd=float(row[1]),
        total_tokens=int(row[2]),
    )


def collection_freshness(
    conn: psycopg.Connection, workspace_id: Any
) -> list[CollectionFreshness]:
    rows = conn.execute(
        "SELECT c.id, c.name,"
        " (SELECT max(j.finished_at) FROM jobs j"
        "   WHERE j.collection_id = c.id AND j.kind = 'index_item'"
        "   AND j.status = 'done'),"
        " (SELECT count(*) FROM items i WHERE i.collection_id = c.id),"
        " (SELECT count(*) FROM items i"
        "   WHERE i.collection_id = c.id AND i.content_hash IS NULL),"
        " (SELECT count(*) FROM jobs j WHERE j.collection_id = c.id"
        "   AND j.kind = 'index_item' AND j.status = 'queued'),"
        " (SELECT count(*) FROM jobs j WHERE j.collection_id = c.id"
        "   AND j.kind = 'index_item' AND j.status = 'running'),"
        " (SELECT count(*) FROM jobs j WHERE j.collection_id = c.id"
        "   AND j.kind = 'index_item' AND j.status = 'failed')"
        " FROM collections c WHERE c.workspace_id = %s"
        " ORDER BY c.created_at DESC, c.name",
        (workspace_id,),
    ).fetchall()
    return [
        CollectionFreshness(
            collection_id=row[0],
            collection_name=row[1],
            last_indexed_at=row[2],
            item_count=int(row[3]),
            unindexed_items=int(row[4]),
            queued_jobs=int(row[5]),
            running_jobs=int(row[6]),
            failed_jobs=int(row[7]),
        )
        for row in rows
    ]
