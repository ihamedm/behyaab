"""Conversation memory for cited answers (P5.5)."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from behyaab.generation import ChatMessage

MAX_HISTORY_MESSAGES = 8


@dataclass(frozen=True)
class Conversation:
    id: UUID
    workspace_id: UUID
    collection_id: UUID


def create_conversation(
    conn: psycopg.Connection,
    workspace_id: UUID,
    collection_id: UUID,
) -> UUID:
    row = conn.execute(
        "INSERT INTO conversations (workspace_id, collection_id)"
        " VALUES (%s, %s) RETURNING id",
        (workspace_id, collection_id),
    ).fetchone()
    assert row is not None
    return row[0]


def get_conversation(
    conn: psycopg.Connection,
    conversation_id: UUID,
    workspace_id: UUID,
    collection_id: UUID,
) -> Conversation | None:
    row = conn.execute(
        "SELECT id, workspace_id, collection_id FROM conversations"
        " WHERE id = %s AND workspace_id = %s AND collection_id = %s",
        (conversation_id, workspace_id, collection_id),
    ).fetchone()
    if row is None:
        return None
    return Conversation(id=row[0], workspace_id=row[1], collection_id=row[2])


def load_history(
    conn: psycopg.Connection,
    conversation_id: UUID,
    *,
    allow_restricted: bool,
    limit: int = MAX_HISTORY_MESSAGES,
) -> list[ChatMessage]:
    """Return prior messages in chronological order.

    Messages produced under a restricted-scope key are hidden from public keys.
    """
    rows = conn.execute(
        "SELECT role, content FROM conversation_messages"
        " WHERE conversation_id = %s AND (NOT restricted OR %s)"
        " ORDER BY created_at DESC, id DESC LIMIT %s",
        (conversation_id, allow_restricted, limit),
    ).fetchall()
    return [ChatMessage(role=role, content=content) for role, content in reversed(rows)]


def append_message(
    conn: psycopg.Connection,
    conversation_id: UUID,
    role: str,
    content: str,
    *,
    rewritten_query: str | None = None,
    restricted: bool = False,
    citations: list[dict[str, object]] | None = None,
) -> None:
    conn.execute(
        "INSERT INTO conversation_messages"
        " (conversation_id, role, content, rewritten_query, restricted, citations)"
        " VALUES (%s, %s, %s, %s, %s, %s)",
        (
            conversation_id,
            role,
            content,
            rewritten_query,
            restricted,
            Jsonb(citations or []),
        ),
    )
    conn.execute(
        "UPDATE conversations SET updated_at = now() WHERE id = %s",
        (conversation_id,),
    )
