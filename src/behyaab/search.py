"""Vector search over a collection with server-side field filtering."""

from __future__ import annotations

import json
from typing import Annotated, Any
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, field_validator

from behyaab.db import get_db
from behyaab.embeddings import Embedder, create_embedder

router = APIRouter(prefix="/collections/{collection_id}/search", tags=["search"])

FilterValue = str | int | float | bool


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    filters: dict[str, FilterValue] = Field(default_factory=dict)
    limit: int = Field(default=10, ge=1, le=100)

    @field_validator("query")
    @classmethod
    def strip_query(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("query must not be blank")
        return value


class SearchResult(BaseModel):
    id: UUID
    external_id: str
    fields: dict[str, Any]
    score: float


def get_embedder(request: Request) -> Embedder:
    embedder = getattr(request.app.state, "embedder", None)
    if embedder is None:
        embedder = create_embedder()
        request.app.state.embedder = embedder
    return embedder


@router.post("", response_model=list[SearchResult])
def search_collection(
    collection_id: UUID,
    body: SearchRequest,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
    embedder: Annotated[Embedder, Depends(get_embedder)],
) -> list[SearchResult]:
    if (
        conn.execute(
            "SELECT 1 FROM collections WHERE id = %s", (collection_id,)
        ).fetchone()
        is None
    ):
        raise HTTPException(status_code=404, detail="collection not found")

    field_rows = conn.execute(
        "SELECT name, filterable, returned, restricted FROM collection_fields"
        " WHERE collection_id = %s",
        (collection_id,),
    ).fetchall()
    schema = {
        row[0]: {"filterable": row[1], "returned": row[2], "restricted": row[3]}
        for row in field_rows
    }
    for name in body.filters:
        meta = schema.get(name)
        if meta is None or not meta["filterable"] or meta["restricted"]:
            raise HTTPException(
                status_code=422, detail=f"filter not allowed on field: {name}"
            )
    returned = {
        name
        for name, meta in schema.items()
        if meta["returned"] and not meta["restricted"]
    }

    vector = json.dumps([float(value) for value in embedder.embed_query(body.query)])
    where = ["i.collection_id = %s", "v.model = %s"]
    params: list[Any] = [vector, collection_id, embedder.model_id]
    if body.filters:
        where.append("i.fields @> %s::jsonb")
        params.append(Jsonb(body.filters))
    params.extend([vector, body.limit])
    rows = conn.execute(
        "WITH scored AS ("
        " SELECT DISTINCT ON (i.id) i.id, i.external_id, i.fields,"
        " 1 - (v.embedding <=> %s::vector) AS score"
        " FROM vectors v"
        " JOIN chunks c ON c.id = v.chunk_id"
        " JOIN items i ON i.id = c.item_id"
        f" WHERE {' AND '.join(where)}"
        " ORDER BY i.id, v.embedding <=> %s::vector"
        ")"
        " SELECT id, external_id, fields, score FROM scored"
        " ORDER BY score DESC, id LIMIT %s",
        params,
    ).fetchall()
    return [
        SearchResult(
            id=row[0],
            external_id=row[1],
            fields={name: value for name, value in row[2].items() if name in returned},
            score=float(row[3]),
        )
        for row in rows
    ]
