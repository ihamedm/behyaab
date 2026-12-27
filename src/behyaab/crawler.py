"""SSRF-safe website crawler with sitemap discovery and scheduled re-sync."""

from __future__ import annotations

import ipaddress
import logging
import socket
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from html.parser import HTMLParser
from urllib.error import HTTPError, URLError
from urllib.parse import urldefrag, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import UUID
from xml.etree import ElementTree

import psycopg
from psycopg.types.json import Jsonb

from behyaab.config import settings
from behyaab.i18n import tr
from behyaab.jobs import enqueue_item_job

logger = logging.getLogger("behyaab.crawler")

MAX_URL_LENGTH = 2048
MAX_REDIRECTS = 5
MAX_SITEMAPS = 10
CRAWLER_FIELDS = (
    ("url", "code", True, False, True, False),
    ("title", "text", True, False, True, False),
    ("content", "text", True, False, True, False),
)
_SKIP_TAGS = frozenset({"script", "style", "noscript", "template", "svg", "title"})
_BLOCK_TAGS = frozenset(
    {
        "p",
        "div",
        "br",
        "li",
        "ul",
        "ol",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "section",
        "article",
        "header",
        "footer",
        "tr",
        "td",
        "th",
        "a",
        "span",
        "strong",
        "em",
        "b",
        "i",
        "code",
        "label",
        "button",
    }
)
_CGNAT = ipaddress.ip_network("100.64.0.0/10")
_BLOCKED_HOSTS = ("localhost", "localhost.localdomain")


class CrawlError(Exception):
    """A crawl or fetch failed; the message is safe to show to the operator."""


@dataclass(frozen=True)
class FetchedPage:
    url: str
    content_type: str
    body: bytes
    encoding: str = "utf-8"


@dataclass(frozen=True)
class CrawlResult:
    pages: int
    inserted: int
    updated: int
    unchanged: int


@dataclass(frozen=True)
class CrawlSource:
    id: UUID
    collection_id: UUID
    collection_name: str
    start_url: str
    schedule_minutes: int
    enabled: bool
    next_run_at: datetime
    last_run_at: datetime | None
    last_status: str | None
    last_error: str | None
    last_pages: int | None
    created_at: datetime


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


Fetcher = Callable[[str], FetchedPage]


def validate_public_url(url: str) -> str:
    """Reject URLs that could reach local or internal network resources."""
    cleaned = url.strip()
    if not cleaned or len(cleaned) > MAX_URL_LENGTH:
        raise CrawlError("URL is empty or too long")
    parts = urlsplit(cleaned)
    if parts.scheme.lower() not in {"http", "https"}:
        raise CrawlError("only http and https URLs are allowed")
    if parts.username is not None or parts.password is not None:
        raise CrawlError("URL credentials are not allowed")
    host = parts.hostname
    if not host:
        raise CrawlError("URL host is missing")
    host = host.rstrip(".").lower()
    if host in _BLOCKED_HOSTS or host.endswith((".localhost", ".local", ".internal")):
        raise CrawlError("local hostnames are not allowed")
    try:
        port = parts.port or (443 if parts.scheme.lower() == "https" else 80)
    except ValueError as exc:
        raise CrawlError("URL port is invalid") from exc
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise CrawlError("could not resolve host") from exc
    if not infos:
        raise CrawlError("could not resolve host")
    for info in infos:
        address = str(info[4][0]).split("%", 1)[0]
        ip = ipaddress.ip_address(address)
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        if (
            not ip.is_global
            or ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
            or (isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT)
        ):
            raise CrawlError("private or non-public addresses are not allowed")
    return cleaned


def fetch_public_url(
    url: str,
    *,
    timeout: float | None = None,
    max_bytes: int | None = None,
) -> FetchedPage:
    """Fetch a public URL with manual, re-validated redirects and size limits."""
    timeout = settings.crawl_timeout_seconds if timeout is None else timeout
    max_bytes = settings.crawl_max_bytes if max_bytes is None else max_bytes
    current = validate_public_url(url)
    opener = build_opener(_NoRedirect())
    # shortcut: DNS is re-resolved between validation and connect; pin the
    # validated IP if the deployment faces untrusted DNS rebinding attackers.
    for _ in range(MAX_REDIRECTS + 1):
        request = Request(
            current,
            headers={
                "User-Agent": "BehyaabCrawler/0.1",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            },
        )
        try:
            with opener.open(request, timeout=timeout) as response:
                final_url = validate_public_url(response.geturl())
                body = response.read(max_bytes + 1)
                if len(body) > max_bytes:
                    raise CrawlError("response exceeds the maximum size")
                return FetchedPage(
                    url=final_url,
                    content_type=response.headers.get_content_type(),
                    body=body,
                    encoding=response.headers.get_content_charset() or "utf-8",
                )
        except HTTPError as exc:
            if exc.code in {301, 302, 303, 307, 308}:
                location = exc.headers.get("Location")
                if not location:
                    raise CrawlError("redirect without Location header") from exc
                current = validate_public_url(urljoin(current, location))
                continue
            raise CrawlError(f"HTTP {exc.code}") from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise CrawlError(f"fetch failed: {exc}") from exc
    raise CrawlError("too many redirects")


