"""Tests for the SSRF-safe website crawler, scheduler and dashboard (P6.6)."""

from __future__ import annotations

import os
from collections.abc import Callable

import psycopg
import pytest
from fastapi.testclient import TestClient

from behyaab.auth import COOKIE_NAME, create_session, create_user
from behyaab.crawler import (
    CrawlError,
    CrawlResult,
    FetchedPage,
    crawl_source,
    create_crawl_source,
    enqueue_crawl_source_now,
    enqueue_due_crawl_jobs,
    fetch_public_url,
    list_crawl_sources,
    parse_html_page,
    parse_sitemap,
    validate_public_url,
)
from behyaab.db import apply_migrations, get_db
from behyaab.main import create_app
from behyaab.worker import Worker

TEST_DB_URL = os.environ.get("BEHYAAB_TEST_DATABASE_URL")
requires_db = pytest.mark.skipif(
    not TEST_DB_URL, reason="BEHYAAB_TEST_DATABASE_URL is not set"
)

BASE = "https://93.184.216.34"
START = f"{BASE}/start"


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost/",
        "http://localhost.localdomain/",
        "http://app.localhost/",
        "http://intranet.local/",
        "http://service.internal/",
        "http://127.0.0.1/",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://10.0.0.8/",
        "http://172.16.4.2/",
        "http://192.168.1.20/",
        "http://169.254.169.254/latest/meta-data",
        "http://100.64.0.1/",
        "http://0.0.0.0/",
        "http://224.0.0.1/",
        "http://[fe80::1]/",
        "ftp://93.184.216.34/file",
        "https://user:pass@93.184.216.34/",
        "https://93.184.216.34/" + "a" * 2050,
        "",
    ],
)
def test_validate_public_url_blocks_internal_and_invalid_targets(url):
    with pytest.raises(CrawlError):
        validate_public_url(url)


def test_validate_public_url_accepts_public_http_and_https():
    assert validate_public_url(" https://93.184.216.34/a?b=1 ") == (
        "https://93.184.216.34/a?b=1"
    )
    assert validate_public_url("http://93.184.216.34/") == "http://93.184.216.34/"


def test_fetch_public_url_rejects_private_address_before_connecting():
    with pytest.raises(CrawlError, match="local|private"):
        fetch_public_url("http://127.0.0.1:8765/")


def test_parse_html_page_title_text_links():
    body = (
        b"<html><head><title> About &amp; Co </title>"
        b"<style>.hidden{color:red}</style><script>alert(1)</script></head>"
        b"<body><h1>Hello</h1><p>World <a href='/next#frag'>Next</a>"
        b"<a href='https://other.test/x'>x</a>"
        b"<a href='mailto:a@example.test'>mail</a></p></body></html>"
    )
    title, text, links = parse_html_page(body, f"{BASE}/dir/page")
    assert title == "About & Co"
    assert "Hello" in text and "World" in text
    assert "alert(1)" not in text and "hidden" not in text
    assert links == [f"{BASE}/next", "https://other.test/x"]


def test_parse_sitemap_urlset_index_and_unsafe_xml():
    urlset = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        b"<url><loc>https://93.184.216.34/a</loc></url>"
        b"<url><loc> https://93.184.216.34/b </loc></url></urlset>"
    )
    assert parse_sitemap(urlset) == (False, [f"{BASE}/a", f"{BASE}/b"])
    index = (
        b'<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        b"<sitemap><loc>https://93.184.216.34/sitemap-1.xml</loc></sitemap>"
        b"</sitemapindex>"
    )
    assert parse_sitemap(index) == (True, [f"{BASE}/sitemap-1.xml"])
    with pytest.raises(CrawlError):
        parse_sitemap(b"<!DOCTYPE foo><urlset/>")
    with pytest.raises(CrawlError):
        parse_sitemap(b"<html/>")
    with pytest.raises(CrawlError):
        parse_sitemap(b"<urlset><url>")


def _html(title: str, body: str, links: str = "") -> str:
    return (
        f"<html><head><title>{title}</title></head>"
        f"<body><p>{body}</p>{links}</body></html>"
    )


