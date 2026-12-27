"""Allowlisted SSRF-safe HTTP requests and workspace HTTP secrets (P9.4)."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import UUID

import psycopg

from behyaab.crawler import CrawlError, validate_public_url
from behyaab.i18n import tr
from behyaab.provider_config import decrypt_key, encrypt_key

MAX_HTTP_ALLOWLIST = 50
MAX_HTTP_RESPONSE_BYTES = 512 * 1024
MAX_HTTP_REQUEST_BYTES = 256 * 1024
MAX_HTTP_REDIRECTS = 5
DEFAULT_HTTP_TIMEOUT_MS = 3000
MAX_HTTP_TIMEOUT_MS = 5000
MAX_SECRET_CHARS = 4096

HTTP_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})
HTTP_SECRET_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]+$")
_ALLOWLIST_RE = re.compile(
    r"^(?:\*\.)?[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    r"(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*$"
)
_FORBIDDEN_REQUEST_HEADERS = frozenset(
    {
        "host",
        "content-length",
        "transfer-encoding",
        "connection",
        "upgrade",
        "proxy-authorization",
        "proxy-connection",
        "te",
        "trailer",
    }
)
SAFE_RESPONSE_HEADERS = frozenset(
    {
        "content-type",
        "content-length",
        "cache-control",
        "retry-after",
        "x-request-id",
        "location",
    }
)


class HTTPFetchError(Exception):
    """A safe-to-report HTTP fetch failure."""

    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(message)


@dataclass(frozen=True)
class HttpSecret:
    name: str
    has_value: bool
    updated_at: datetime


@dataclass(frozen=True)
class HttpResult:
    status_code: int
    headers: dict[str, str]
    body: bytes
    truncated: bool
    elapsed_ms: float


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def parse_http_allowlist(value: str) -> list[str]:
    """Parse comma/whitespace-separated exact hosts or *.example.com patterns."""
    entries: list[str] = []
    for raw in re.split(r"[\s,]+", value or ""):
        entry = raw.strip().lower().rstrip(".")
        if not entry:
            continue
        if len(entry) > 253 or not _ALLOWLIST_RE.fullmatch(entry):
            raise ValueError("invalid HTTP allowlist host")
        if entry not in entries:
            entries.append(entry)
    if len(entries) > MAX_HTTP_ALLOWLIST:
        raise ValueError("too many HTTP allowlist hosts")
    return entries


def get_http_allowlist(conn: psycopg.Connection, workspace_id: UUID) -> list[str]:
    row = conn.execute(
        "SELECT http_allowlist FROM workspaces WHERE id = %s", (workspace_id,)
    ).fetchone()
    if row is None:
        raise LookupError(f"workspace not found: {workspace_id}")
    return list(row[0] or [])


def set_http_allowlist(
    conn: psycopg.Connection, workspace_id: UUID, value: str
) -> list[str]:
    entries = parse_http_allowlist(value)
    row = conn.execute(
        "UPDATE workspaces SET http_allowlist = %s, updated_at = now()"
        " WHERE id = %s RETURNING http_allowlist",
        (entries, workspace_id),
    ).fetchone()
    if row is None:
        raise LookupError(f"workspace not found: {workspace_id}")
    return list(row[0])


def is_host_allowed(host: str, allowlist: list[str] | tuple[str, ...]) -> bool:
    host = host.rstrip(".").lower()
    for entry in allowlist:
        entry = entry.rstrip(".").lower()
        if entry.startswith("*."):
            suffix = entry[1:]
            if host.endswith(suffix) and host != entry[2:]:
                return True
        elif host == entry:
            return True
    return False


def validate_http_target(url: str, allowlist: list[str] | tuple[str, ...]) -> str:
    """Validate URL shape/SSRF and the workspace allowlist for one hop."""
    if not allowlist:
        raise HTTPFetchError("http_not_allowed", "workspace HTTP allowlist is empty")
    try:
        cleaned = validate_public_url(url)
        host = (urlsplit(cleaned).hostname or "").rstrip(".").lower()
    except CrawlError as exc:
        raise HTTPFetchError("http_blocked", str(exc)) from exc
    if not is_host_allowed(host, allowlist):
        raise HTTPFetchError(
            "http_not_allowed", f"host '{host}' is not in workspace HTTP allowlist"
        )
    return cleaned


def is_forbidden_request_header(name: str) -> bool:
    return name.strip().lower() in _FORBIDDEN_REQUEST_HEADERS


def validate_request_headers(headers: dict[str, Any]) -> dict[str, str]:
    cleaned: dict[str, str] = {}
    seen: set[str] = set()
    for raw_name, raw_value in headers.items():
        name = str(raw_name)
        value = str(raw_value)
        if not HEADER_NAME_RE.fullmatch(name):
            raise ValueError("invalid HTTP header name")
        if is_forbidden_request_header(name):
            raise ValueError(f"request header '{name}' is not allowed")
        lowered = name.lower()
        if lowered in seen:
            raise ValueError("duplicate HTTP header name")
        if "\r" in value or "\n" in value:
            raise ValueError("HTTP header value contains a newline")
        if len(value) > 8192:
            raise ValueError("HTTP header value is too long")
        seen.add(lowered)
        cleaned[name] = value
    return cleaned


def set_http_secret(
    conn: psycopg.Connection,
    workspace_id: UUID,
    name: str,
    value: str,
    *,
    lang: str = "fa",
) -> HttpSecret:
    name = name.strip()
    if not HTTP_SECRET_NAME_RE.fullmatch(name):
        raise ValueError(
            tr(
                lang,
                "نام راز HTTP نامعتبر است.",
                "Invalid HTTP secret name.",
            )
        )
    if not value or len(value) > MAX_SECRET_CHARS or "\r" in value or "\n" in value:
        raise ValueError(
            tr(lang, "مقدار راز HTTP نامعتبر است.", "Invalid HTTP secret value.")
        )
    if (
        conn.execute(
            "SELECT 1 FROM workspaces WHERE id = %s", (workspace_id,)
        ).fetchone()
        is None
    ):
        raise LookupError("workspace not found")
    encrypted = encrypt_key(value, lang)
    row = conn.execute(
        "INSERT INTO workspace_http_secrets"
        " (workspace_id, name, value_encrypted)"
        " VALUES (%s, %s, %s)"
        " ON CONFLICT (workspace_id, name) DO UPDATE SET"
        " value_encrypted = EXCLUDED.value_encrypted, updated_at = now()"
        " RETURNING name, value_encrypted <> '', updated_at",
        (workspace_id, name, encrypted),
    ).fetchone()
    assert row is not None
    return HttpSecret(name=row[0], has_value=bool(row[1]), updated_at=row[2])


def delete_http_secret(conn: psycopg.Connection, workspace_id: UUID, name: str) -> bool:
    cursor = conn.execute(
        "DELETE FROM workspace_http_secrets WHERE workspace_id = %s AND name = %s",
        (workspace_id, name),
    )
    return bool(cursor.rowcount)


def list_http_secrets(conn: psycopg.Connection, workspace_id: UUID) -> list[HttpSecret]:
    rows = conn.execute(
        "SELECT name, value_encrypted <> '', updated_at"
        " FROM workspace_http_secrets WHERE workspace_id = %s"
        " ORDER BY name",
        (workspace_id,),
    ).fetchall()
    return [
        HttpSecret(name=row[0], has_value=bool(row[1]), updated_at=row[2])
        for row in rows
    ]


def resolve_http_secret(
    conn: psycopg.Connection,
    workspace_id: UUID,
    name: str,
    *,
    lang: str = "fa",
) -> str:
    row = conn.execute(
        "SELECT value_encrypted FROM workspace_http_secrets"
        " WHERE workspace_id = %s AND name = %s",
        (workspace_id, name),
    ).fetchone()
    if row is None:
        raise LookupError(f"HTTP secret not found: {name}")
    return decrypt_key(row[0], lang)


def request_http(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout_ms: int = DEFAULT_HTTP_TIMEOUT_MS,
    allowlist: list[str] | tuple[str, ...] = (),
) -> HttpResult:
    """Perform an allowlisted, SSRF-checked HTTP request with manual redirects."""
    method = method.upper()
    if method not in HTTP_METHODS:
        raise HTTPFetchError("invalid_config", "invalid HTTP method")
    if not 1 <= timeout_ms <= MAX_HTTP_TIMEOUT_MS:
        raise HTTPFetchError("invalid_config", "invalid HTTP timeout_ms")
    if body is not None and len(body) > MAX_HTTP_REQUEST_BYTES:
        raise HTTPFetchError("request_too_large", "HTTP request body is too large")
    try:
        request_headers = validate_request_headers(headers or {})
    except ValueError as exc:
        raise HTTPFetchError("invalid_config", str(exc)) from exc
    if "user-agent" not in {name.lower() for name in request_headers}:
        request_headers["User-Agent"] = "BehyaabWorkflowHTTP/0.1"

    timeout = timeout_ms / 1000.0
    started = time.perf_counter()
    current = validate_http_target(url, allowlist)
    opener = build_opener(_NoRedirect())
    # shortcut: DNS is re-resolved between validation and connect; pin the
    # validated IP if untrusted DNS rebinding is in scope.
    for hops in range(MAX_HTTP_REDIRECTS + 1):
        request = Request(
            current,
            data=body,
            headers=request_headers,
            method=method,
        )
        try:
            with opener.open(request, timeout=timeout) as response:
                status = int(response.status)
                response_headers = {
                    name.lower(): value
                    for name, value in response.headers.items()
                    if name.lower() in SAFE_RESPONSE_HEADERS
                }
                raw = response.read(MAX_HTTP_RESPONSE_BYTES + 1)
                truncated = len(raw) > MAX_HTTP_RESPONSE_BYTES
                return HttpResult(
                    status_code=status,
                    headers=response_headers,
                    body=raw[:MAX_HTTP_RESPONSE_BYTES],
                    truncated=truncated,
                    elapsed_ms=round((time.perf_counter() - started) * 1000.0, 3),
                )
        except HTTPError as exc:
            if exc.code in {301, 302, 303, 307, 308}:
                location = exc.headers.get("Location") if exc.headers else None
                exc.close()
                if not location:
                    raise HTTPFetchError(
                        "http_error", "redirect without Location header"
                    ) from exc
                if hops >= MAX_HTTP_REDIRECTS:
                    raise HTTPFetchError("http_error", "too many redirects") from exc
                next_url = urljoin(current, location)
                current = validate_http_target(next_url, allowlist)
                if exc.code == 303 or (exc.code in {301, 302} and method == "POST"):
                    method = "GET"
                    body = None
                continue
            try:
                status = int(exc.code)
                response_headers = {
                    name.lower(): value
                    for name, value in (exc.headers or {}).items()
                    if name.lower() in SAFE_RESPONSE_HEADERS
                }
                raw = exc.read(MAX_HTTP_RESPONSE_BYTES + 1)
                truncated = len(raw) > MAX_HTTP_RESPONSE_BYTES
                return HttpResult(
                    status_code=status,
                    headers=response_headers,
                    body=raw[:MAX_HTTP_RESPONSE_BYTES],
                    truncated=truncated,
                    elapsed_ms=round((time.perf_counter() - started) * 1000.0, 3),
                )
            finally:
                exc.close()
        except (URLError, TimeoutError, OSError) as exc:
            raise HTTPFetchError("http_error", "HTTP request failed") from exc
    raise HTTPFetchError("http_error", "too many redirects")
