"""Workspace API keys: hashed storage, scopes and X-API-Key authentication."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import secrets
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from threading import Lock
from typing import Annotated, Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, Field, field_validator

from behyaab.config import settings
from behyaab.db import get_db

SEARCH_SCOPE = "search"
RESTRICTED_SCOPE = "restricted"
WRITE_SCOPE = "write"
ADMIN_SCOPE = "admin"
VALID_SCOPES = frozenset({SEARCH_SCOPE, RESTRICTED_SCOPE, WRITE_SCOPE, ADMIN_SCOPE})

router = APIRouter(tags=["api keys"])
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)

# shortcut: per-process sliding one-minute window; resets on restart and is not
# shared across multiple API workers. Move to a shared store before scaling out.
_rate_lock = Lock()
_rate_windows: dict[UUID, deque[float]] = {}


def reset_rate_limits() -> None:
    with _rate_lock:
        _rate_windows.clear()


class ApiKeyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    scopes: list[Literal["search", "restricted", "write", "admin"]] = Field(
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
    cleaned_scopes = list(dict.fromkeys(scopes))
    if not cleaned_scopes or any(scope not in VALID_SCOPES for scope in cleaned_scopes):
        raise ValueError("unknown API key scope")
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
            cleaned_scopes,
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


def _authenticate_key(
    conn: psycopg.Connection, token: str | None, required_scope: str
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
    if required_scope not in scopes:
        raise HTTPException(
            status_code=403, detail=f"API key lacks {required_scope} scope"
        )
    limit = settings.api_rate_limit_per_minute
    if limit > 0:
        now = time.monotonic()
        cutoff = now - 60.0
        with _rate_lock:
            window = _rate_windows.setdefault(row[0], deque())
            while window and window[0] <= cutoff:
                window.popleft()
            if len(window) >= limit:
                retry_after = max(1, math.ceil(window[0] + 60.0 - now))
                raise HTTPException(
                    status_code=429,
                    detail="rate limit exceeded",
                    headers={"Retry-After": str(retry_after)},
                )
            window.append(now)
    return ApiKeyContext(key_id=row[0], workspace_id=row[1], scopes=scopes)


def require_search_key(
    conn: Annotated[psycopg.Connection, Depends(get_db)],
    token: Annotated[str | None, Depends(api_key_header)],
) -> ApiKeyContext:
    return _authenticate_key(conn, token, SEARCH_SCOPE)


def require_write_key(
    conn: Annotated[psycopg.Connection, Depends(get_db)],
    token: Annotated[str | None, Depends(api_key_header)],
) -> ApiKeyContext:
    return _authenticate_key(conn, token, WRITE_SCOPE)


def require_admin_key(
    conn: Annotated[psycopg.Connection, Depends(get_db)],
    token: Annotated[str | None, Depends(api_key_header)],
) -> ApiKeyContext:
    return _authenticate_key(conn, token, ADMIN_SCOPE)


@router.post(
    "/workspaces/{workspace_id}/api-keys",
    response_model=ApiKeyCreated,
    status_code=201,
)
def issue_api_key(
    workspace_id: UUID,
    body: ApiKeyCreate,
    key: Annotated[ApiKeyContext, Depends(require_admin_key)],
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> ApiKeyCreated:
    if key.workspace_id != workspace_id:
        raise HTTPException(status_code=404, detail="workspace not found")
    try:
        created, token = create_api_key(conn, workspace_id, body.name, body.scopes)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="workspace not found") from exc
    return ApiKeyCreated(**created.model_dump(), token=token)


@router.delete("/workspaces/{workspace_id}/api-keys/{key_id}", status_code=204)
def revoke_api_key(
    workspace_id: UUID,
    key_id: UUID,
    key: Annotated[ApiKeyContext, Depends(require_admin_key)],
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> None:
    if key.workspace_id != workspace_id:
        raise HTTPException(status_code=404, detail="workspace not found")
    row = conn.execute(
        "UPDATE api_keys SET revoked_at = COALESCE(revoked_at, now())"
        " WHERE id = %s AND workspace_id = %s RETURNING id",
        (key_id, workspace_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="API key not found")


def _parse_scopes(raw: str) -> list[str]:
    scopes = list(
        dict.fromkeys(item.strip() for item in raw.split(",") if item.strip())
    )
    if not scopes or any(scope not in VALID_SCOPES for scope in scopes):
        valid = ", ".join(sorted(VALID_SCOPES))
        raise ValueError(f"scopes must be a comma-separated subset of: {valid}")
    return scopes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m behyaab.api_keys",
        description="Manage workspace API keys (bootstrap and rotation).",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    create = subparsers.add_parser(
        "create-key", help="create a key and print its token once"
    )
    create.add_argument("--workspace-id", required=True, type=UUID)
    create.add_argument("--name", required=True)
    create.add_argument(
        "--scopes",
        default=SEARCH_SCOPE,
        help="comma-separated: search, restricted, write, admin",
    )
    args = parser.parse_args(argv)
    if args.command == "create-key":
        try:
            scopes = _parse_scopes(args.scopes)
            name = args.name.strip()
            if not name or len(name) > 200:
                raise ValueError("name must be between 1 and 200 characters")
        except ValueError as exc:
            parser.error(str(exc))
        if not settings.database_url:
            parser.error("BEHYAAB_DATABASE_URL is not set")
        with psycopg.connect(settings.database_url, autocommit=True) as conn:
            try:
                key, token = create_api_key(conn, args.workspace_id, name, scopes)
            except (LookupError, ValueError) as exc:
                parser.error(str(exc))
        print(
            json.dumps(
                {
                    "id": str(key.id),
                    "workspace_id": str(key.workspace_id),
                    "name": key.name,
                    "key_prefix": key.key_prefix,
                    "scopes": key.scopes,
                    "token": token,
                },
                ensure_ascii=False,
            )
        )
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
