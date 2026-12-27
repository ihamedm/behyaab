"""Analytics event model, personal-data masking and retention (P7.1)."""

from __future__ import annotations

import re
from typing import Any, Literal

import psycopg
from psycopg.types.json import Jsonb

EventType = Literal["search", "search_failed", "click", "rating"]
EVENT_TYPES: tuple[EventType, ...] = ("search", "search_failed", "click", "rating")

DEFAULT_RETENTION_DAYS = 90
MIN_RETENTION_DAYS = 1
MAX_RETENTION_DAYS = 3650

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_IPV4_RE = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
_MOBILE_RE = re.compile(r"(?<!\d)(?:\+98|0098|0)[\s-]?9(?:[\s-]?\d){9}(?!\d)")
_CARD_RE = re.compile(r"(?<!\d)(?:\d{4}[-\s]?){3}\d{4}(?!\d)")
_NATIONAL_ID_RE = re.compile(r"(?<!\d)\d{10}(?!\d)")

_SENSITIVE_KEYS = frozenset(
    {
        "email",
        "phone",
        "mobile",
        "telephone",
        "ip",
        "ip_address",
        "client_ip",
        "user_agent",
        "password",
        "passwd",
        "token",
        "api_key",
        "authorization",
        "cookie",
        "session",
        "session_id",
        "national_id",
        "passport",
        "address",
        "user_id",
        "client_id",
        "user_name",
        "full_name",
        "first_name",
        "last_name",
    }
)


def _normalize_key(key: str) -> str:
    return key.strip().lower().replace("-", "_")


def _mask_string(value: str) -> str:
    value = _EMAIL_RE.sub("[email]", value)
    value = _IPV4_RE.sub("[ip]", value)
    value = _MOBILE_RE.sub("[phone]", value)
    value = _CARD_RE.sub("[card]", value)
    value = _NATIONAL_ID_RE.sub("[id]", value)
    return value


def mask_personal_data(value: Any) -> Any:
    """Return a copy with obvious personal data masked in strings and keys."""
    if isinstance(value, str):
        return _mask_string(value)
    if isinstance(value, dict):
        masked: dict[Any, Any] = {}
        for key, item in value.items():
            if isinstance(key, str) and _normalize_key(key) in _SENSITIVE_KEYS:
                masked[key] = "[masked]"
            else:
                masked[key] = mask_personal_data(item)
        return masked
    if isinstance(value, (list, tuple)):
        return [mask_personal_data(item) for item in value]
    return value


def record_event(
    conn: psycopg.Connection,
    workspace_id: Any,
    event_type: EventType,
    payload: dict[str, Any] | None = None,
    *,
    collection_id: Any = None,
) -> None:
    """Store an analytics event with personal data masked."""
    if event_type not in EVENT_TYPES:
        raise ValueError(f"unknown event type: {event_type}")
    conn.execute(
        "INSERT INTO events (workspace_id, collection_id, event_type, payload)"
        " VALUES (%s, %s, %s, %s)",
        (
            workspace_id,
            collection_id,
            event_type,
            Jsonb(mask_personal_data(payload or {})),
        ),
    )


def record_event_for_collection(
    conn: psycopg.Connection,
    collection_id: Any,
    event_type: EventType,
    payload: dict[str, Any] | None = None,
) -> bool:
    """Store an event for a collection's workspace; False if it is missing."""
    row = conn.execute(
        "SELECT workspace_id FROM collections WHERE id = %s", (collection_id,)
    ).fetchone()
    if row is None:
        return False
    record_event(
        conn,
        row[0],
        event_type,
        payload,
        collection_id=collection_id,
    )
    return True


def get_event_retention_days(conn: psycopg.Connection, workspace_id: Any) -> int:
    row = conn.execute(
        "SELECT event_retention_days FROM workspaces WHERE id = %s",
        (workspace_id,),
    ).fetchone()
    if row is None:
        raise LookupError("workspace not found")
    return int(row[0])


def set_event_retention_days(
    conn: psycopg.Connection, workspace_id: Any, days: int
) -> int:
    if isinstance(days, bool) or not isinstance(days, int):
        raise TypeError("retention days must be an integer")
    if not MIN_RETENTION_DAYS <= days <= MAX_RETENTION_DAYS:
        raise ValueError(
            f"retention days must be between {MIN_RETENTION_DAYS}"
            f" and {MAX_RETENTION_DAYS}"
        )
    cursor = conn.execute(
        "UPDATE workspaces SET event_retention_days = %s, updated_at = now()"
        " WHERE id = %s",
        (days, workspace_id),
    )
    if cursor.rowcount == 0:
        raise LookupError("workspace not found")
    return days


def purge_expired_events(
    conn: psycopg.Connection, workspace_id: Any | None = None
) -> int:
    """Delete events older than each workspace's retention window."""
    sql = (
        "DELETE FROM events e USING workspaces w"
        " WHERE e.workspace_id = w.id"
        " AND e.created_at < now() - (w.event_retention_days * interval '1 day')"
    )
    params: tuple[Any, ...] = ()
    if workspace_id is not None:
        sql += " AND e.workspace_id = %s"
        params = (workspace_id,)
    cursor = conn.execute(sql, params)
    return int(cursor.rowcount or 0)