class _PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []
        self.links: list[str] = []
        self.skip_depth = 0
        self.in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in _SKIP_TAGS:
            self.skip_depth += 1
            if tag == "title" and self.skip_depth == 1:
                self.in_title = True
            return
        if self.skip_depth:
            return
        if tag == "a":
            for name, value in attrs:
                if name.lower() == "href" and value:
                    self.links.append(value.strip())
                    break
        if tag in _BLOCK_TAGS:
            self.text_parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in _SKIP_TAGS:
            if tag == "title" and self.in_title:
                self.in_title = False
            if self.skip_depth:
                self.skip_depth -= 1
            return
        if not self.skip_depth and tag in _BLOCK_TAGS:
            self.text_parts.append(" ")

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title_parts.append(data)
        elif not self.skip_depth:
            self.text_parts.append(data)


def parse_html_page(
    body: bytes, base_url: str, *, encoding: str = "utf-8"
) -> tuple[str, str, list[str]]:
    """Return (title, normalized visible text, absolute links) for an HTML page."""
    decoder = _PageParser()
    decoder.feed(body.decode(encoding, errors="replace"))
    decoder.close()
    title = " ".join("".join(decoder.title_parts).split())
    text = " ".join("".join(decoder.text_parts).split())
    links: list[str] = []
    for href in decoder.links:
        absolute, _ = urldefrag(urljoin(base_url, href))
        if urlsplit(absolute).scheme.lower() in {"http", "https"}:
            links.append(absolute)
    return title, text, links


def parse_sitemap(body: bytes, *, encoding: str = "utf-8") -> tuple[bool, list[str]]:
    """Parse a sitemap or sitemap index and return (is_index, locations)."""
    raw = body.decode(encoding, errors="replace")
    if "<!DOCTYPE" in raw.upper() or "<!ENTITY" in raw.upper():
        raise CrawlError("sitemap DOCTYPE/ENTITY is not allowed")
    try:
        root = ElementTree.fromstring(raw.strip())
    except ElementTree.ParseError as exc:
        raise CrawlError("invalid sitemap XML") from exc
    root_name = root.tag.rsplit("}", 1)[-1].lower()
    if root_name not in {"urlset", "sitemapindex"}:
        raise CrawlError("not a sitemap")
    locations: list[str] = []
    for element in root.iter():
        if element.tag.rsplit("}", 1)[-1].lower() == "loc" and element.text:
            loc = element.text.strip()
            if loc:
                locations.append(loc)
    return root_name == "sitemapindex", locations


def _url_shape_ok(url: str) -> bool:
    if not url or len(url) > MAX_URL_LENGTH:
        return False
    try:
        parts = urlsplit(url)
        _ = parts.port
    except ValueError:
        return False
    return (
        parts.scheme.lower() in {"http", "https"}
        and bool(parts.hostname)
        and parts.username is None
        and parts.password is None
    )


def _host(url: str) -> str | None:
    host = urlsplit(url).hostname
    return host.rstrip(".").lower() if host else None


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme.lower()}://{parts.netloc}/"