class FakeWeb:
    def __init__(self, pages: dict[str, tuple[str, str]]):
        self.pages = pages
        self.requests: list[str] = []

    def __call__(self, url: str) -> FetchedPage:
        self.requests.append(url)
        entry = self.pages.get(url)
        if entry is None:
            raise CrawlError("HTTP 404")
        content_type, body = entry
        return FetchedPage(
            url=url,
            content_type=content_type,
            body=body.encode("utf-8"),
            encoding="utf-8",
        )


def _site() -> FakeWeb:
    sitemap = (
        '<?xml version="1.0"?>'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"<url><loc>{BASE}/a</loc></url>"
        f"<url><loc>{BASE}/b</loc></url>"
        "<url><loc>https://other.test/outside</loc></url>"
        "</urlset>"
    )
    return FakeWeb(
        {
            f"{BASE}/robots.txt": (
                "text/plain",
                f"User-agent: *\nSitemap: {BASE}/sitemap.xml\n",
            ),
            f"{BASE}/sitemap.xml": ("application/xml", sitemap),
            START: (
                "text/html",
                _html(
                    "خانه",
                    "شروع سایت",
                    f"<a href='/c'>c</a><a href='{BASE}/a#top'>a</a>"
                    "<a href='http://127.0.0.1/secret'>secret</a>",
                ),
            ),
            f"{BASE}/a": ("text/html", _html("صفحه الف", "متن الف")),
            f"{BASE}/b": ("text/html", _html("صفحه ب", "متن ب")),
            f"{BASE}/c": ("text/html", _html("صفحه ج", "متن ج")),
        }
    )


@pytest.fixture(scope="session", autouse=True)
def migrated_db():
    if TEST_DB_URL:
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            apply_migrations(conn)


@pytest.fixture()
def conn():
    with psycopg.connect(TEST_DB_URL, autocommit=True) as connection:
        yield connection
        connection.execute("DELETE FROM workspaces WHERE name LIKE 'crawl-test-%'")


def _make_collection(conn):
    workspace_id = conn.execute(
        "INSERT INTO workspaces (name)"
        " VALUES ('crawl-test-' || gen_random_uuid()::text) RETURNING id"
    ).fetchone()[0]
    collection_id = conn.execute(
        "INSERT INTO collections (workspace_id, name) VALUES (%s, 'سایت') RETURNING id",
        (workspace_id,),
    ).fetchone()[0]
    return workspace_id, collection_id


class FakeEmbedder:
    model_id = "fake/model"
    dimensions = 3

    def embed_documents(self, texts):
        return [[float(len(text)), 1.0, 0.0] for text in texts]

    def embed_query(self, text):
        raise AssertionError("crawler must not embed query text")


