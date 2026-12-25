"""Workspace API keys: hashed storage, scopes and X-API-Key authentication."""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, Field, field_validator

from behyaab.db import get_db

SEARCH_SCOPE = "search"
RESTRICTED_SCOPE = "restricted"

router = APIRouter(tags=["api keys"])
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


class ApiKeyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    scopes: list[Literal["search", "restricted"]] = Field(
        default_factory=lambda: [SEARCH_SCOPE], min_length=1
    )

    @field_validator("name")
    @classmethod
    def strip_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("name must not be blank")
        return value

    @field_validator("scopes")
    @classmethod
    def unique_scopes(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(value))


class ApiKeyOut(BaseModel):
    id: UUID
    workspace_id: UUID
    name: str
    key_prefix: str
    scopes: list[str]
    created_at: datetime


class ApiKeyCreated(ApiKeyOut):
    token: str


@dataclass(frozen=True)
class ApiKeyContext:
    key_id: UUID
    workspace_id: UUID
    scopes: frozenset[str]


def hash_api_key(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_api_key(
    conn: psycopg.Connection,
    workspace_id: UUID,
    name: str,
    scopes: list[str] | tuple[str, ...] = (SEARCH_SCOPE,),
) -> tuple[ApiKeyOut, str]:
    """Create a workspace key and return its metadata plus the one-time token."""
    if (
        conn.execute(
            "SELECT 1 FROM workspaces WHERE id = %s", (workspace_id,)
        ).fetchone()
        is None
    ):
        raise LookupError(f"workspace not found: {workspace_id}")
    token = f"bhk_{secrets.token_urlsafe(32)}"
    row = conn.execute(
        "INSERT INTO api_keys (workspace_id, name, key_prefix, key_hash, scopes)"
        " VALUES (%s, %s, %s, %s, %s::text[])"
        " RETURNING id, workspace_id, name, key_prefix, scopes, created_at",
        (
            workspace_id,
            name,
            token[:12],
            hash_api_key(token),
            list(scopes),
        ),
    ).fetchone()
    assert row is not None
    return (
        ApiKeyOut(
            id=row[0],
            workspace_id=row[1],
            name=row[2],
            key_prefix=row[3],
            scopes=row[4],
            created_at=row[5],
        ),
        token,
    )


def require_search_key(
    conn: Annotated[psycopg.Connection, Depends(get_db)],
    token: Annotated[str | None, Depends(api_key_header)],
) -> ApiKeyContext:
    if not token or not token.strip():
        raise HTTPException(
            status_code=401,
            detail="API key required",
            headers={"WWW-Authenticate": "ApiKey"},
        )
    row = conn.execute(
        "SELECT id, workspace_id, scopes FROM api_keys"
        " WHERE key_hash = %s AND revoked_at IS NULL",
        (hash_api_key(token.strip()),),
    ).fetchone()
    if row is None:
        raise HTTPException(
            status_code=401,
            detail="invalid or revoked API key",
            headers={"WWW-Authenticate": "ApiKey"},
        )
    scopes = frozenset(row[2])
    if SEARCH_SCOPE not in scopes:
        raise HTTPException(status_code=403, detail="API key lacks search scope")
    return ApiKeyContext(key_id=row[0], workspace_id=row[1], scopes=scopes)


@router.post(
    "/workspaces/{workspace_id}/api-keys",
    response_model=ApiKeyCreated,
    status_code=201,
)
def issue_api_key(
    workspace_id: UUID,
    body: ApiKeyCreate,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> ApiKeyCreated:
    try:
        key, token = create_api_key(conn, workspace_id, body.name, body.scopes)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="workspace not found") from exc
    return ApiKeyCreated(**key.model_dump(), token=token)


@router.delete("/workspaces/{workspace_id}/api-keys/{key_id}", status_code=204)
def revoke_api_key(
    workspace_id: UUID,
    key_id: UUID,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> None:
    row = conn.execute(
        "UPDATE api_keys SET revoked_at = COALESCE(revoked_at, now())"
        " WHERE id = %s AND workspace_id = %s RETURNING id",
        (key_id, workspace_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="API key not found")