def _discover_sitemaps(
    start_url: str,
    fetcher: Fetcher,
    *,
    max_urls: int,
) -> list[str]:
    start_host = _host(start_url)
    origin = _origin(start_url)
    pages: list[str] = []
    sitemaps_seen: set[str] = set()
    queue: deque[str] = deque()

    try:
        robots = fetcher(urljoin(origin, "robots.txt"))
        robots_text = robots.body.decode(robots.encoding, errors="replace")
        # shortcut: robots.txt only contributes Sitemap entries; Disallow rules
        # are not enforced yet.
        for line in robots_text.splitlines():
            key, _, value = line.partition(":")
            if key.strip().lower() == "sitemap" and value.strip():
                candidate, _ = urldefrag(urljoin(robots.url, value.strip()))
                if _url_shape_ok(candidate) and _host(candidate) == start_host:
                    queue.append(candidate)
    except CrawlError:
        pass

    default_sitemap = urljoin(origin, "sitemap.xml")
    if not queue:
        queue.append(default_sitemap)
    while queue and len(sitemaps_seen) < MAX_SITEMAPS and len(pages) < max_urls:
        sitemap_url = queue.popleft()
        if sitemap_url in sitemaps_seen:
            continue
        sitemaps_seen.add(sitemap_url)
        try:
            fetched = fetcher(sitemap_url)
            is_index, locations = parse_sitemap(fetched.body, encoding=fetched.encoding)
        except CrawlError:
            continue
        for location in locations:
            if len(pages) >= max_urls and not is_index:
                break
            candidate, _ = urldefrag(urljoin(fetched.url, location))
            if not _url_shape_ok(candidate) or _host(candidate) != start_host:
                continue
            if is_index:
                if (
                    candidate not in sitemaps_seen
                    and len(sitemaps_seen) + len(queue) < MAX_SITEMAPS
                ):
                    queue.append(candidate)
            elif candidate not in pages:
                pages.append(candidate)
    return pages


def ensure_crawler_fields(conn: psycopg.Connection, collection_id: UUID) -> None:
    exists = conn.execute(
        "SELECT 1 FROM collections WHERE id = %s", (collection_id,)
    ).fetchone()
    if exists is None:
        raise LookupError(f"collection not found: {collection_id}")
    row = conn.execute(
        "SELECT COALESCE(MAX(ordinal), -1) + 1 FROM collection_fields"
        " WHERE collection_id = %s",
        (collection_id,),
    ).fetchone()
    ordinal = int(row[0]) if row else 0
    for (
        name,
        field_type,
        searchable,
        filterable,
        returned,
        restricted,
    ) in CRAWLER_FIELDS:
        result = conn.execute(
            "INSERT INTO collection_fields"
            " (collection_id, name, field_type, searchable, filterable, returned,"
            "  restricted, ordinal)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (collection_id, name) DO NOTHING RETURNING ordinal",
            (
                collection_id,
                name,
                field_type,
                searchable,
                filterable,
                returned,
                restricted,
                ordinal,
            ),
        ).fetchone()
        if result is not None:
            ordinal += 1


def _upsert_crawled_item(
    conn: psycopg.Connection,
    collection_id: UUID,
    url: str,
    title: str,
    content: str,
) -> str:
    fields = {"url": url, "title": title, "content": content}
    existing = conn.execute(
        "SELECT id, fields FROM items WHERE collection_id = %s AND external_id = %s",
        (collection_id, url),
    ).fetchone()
    if existing is None:
        row = conn.execute(
            "INSERT INTO items (collection_id, external_id, fields)"
            " VALUES (%s, %s, %s) RETURNING id",
            (collection_id, url, Jsonb(fields)),
        ).fetchone()
        assert row is not None
        enqueue_item_job(conn, collection_id, row[0])
        return "inserted"
    if existing[1] == fields:
        return "unchanged"
    conn.execute(
        "UPDATE items SET fields = %s, updated_at = now() WHERE id = %s",
        (Jsonb(fields), existing[0]),
    )
    enqueue_item_job(conn, collection_id, existing[0])
    return "updated"


