"""Tests for the Persian roadmap page."""

from fastapi.testclient import TestClient

from behyaab.main import create_app
from behyaab.roadmap import render_page

SAMPLE_BOARD = """# Behyaab · Board

## Doing (max 1)
<!-- comment line -->
- [P9.9] Doing thing · AgentX · 2026-01-02 · main · Next step: continue

## Ready
- P1.1 Persian normalizer

## Review (waiting for owner)
- [P0.1] Repository files · QwenWork · 2026-12-24 · main · pushed

## Blocked
- Owner: sample <script>alert(1)</script>

## Done
- [P0.2] Backend skeleton · QwenWork · 2026-12-24 · main · tests pass
"""

SAMPLE_ROADMAP = """# Roadmap

## Phase 0 · Foundation (~10 h)
- [x] P0.2 FastAPI skeleton. Done when: test passes. (pytest: 3 passed)
- [ ] P0.6 Persian roadmap page.

## Phase 1 · Persian retrieval quality
- [ ] P1.1 Persian normalizer. Done when: tests pass.
- [ ] P9.8 Unknown task title.
"""

SAMPLE_BACKLOG = """# Backlog

## Connectors
- [ ] MCP server
- [ ] Custom <b>thing</b>

## Product
- [ ] Voice search
"""


def test_roadmap_endpoint():
    client = TestClient(create_app())
    response = client.get("/roadmap")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    body = response.text
    for label in [
        "رودمپ بهیاب",
        "در حال انجام",
        "آماده",
        "در انتظار بررسی مالک",
        "مسدود",
        "انجام‌شده",
        "بک‌لاگ",
        "فاز ۰ · پایه‌گذاری",
        "نرمال‌ساز فارسی",
        "سرور MCP",
    ]:
        assert label in body
    assert "None" not in body


def test_render_page_does_not_expose_comments_and_escapes_html():
    page = render_page(SAMPLE_BOARD, SAMPLE_ROADMAP, SAMPLE_BACKLOG)
    assert "comment line" not in page
    assert "<script>alert(1)</script>" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "&lt;b&gt;thing&lt;/b&gt;" in page
    assert "Custom &lt;b&gt;thing&lt;/b&gt;" in page


def test_render_page_counts_and_phase_titles():
    page = render_page(SAMPLE_BOARD, SAMPLE_ROADMAP, SAMPLE_BACKLOG)
    assert "فاز ۰ · پایه‌گذاری (~۱۰ ساعت)" in page
    assert "فاز ۱ · کیفیت بازیابی فارسی" in page
    assert "۱ از ۴ تسک · ۲۵٪" in page
    assert "۱ از ۲ · ۵۰٪" in page
    assert "ایجنت: AgentX" in page
    assert "تاریخ: ۲۰۲۶-۰۱-۰۲" in page
    assert "شاخه: main" in page
    assert "مالک: sample" in page


def test_unknown_tasks_fall_back_to_english_text():
    page = render_page(SAMPLE_BOARD, SAMPLE_ROADMAP, SAMPLE_BACKLOG)
    assert "P9.8" in page
    assert "Unknown task title" in page