@requires_db
def test_crawl_source_sitemap_links_change_only_and_ssrf_filter(conn):
    workspace_id, collection_id = _make_collection(conn)
    web = _site()
    source_id = create_crawl_source(conn, workspace_id, collection_id, START, 60)

    result = crawl_source(conn, source_id, fetcher=web)
    assert result == CrawlResult(pages=4, inserted=4, updated=0, unchanged=0)
    assert f"{BASE}/robots.txt" in web.requests
    assert f"{BASE}/sitemap.xml" in web.requests
    assert "https://other.test/outside" not in web.requests
    assert "http://127.0.0.1/secret" not in web.requests

    fields = conn.execute(
        "SELECT name, searchable, restricted FROM collection_fields"
        " WHERE collection_id = %s ORDER BY ordinal",
        (collection_id,),
    ).fetchall()
    assert fields == [
        ("url", True, False),
        ("title", True, False),
        ("content", True, False),
    ]
    items = conn.execute(
        "SELECT external_id, fields FROM items WHERE collection_id = %s",
        (collection_id,),
    ).fetchall()
    by_url = {row[0]: row[1] for row in items}
    assert set(by_url) == {START, f"{BASE}/a", f"{BASE}/b", f"{BASE}/c"}
    assert by_url[START] == {
        "url": START,
        "title": "خانه",
        "content": "شروع سایت c a secret",
    }
    item_ids = [
        str(row[0])
        for row in conn.execute(
            "SELECT id FROM items WHERE collection_id = %s", (collection_id,)
        ).fetchall()
    ]
    queued = conn.execute(
        "SELECT count(*) FROM jobs WHERE kind = 'index_item'"
        " AND payload->>'item_id' = ANY(%s)",
        (item_ids,),
    ).fetchone()[0]
    assert queued == 4
    source = list_crawl_sources(conn, workspace_id)[0]
    assert (source.last_status, source.last_pages, source.last_error) == ("ok", 4, None)

    again = crawl_source(conn, source_id, fetcher=web)
    assert again == CrawlResult(pages=4, inserted=0, updated=0, unchanged=4)
    jobs_after = conn.execute(
        "SELECT count(*) FROM jobs WHERE kind = 'index_item'"
        " AND payload->>'item_id' = ANY(%s)",
        (item_ids,),
    ).fetchone()[0]
    assert jobs_after == 4
    item_count = conn.execute(
        "SELECT count(*) FROM items WHERE collection_id = %s", (collection_id,)
    ).fetchone()[0]
    assert item_count == 4

    web.pages[f"{BASE}/b"] = ("text/html", _html("صفحه ب", "متن تازه ب"))
    changed = crawl_source(conn, source_id, fetcher=web)
    assert changed == CrawlResult(pages=4, inserted=0, updated=1, unchanged=3)
    assert (
        conn.execute(
            "SELECT count(*) FROM jobs WHERE kind = 'index_item'"
            " AND payload->>'item_id' = ANY(%s)",
            (item_ids,),
        ).fetchone()[0]
        == 5
    )
    assert (
        conn.execute(
            "SELECT fields->>'content' FROM items"
            " WHERE collection_id = %s AND external_id = %s",
            (collection_id, f"{BASE}/b"),
        ).fetchone()[0]
        == "متن تازه ب"
    )


@requires_db
def test_crawl_source_falls_back_to_internal_links_without_sitemap(conn):
    workspace_id, collection_id = _make_collection(conn)
    start = f"{BASE}/"
    web = FakeWeb(
        {
            start: ("text/html", _html("خانه", "متن", "<a href='/about'>درباره</a>")),
            f"{BASE}/about": ("text/html", _html("درباره", "متن درباره")),
        }
    )
    source_id = create_crawl_source(conn, workspace_id, collection_id, start, 60)
    result = crawl_source(conn, source_id, fetcher=web)
    assert result == CrawlResult(pages=2, inserted=2, updated=0, unchanged=0)
    assert web.requests[:2] == [f"{BASE}/robots.txt", f"{BASE}/sitemap.xml"]


@requires_db
def test_scheduler_dedupes_and_worker_runs_crawl(conn):
    workspace_id, collection_id = _make_collection(conn)
    web = _site()
    source_id = create_crawl_source(conn, workspace_id, collection_id, START, 30)
    source = list_crawl_sources(conn, workspace_id)[0]
    assert source.enabled is True
    assert source.schedule_minutes == 30
    assert source.last_status is None

    assert enqueue_due_crawl_jobs(conn) == 1
    row = conn.execute(
        "SELECT status, kind, payload->>'source_id' FROM jobs"
        " WHERE kind = 'crawl_source' AND collection_id = %s",
        (collection_id,),
    ).fetchone()
    assert row == ("queued", "crawl_source", str(source_id))
    assert enqueue_due_crawl_jobs(conn) == 0
    conn.execute(
        "UPDATE sources SET next_run_at = now() - interval '1 minute' WHERE id = %s",
        (source_id,),
    )
    assert enqueue_due_crawl_jobs(conn) == 0
    assert enqueue_crawl_source_now(conn, workspace_id, source_id) is False

    worker = Worker(embedder=FakeEmbedder(), crawl_fetcher=web)
    assert worker.process_next(conn) is True
    job_row = conn.execute(
        "SELECT id, status FROM jobs WHERE kind = 'crawl_source'"
        " AND collection_id = %s",
        (collection_id,),
    ).fetchone()
    assert job_row[1] == "done"
    source = list_crawl_sources(conn, workspace_id)[0]
    assert (source.last_status, source.last_pages, source.last_error) == ("ok", 4, None)
    assert source.last_run_at is not None
    assert (
        conn.execute(
            "SELECT count(*) FROM jobs WHERE kind = 'index_item'"
            " AND collection_id = %s",
            (collection_id,),
        ).fetchone()[0]
        == 4
    )

    conn.execute(
        "UPDATE sources SET next_run_at = now() - interval '1 minute' WHERE id = %s",
        (source_id,),
    )
    assert enqueue_due_crawl_jobs(conn) == 1
    assert enqueue_crawl_source_now(conn, workspace_id, source_id) is False