def crawl_source(
    conn: psycopg.Connection,
    source_id: UUID,
    *,
    fetcher: Fetcher | None = None,
) -> CrawlResult:
    """Crawl one source: sitemap first, internal-link fallback, change-only upsert."""
    row = conn.execute(
        "SELECT s.collection_id, s.config->>'start_url', c.workspace_id"
        " FROM sources s JOIN collections c ON c.id = s.collection_id"
        " WHERE s.id = %s AND s.kind = 'crawler'",
        (source_id,),
    ).fetchone()
    if row is None:
        return CrawlResult(0, 0, 0, 0)
    collection_id, start_url, _ = row
    if not isinstance(start_url, str) or not _url_shape_ok(start_url):
        raise CrawlError("source start_url is invalid")
    fetch = fetcher or fetch_public_url
    start_host = _host(start_url)
    max_pages = max(1, settings.crawl_max_pages)
    ensure_crawler_fields(conn, collection_id)

    queued: deque[str] = deque()
    seen: set[str] = set()
    for url in [start_url, *_discover_sitemaps(start_url, fetch, max_urls=max_pages)]:
        url, _ = urldefrag(url)
        if _url_shape_ok(url) and _host(url) == start_host and url not in queued:
            queued.append(url)

    pages = inserted = updated = unchanged = 0
    last_error: str | None = None
    while queued and pages < max_pages:
        url = queued.popleft()
        if url in seen:
            continue
        seen.add(url)
        try:
            fetched = fetch(url)
        except CrawlError as exc:
            last_error = str(exc)
            continue
        if fetched.content_type and fetched.content_type not in {
            "text/html",
            "application/xhtml+xml",
        }:
            continue
        final_url = fetched.url
        if not _url_shape_ok(final_url) or _host(final_url) != start_host:
            continue
        title, text, links = parse_html_page(
            fetched.body, final_url, encoding=fetched.encoding
        )
        if not title and not text:
            continue
        if len(text) > 20000:
            text = text[:20000]
        if len(title) > 300:
            title = title[:300]
        result = _upsert_crawled_item(
            conn,
            collection_id,
            final_url,
            title or final_url,
            text,
        )
        pages += 1
        if result == "inserted":
            inserted += 1
        elif result == "updated":
            updated += 1
        else:
            unchanged += 1
        for link in links:
            link, _ = urldefrag(link)
            if (
                _url_shape_ok(link)
                and _host(link) == start_host
                and link not in seen
                and link not in queued
                and len(seen) + len(queued) < max_pages
            ):
                queued.append(link)
    if pages == 0:
        raise CrawlError(last_error or "no pages could be crawled")
    conn.execute(
        "UPDATE sources SET last_run_at = now(), last_status = 'ok',"
        " last_error = NULL, last_pages = %s, updated_at = now()"
        " WHERE id = %s",
        (pages, source_id),
    )
    return CrawlResult(pages, inserted, updated, unchanged)


def _parse_start_url(start_url: str, lang: str = "fa") -> str:
    url, _ = urldefrag(start_url.strip())
    if not _url_shape_ok(url):
        raise ValueError(
            tr(
                lang,
                "نشانی سایت باید یک URL معتبر http یا https بدون نام کاربری باشد.",
                "The site URL must be a valid http or https URL without a username.",
            )
        )
    return url


def create_crawl_source(
    conn: psycopg.Connection,
    workspace_id: UUID,
    collection_id: UUID,
    start_url: str,
    schedule_minutes: int,
    lang: str = "fa",
) -> UUID:
    if not 1 <= schedule_minutes <= 10080:
        raise ValueError(
            tr(
                lang,
                "بازهٔ همگام‌سازی باید بین ۱ تا ۱۰۰۸۰ دقیقه باشد.",
                "Sync interval must be between 1 and 10080 minutes.",
            )
        )
    url = _parse_start_url(start_url, lang)
    validate_public_url(url)
    collection = conn.execute(
        "SELECT 1 FROM collections WHERE id = %s AND workspace_id = %s",
        (collection_id, workspace_id),
    ).fetchone()
    if collection is None:
        raise LookupError("collection not found")
    with conn.transaction():
        ensure_crawler_fields(conn, collection_id)
        row = conn.execute(
            "INSERT INTO sources"
            " (collection_id, kind, name, config, schedule_minutes, enabled,"
            "  next_run_at)"
            " VALUES (%s, 'crawler', %s, %s, %s, true, now()) RETURNING id",
            (collection_id, url, Jsonb({"start_url": url}), schedule_minutes),
        ).fetchone()
    assert row is not None
    return row[0]


def list_crawl_sources(
    conn: psycopg.Connection, workspace_id: UUID
) -> list[CrawlSource]:
    rows = conn.execute(
        "SELECT s.id, s.collection_id, c.name, s.config->>'start_url',"
        " s.schedule_minutes, s.enabled, s.next_run_at, s.last_run_at,"
        " s.last_status, s.last_error, s.last_pages, s.created_at"
        " FROM sources s JOIN collections c ON c.id = s.collection_id"
        " WHERE s.kind = 'crawler' AND c.workspace_id = %s"
        " ORDER BY s.created_at DESC, s.id",
        (workspace_id,),
    ).fetchall()
    return [
        CrawlSource(
            id=row[0],
            collection_id=row[1],
            collection_name=row[2],
            start_url=row[3] or "",
            schedule_minutes=row[4],
            enabled=row[5],
            next_run_at=row[6],
            last_run_at=row[7],
            last_status=row[8],
            last_error=row[9],
            last_pages=row[10],
            created_at=row[11],
        )
        for row in rows
    ]


