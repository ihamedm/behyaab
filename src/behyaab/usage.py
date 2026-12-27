"""LLM usage accounting: tokens, cost, latency and workspace spend limits (P5.7).

Provider-reported token usage is used when available; otherwise tokens are
estimated from character length so usage is still logged. Cost is computed
from the configured cloud prices per million tokens and is zero for local
providers. Spend limits are checked before an answer calls a model and apply
to recorded ``llm_usage`` rows for the current UTC day and month.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import psycopg

from behyaab.config import settings
from behyaab.fallback import FallbackOutcome
from behyaab.generation import ChatMessage

logger = logging.getLogger("behyaab.usage")

# Rough offline fallback when a provider does not report token usage.
CHARS_PER_TOKEN = 4


class SpendLimitExceeded(RuntimeError):
    """Raised when a workspace has reached its daily or monthly spend limit."""

    def __init__(self, period: str, spent_usd: float, limit_usd: float) -> None:
        self.period = period
        self.spent_usd = spent_usd
        self.limit_usd = limit_usd
        super().__init__(
            f"workspace {period} spend limit reached "
            f"({spent_usd:.4f} of {limit_usd:.4f} USD)"
        )


@dataclass(frozen=True)
class Usage:
    """Token, cost and latency figures for one answer request."""

    provider: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cost_usd: float
    latency_ms: int
    estimated: bool
    attempts: tuple[str, ...] = ()

    def as_dict(
        self,
        *,
        status: str,
        workspace_id: UUID,
        collection_id: UUID,
    ) -> dict[str, Any]:
        return {
            "workspace_id": str(workspace_id),
            "collection_id": str(collection_id),
            "status": status,
            "provider": self.provider,
            "model": self.model,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "cost_usd": self.cost_usd,
            "latency_ms": self.latency_ms,
            "estimated": self.estimated,
            "attempts": list(self.attempts),
        }


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, math.ceil(len(text) / CHARS_PER_TOKEN))


def _estimate_prompt_tokens(messages: Sequence[ChatMessage]) -> int:
    return sum(estimate_tokens(message.content) for message in messages)


def compute_cost(
    provider: str,
    prompt_tokens: int,
    completion_tokens: int,
) -> float:
    if provider != "cloud":
        return 0.0
    input_price = max(0.0, float(settings.cloud_llm_input_cost_per_million_usd))
    output_price = max(0.0, float(settings.cloud_llm_output_cost_per_million_usd))
    cost = (prompt_tokens * input_price + completion_tokens * output_price) / 1_000_000
    return round(cost, 8)


def usage_from_outcome(
    outcome: FallbackOutcome | None,
    messages: Sequence[ChatMessage],
    text: str,
    latency_ms: int,
) -> Usage:
    """Build usage figures from a fallback outcome, estimating missing tokens."""
    if outcome is None:
        return Usage(
            provider="none",
            model="",
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=0,
            cost_usd=0.0,
            latency_ms=0,
            estimated=False,
        )
    result = outcome.result
    if result is None:
        return Usage(
            provider=outcome.provider,
            model="",
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=0,
            cost_usd=0.0,
            latency_ms=latency_ms,
            estimated=False,
            attempts=outcome.attempts,
        )
    prompt_tokens = result.prompt_tokens
    completion_tokens = result.completion_tokens
    estimated = prompt_tokens is None or completion_tokens is None
    if prompt_tokens is None:
        prompt_tokens = _estimate_prompt_tokens(messages)
    if completion_tokens is None:
        completion_tokens = estimate_tokens(text or result.text)
    total_tokens = (
        result.total_tokens
        if result.total_tokens is not None
        else prompt_tokens + completion_tokens
    )
    return Usage(
        provider=outcome.provider,
        model=result.model,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total_tokens,
        cost_usd=compute_cost(outcome.provider, prompt_tokens, completion_tokens),
        latency_ms=latency_ms,
        estimated=estimated,
        attempts=outcome.attempts,
    )


def _period_starts(now: datetime | None = None) -> tuple[datetime, datetime]:
    current = now or datetime.now(UTC)
    day_start = current.replace(hour=0, minute=0, second=0, microsecond=0)
    month_start = day_start.replace(day=1)
    return day_start, month_start


def spend_since(
    conn: psycopg.Connection,
    workspace_id: UUID,
    since: datetime,
) -> float:
    row = conn.execute(
        "SELECT COALESCE(SUM(cost_usd), 0) FROM llm_usage"
        " WHERE workspace_id = %s AND created_at >= %s",
        (workspace_id, since),
    ).fetchone()
    return float(row[0]) if row else 0.0


def check_spend_limits(
    conn: psycopg.Connection,
    workspace_id: UUID,
    *,
    now: datetime | None = None,
) -> None:
    """Raise SpendLimitExceeded when the workspace is at a configured limit."""
    day_start, month_start = _period_starts(now)
    daily_limit = float(settings.daily_spend_limit_usd)
    if daily_limit > 0:
        spent = spend_since(conn, workspace_id, day_start)
        if spent >= daily_limit:
            raise SpendLimitExceeded("daily", spent, daily_limit)
    monthly_limit = float(settings.monthly_spend_limit_usd)
    if monthly_limit > 0:
        spent = spend_since(conn, workspace_id, month_start)
        if spent >= monthly_limit:
            raise SpendLimitExceeded("monthly", spent, monthly_limit)


def record_usage(
    conn: psycopg.Connection,
    workspace_id: UUID,
    collection_id: UUID,
    usage: Usage,
    *,
    status: str,
) -> dict[str, Any]:
    """Persist one usage row and emit a structured JSON log line."""
    conn.execute(
        "INSERT INTO llm_usage"
        " (workspace_id, collection_id, provider, model, prompt_tokens,"
        "  completion_tokens, total_tokens, cost_usd, latency_ms, status,"
        "  estimated, attempts)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            workspace_id,
            collection_id,
            usage.provider,
            usage.model,
            usage.prompt_tokens,
            usage.completion_tokens,
            usage.total_tokens,
            usage.cost_usd,
            usage.latency_ms,
            status,
            usage.estimated,
            list(usage.attempts),
        ),
    )
    logged = usage.as_dict(
        status=status,
        workspace_id=workspace_id,
        collection_id=collection_id,
    )
    logger.info(
        "answer usage: status=%s provider=%s model=%s"
        " prompt_tokens=%d completion_tokens=%d total_tokens=%d"
        " cost_usd=%.8f latency_ms=%d estimated=%s",
        status,
        usage.provider,
        usage.model,
        usage.prompt_tokens,
        usage.completion_tokens,
        usage.total_tokens,
        usage.cost_usd,
        usage.latency_ms,
        usage.estimated,
        extra={"usage": logged},
    )
    return logged