@requires_db
def test_worker_marks_crawl_source_failed_and_retries(conn):
    workspace_id, collection_id = _make_collection(conn)
    create_crawl_source(conn, workspace_id, collection_id, START, 60)
    assert enqueue_due_crawl_jobs(conn) == 1
    failing_web: Callable[[str], FetchedPage] = lambda url: (_ for _ in ()).throw(
        CrawlError("offline")
    )
    worker = Worker(embedder=FakeEmbedder(), crawl_fetcher=failing_web)
    assert worker.process_next(conn) is True

    job = conn.execute(
        "SELECT id, status, attempts, error FROM jobs WHERE kind = 'crawl_source'"
        " AND collection_id = %s",
        (collection_id,),
    ).fetchone()
    assert (job[1], job[2]) == ("queued", 1)
    assert "CrawlError: offline" in job[3]
    source = list_crawl_sources(conn, workspace_id)[0]
    assert source.last_status == "failed"
    assert "CrawlError" in (source.last_error or "")
    assert source.last_run_at is not None

    conn.execute(
        "UPDATE jobs SET max_attempts = 1, run_after = now() WHERE id = %s",
        (job[0],),
    )
    assert worker.process_next(conn) is True
    job = conn.execute(
        "SELECT status, attempts FROM jobs WHERE id = %s", (job[0],)
    ).fetchone()
    assert job == ("failed", 2)


