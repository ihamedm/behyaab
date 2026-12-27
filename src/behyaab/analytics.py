"""Public analytics event ingestion for clicks and ratings (P7.2)."""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, model_validator

from behyaab.api_keys import ApiKeyContext, require_search_key
from behyaab.db import get_db
from behyaab.events import record_event

router = APIRouter(tags=["analytics"])


class EventRequest(BaseModel):
    event_type: Literal["click", "rating"]
    query: str = Field(default="", max_length=2000)
    external_id: str = Field(default="", max_length=500)
    rating: int | None = Field(default=None, ge=1, le=5)

    @model_validator(mode="after")
    def validate_payload(self) -> EventRequest:
        self.query = self.query.strip()
        self.external_id = self.external_id.strip()
        if self.event_type == "click" and not self.external_id:
            raise ValueError("external_id is required for click")
        if self.event_type == "rating" and self.rating is None:
            raise ValueError("rating is required for rating")
        return self


@router.post("/collections/{collection_id}/events", status_code=202)
def ingest_event(
    collection_id: UUID,
    body: EventRequest,
    key: Annotated[ApiKeyContext, Depends(require_search_key)],
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> dict[str, str]:
    exists = conn.execute(
        "SELECT 1 FROM collections WHERE id = %s AND workspace_id = %s",
        (collection_id, key.workspace_id),
    ).fetchone()
    if exists is None:
        raise HTTPException(status_code=404, detail="collection not found")
    payload = body.model_dump(exclude={"event_type"}, exclude_none=True)
    record_event(
        conn,
        key.workspace_id,
        body.event_type,
        payload,
        collection_id=collection_id,
    )
    return {"status": "accepted"}