def get_crawl_source(
    conn: psycopg.Connection, workspace_id: UUID, source_id: UUID
) -> CrawlSource | None:
    return next(
        (
            source
            for source in list_crawl_sources(conn, workspace_id)
            if source.id == source_id
        ),
        None,
    )


def enqueue_due_crawl_jobs(conn: psycopg.Connection, *, limit: int = 20) -> int:
    """Schedule due enabled crawler sources and enqueue one job for each."""
    with conn.transaction():
        rows = conn.execute(
            "SELECT s.id, c.workspace_id, s.collection_id, s.schedule_minutes"
            " FROM sources s JOIN collections c ON c.id = s.collection_id"
            " WHERE s.kind = 'crawler' AND s.enabled AND s.next_run_at <= now()"
            " AND NOT EXISTS ("
            "   SELECT 1 FROM jobs j WHERE j.kind = 'crawl_source'"
            "   AND j.status IN ('queued', 'running')"
            "   AND j.payload->>'source_id' = s.id::text"
            " )"
            " ORDER BY s.next_run_at, s.id LIMIT %s"
            " FOR UPDATE OF s SKIP LOCKED",
            (limit,),
        ).fetchall()
        for source_id, workspace_id, collection_id, schedule_minutes in rows:
            conn.execute(
                "UPDATE sources SET next_run_at ="
                " now() + (%s * interval '1 minute'), updated_at = now()"
                " WHERE id = %s",
                (schedule_minutes, source_id),
            )
            conn.execute(
                "INSERT INTO jobs (workspace_id, collection_id, kind, payload)"
                " VALUES (%s, %s, 'crawl_source', %s)",
                (
                    workspace_id,
                    collection_id,
                    Jsonb({"source_id": str(source_id)}),
                ),
            )
    return len(rows)


def enqueue_crawl_source_now(
    conn: psycopg.Connection, workspace_id: UUID, source_id: UUID
) -> bool:
    """Enqueue an immediate crawl for a workspace source; False if one is active."""
    row = conn.execute(
        "SELECT s.collection_id, c.workspace_id, s.schedule_minutes"
        " FROM sources s JOIN collections c ON c.id = s.collection_id"
        " WHERE s.id = %s AND s.kind = 'crawler' AND c.workspace_id = %s",
        (source_id, workspace_id),
    ).fetchone()
    if row is None:
        raise LookupError("source not found")
    collection_id, owner_workspace, schedule_minutes = row
    active = conn.execute(
        "SELECT 1 FROM jobs WHERE kind = 'crawl_source'"
        " AND status IN ('queued', 'running')"
        " AND payload->>'source_id' = %s",
        (str(source_id),),
    ).fetchone()
    if active is not None:
        return False
    with conn.transaction():
        conn.execute(
            "INSERT INTO jobs (workspace_id, collection_id, kind, payload)"
            " VALUES (%s, %s, 'crawl_source', %s)",
            (
                owner_workspace,
                collection_id,
                Jsonb({"source_id": str(source_id)}),
            ),
        )
        conn.execute(
            "UPDATE sources SET next_run_at ="
            " now() + (%s * interval '1 minute'), updated_at = now()"
            " WHERE id = %s",
            (schedule_minutes, source_id),
        )
    return True


def toggle_crawl_source(
    conn: psycopg.Connection, workspace_id: UUID, source_id: UUID
) -> bool | None:
    row = conn.execute(
        "UPDATE sources s SET enabled = NOT s.enabled, updated_at = now()"
        " FROM collections c"
        " WHERE s.collection_id = c.id AND s.id = %s AND s.kind = 'crawler'"
        " AND c.workspace_id = %s RETURNING s.enabled",
        (source_id, workspace_id),
    ).fetchone()
    return None if row is None else bool(row[0])


def delete_crawl_source(
    conn: psycopg.Connection, workspace_id: UUID, source_id: UUID
) -> bool:
    row = conn.execute(
        "DELETE FROM sources s USING collections c"
        " WHERE s.collection_id = c.id AND s.id = %s AND s.kind = 'crawler'"
        " AND c.workspace_id = %s RETURNING s.id",
        (source_id, workspace_id),
    ).fetchone()
    return row is not None