@requires_db
class TestCrawlerDashboard:
    @pytest.fixture(autouse=True)
    def cleanup(self):
        yield
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            conn.execute("DELETE FROM workspaces WHERE name LIKE 'crawl-test-%'")

    @pytest.fixture()
    def conn(self):
        with psycopg.connect(TEST_DB_URL, autocommit=True) as connection:
            yield connection

    @pytest.fixture()
    def workspace(self, conn):
        workspace_id, collection_id = _make_collection(conn)
        return workspace_id, collection_id

    @pytest.fixture()
    def client(self):
        app = create_app()

        def override_get_db():
            with psycopg.connect(TEST_DB_URL, autocommit=True) as connection:
                yield connection

        app.dependency_overrides[get_db] = override_get_db
        with TestClient(app) as test_client:
            yield test_client

    def _login(self, conn, workspace_id, role):
        user = create_user(
            conn,
            workspace_id,
            f"{role}-{workspace_id}@crawl-test.example",
            "secret-pass-123",
            role=role,
            name=f"کاربر {role}",
        )
        token = create_session(conn, user.id)
        return {COOKIE_NAME: token}

    def _use(self, client, cookies):
        client.cookies.clear()
        for name, value in cookies.items():
            client.cookies.set(name, value)

    def test_crawler_page_create_isolation_permissions_and_actions(
        self, client, conn, workspace
    ):
        workspace_id, collection_id = workspace
        admin = self._login(conn, workspace_id, "admin")
        viewer = self._login(conn, workspace_id, "viewer")
        other_ws = conn.execute(
            "INSERT INTO workspaces (name)"
            " VALUES ('crawl-test-other-' || gen_random_uuid()::text) RETURNING id"
        ).fetchone()[0]
        other_admin = self._login(conn, other_ws, "owner")

        redirect = client.get("/dashboard/crawler", follow_redirects=False)
        assert redirect.status_code == 303
        assert redirect.headers["location"] == "/login?next=/dashboard/crawler"

        self._use(client, admin)
        page = client.get("/dashboard/crawler")
        assert page.status_code == 200
        assert page.headers["cache-control"] == "no-store"
        assert "/dashboard/crawler/sources" in page.text
        assert "هنوز منبع خزنده‌ای تعریف نشده است." in page.text

        bad = client.post(
            "/dashboard/crawler/sources",
            data={
                "collection_id": str(collection_id),
                "start_url": f"{BASE}/x",
                "schedule_minutes": "0",
            },
        )
        assert bad.status_code == 400
        assert "بازهٔ همگام‌سازی" in bad.text

        private = client.post(
            "/dashboard/crawler/sources",
            data={
                "collection_id": str(collection_id),
                "start_url": "http://127.0.0.1:8000/",
                "schedule_minutes": "60",
            },
        )
        assert private.status_code == 400
        assert "نشانی‌های محلی و شبکهٔ داخلی مجاز نیستند" in private.text

        created = client.post(
            "/dashboard/crawler/sources",
            data={
                "collection_id": str(collection_id),
                "start_url": START,
                "schedule_minutes": "45",
            },
            follow_redirects=False,
        )
        assert created.status_code == 303
        assert created.headers["location"] == "/dashboard/crawler?created=1"
        source = list_crawl_sources(conn, workspace_id)[0]
        assert source.start_url == START
        assert source.schedule_minutes == 45
        assert (
            conn.execute(
                "SELECT count(*) FROM collection_fields WHERE collection_id = %s",
                (collection_id,),
            ).fetchone()[0]
            == 3
        )

        listing = client.get("/dashboard/crawler?created=1")
        assert listing.status_code == 200
        assert START in listing.text
        assert "منبع خزنده ساخته شد" in listing.text
        assert f"/dashboard/crawler/{source.id}/run" in listing.text

        self._use(client, viewer)
        viewer_page = client.get("/dashboard/crawler")
        assert viewer_page.status_code == 200
        assert START in viewer_page.text
        assert f"/dashboard/crawler/{source.id}/run" not in viewer_page.text
        assert "/dashboard/crawler/sources" not in viewer_page.text
        assert (
            client.post(
                "/dashboard/crawler/sources",
                data={
                    "collection_id": str(collection_id),
                    "start_url": START,
                    "schedule_minutes": "60",
                },
            ).status_code
            == 403
        )
        assert client.post(f"/dashboard/crawler/{source.id}/run").status_code == 403

        self._use(client, admin)
        run = client.post(f"/dashboard/crawler/{source.id}/run", follow_redirects=False)
        assert run.status_code == 303
        assert run.headers["location"] == "/dashboard/crawler?ran=1"
        assert (
            conn.execute(
                "SELECT count(*) FROM jobs WHERE kind = 'crawl_source'"
                " AND collection_id = %s",
                (collection_id,),
            ).fetchone()[0]
            == 1
        )
        active = client.post(
            f"/dashboard/crawler/{source.id}/run", follow_redirects=False
        )
        assert active.headers["location"] == "/dashboard/crawler?active=1"

        toggle = client.post(
            f"/dashboard/crawler/{source.id}/toggle", follow_redirects=False
        )
        assert toggle.headers["location"] == "/dashboard/crawler?toggled=1"
        assert list_crawl_sources(conn, workspace_id)[0].enabled is False
        assert "فعال‌سازی" in client.get("/dashboard/crawler").text

        self._use(client, other_admin)
        assert client.post(f"/dashboard/crawler/{source.id}/toggle").status_code == 404
        assert client.post(f"/dashboard/crawler/{source.id}/delete").status_code == 404
        assert (
            client.post(
                "/dashboard/crawler/sources",
                data={
                    "collection_id": str(collection_id),
                    "start_url": START,
                    "schedule_minutes": "60",
                },
            ).status_code
            == 404
        )
        assert START not in client.get("/dashboard/crawler").text

        self._use(client, admin)
        deleted = client.post(
            f"/dashboard/crawler/{source.id}/delete", follow_redirects=False
        )
        assert deleted.headers["location"] == "/dashboard/crawler?deleted=1"
        assert list_crawl_sources(conn, workspace_id) == []
        assert client.post(f"/dashboard/crawler/{source.id}/run").status_code == 404
