"""Jobs API helpers and job status endpoint."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException
from psycopg.types.json import Jsonb
from pydantic import BaseModel

from behyaab.api_keys import ApiKeyContext, require_write_key
from behyaab.db import get_db

router = APIRouter(prefix="/jobs", tags=["jobs"])


class JobOut(BaseModel):
    id: UUID
    workspace_id: UUID | None
    collection_id: UUID | None
    kind: str
    payload: dict[str, Any]
    status: str
    attempts: int
    max_attempts: int
    run_after: datetime
    started_at: datetime | None
    finished_at: datetime | None
    error: str | None
    created_at: datetime
    updated_at: datetime


def enqueue_item_job(
    conn: psycopg.Connection, collection_id: UUID, item_id: UUID
) -> UUID:
    """Insert an index_item job for an item, using the collection's workspace."""
    row = conn.execute(
        "INSERT INTO jobs (workspace_id, collection_id, kind, payload)"
        " SELECT c.workspace_id, c.id, 'index_item', %s"
        " FROM collections c WHERE c.id = %s"
        " RETURNING id",
        (Jsonb({"item_id": str(item_id)}), collection_id),
    ).fetchone()
    if row is None:
        raise LookupError(f"collection not found: {collection_id}")
    return row[0]


@router.get("/{job_id}", response_model=JobOut)
def get_job(
    job_id: UUID,
    key: Annotated[ApiKeyContext, Depends(require_write_key)],
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> JobOut:
    row = conn.execute(
        "SELECT id, workspace_id, collection_id, kind, payload, status, attempts,"
        " max_attempts, run_after, started_at, finished_at, error, created_at,"
        " updated_at FROM jobs WHERE id = %s AND workspace_id = %s",
        (job_id, key.workspace_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="job not found")
    return JobOut(
        id=row[0],
        workspace_id=row[1],
        collection_id=row[2],
        kind=row[3],
        payload=row[4],
        status=row[5],
        attempts=row[6],
        max_attempts=row[7],
        run_after=row[8],
        started_at=row[9],
        finished_at=row[10],
        error=row[11],
        created_at=row[12],
        updated_at=row[13],
    )
