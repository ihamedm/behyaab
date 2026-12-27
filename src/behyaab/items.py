"""Items API: idempotent upsert, bulk upsert and delete by external_id."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, field_validator

from behyaab.api_keys import ApiKeyContext, require_write_key
from behyaab.db import get_db
from behyaab.jobs import enqueue_item_job

router = APIRouter(prefix="/collections/{collection_id}/items", tags=["items"])


class ItemInput(BaseModel):
    external_id: str = Field(min_length=1, max_length=512)
    fields: dict[str, Any] = Field(default_factory=dict)

    @field_validator("external_id")
    @classmethod
    def strip_external_id(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("external_id must not be blank")
        return value


class BulkItems(BaseModel):
    items: list[ItemInput] = Field(default_factory=list, max_length=1000)


class ItemOut(BaseModel):
    id: UUID
    collection_id: UUID
    external_id: str
    fields: dict[str, Any]
    content_hash: str | None
    created_at: datetime
    updated_at: datetime


def _ensure_collection(
    conn: psycopg.Connection, workspace_id: UUID, collection_id: UUID
) -> None:
    row = conn.execute(
        "SELECT 1 FROM collections WHERE id = %s AND workspace_id = %s",
        (collection_id, workspace_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="collection not found")


def _upsert(conn: psycopg.Connection, collection_id: UUID, item: ItemInput) -> ItemOut:
    try:
        row = conn.execute(
            "INSERT INTO items (collection_id, external_id, fields)"
            " VALUES (%s, %s, %s)"
            " ON CONFLICT (collection_id, external_id) DO UPDATE"
            " SET fields = EXCLUDED.fields, updated_at = now()"
            " RETURNING id, collection_id, external_id, fields, content_hash,"
            " created_at, updated_at",
            (collection_id, item.external_id, Jsonb(item.fields)),
        ).fetchone()
    except psycopg.errors.ForeignKeyViolation as exc:
        raise HTTPException(status_code=404, detail="collection not found") from exc
    assert row is not None
    return ItemOut(
        id=row[0],
        collection_id=row[1],
        external_id=row[2],
        fields=row[3],
        content_hash=row[4],
        created_at=row[5],
        updated_at=row[6],
    )


@router.post("", response_model=ItemOut)
def upsert_item(
    collection_id: UUID,
    item: ItemInput,
    key: Annotated[ApiKeyContext, Depends(require_write_key)],
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> ItemOut:
    _ensure_collection(conn, key.workspace_id, collection_id)
    with conn.transaction():
        result = _upsert(conn, collection_id, item)
        enqueue_item_job(conn, collection_id, result.id)
    return result


@router.post("/bulk", response_model=list[ItemOut])
def bulk_upsert_items(
    collection_id: UUID,
    payload: BulkItems,
    key: Annotated[ApiKeyContext, Depends(require_write_key)],
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> list[ItemOut]:
    _ensure_collection(conn, key.workspace_id, collection_id)
    with conn.transaction():
        results = [_upsert(conn, collection_id, item) for item in payload.items]
        for item_id in {result.id for result in results}:
            enqueue_item_job(conn, collection_id, item_id)
    return results


@router.delete("/{external_id}", status_code=204)
def delete_item(
    collection_id: UUID,
    external_id: str,
    key: Annotated[ApiKeyContext, Depends(require_write_key)],
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> None:
    _ensure_collection(conn, key.workspace_id, collection_id)
    external_id = external_id.strip()
    if not external_id:
        raise HTTPException(status_code=422, detail="external_id must not be blank")
    conn.execute(
        "DELETE FROM items WHERE collection_id = %s AND external_id = %s",
        (collection_id, external_id),
    )
