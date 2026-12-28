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
- Owner: sample of the shop's Excel columns (fake values), needed for P3.1

## Done
- [P0.2] Backend skeleton · QwenWork · 2026-12-24 · main · tests pass
- [P1.1] Persian normalizer · AgentX · 2026-12-25 · main · evidence
- [P3.1] Catalogue · AgentX · 2026-12-25 · main · evidence
- [P3.2] Seller page · AgentX · 2026-12-25 · main · evidence
"""

SAMPLE_ROADMAP = """# Roadmap

## Phase 0 · Foundation (~10 h)
- [x] P0.2 FastAPI skeleton. Done when: test passes. (pytest: 3 passed)
- [ ] P0.6 Persian roadmap page.

## Phase 1 · Persian retrieval quality
- [ ] P1.1 Persian normalizer. Done when: tests pass.
- [ ] P9.8 Unknown task title.

## Phase 10 · v1.2 verified answers (research, ~40 h)
- [ ] P10.1 Survey existing detectors.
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
    assert "&lt;b&gt;thing&lt;/b&gt;" in page
    assert "Custom &lt;b&gt;thing&lt;/b&gt;" in page


def test_render_page_counts_and_phase_titles():
    page = render_page(SAMPLE_BOARD, SAMPLE_ROADMAP, SAMPLE_BACKLOG)
    assert "فاز ۰ · پایه‌گذاری (~۱۰ ساعت)" in page
    assert "فاز ۱ · کیفیت بازیابی فارسی" in page
    assert "فاز ۱۰ · پاسخ‌های راستی‌آزمایی‌شده نسخه ۱٫۲ (~۴۰ ساعت)" in page
    assert "۱ از ۵ تسک · ۲۰٪" in page
    assert "۱ از ۲ · ۵۰٪" in page
    assert "ایجنت: AgentX" in page
    assert "تاریخ:" in page
    assert ">۲۰۲۶-۰۱-۰۲</span>" in page
    assert "شاخه: main" in page
    assert "مالک: نمونه ستون‌های اکسل فروشگاه (مقادیر ساختگی)، لازم برای P3.1" in page
    assert "مالک: sample" not in page

    # Escaping still applies to arbitrary text.
    evil = render_page(
        "## Ready\n- <script>x</script>",
        "## Phase 1 · X\n- [ ] <b>y</b>",
        "## Research\n- [ ] <i>z</i>",
    )
    assert "<script>x</script>" not in evil
    assert "&lt;script&gt;x&lt;/script&gt;" in evil
    assert "<b>y</b>" not in evil
    assert "&lt;b&gt;y&lt;/b&gt;" in evil
    assert "<i>z</i>" not in evil


def test_done_column_shows_phase_chips_only():
    page = render_page(SAMPLE_BOARD, SAMPLE_ROADMAP, SAMPLE_BACKLOG)
    assert '<section class="kcol kcol-done"' in page
    done_col = page.split('<section class="kcol kcol-done"')[1].split("</section>")[0]
    assert '<span class="phase-chip" title="P0">P0 · ۱</span>' in done_col
    assert '<span class="phase-chip" title="P1">P1 · ۱</span>' in done_col
    assert '<span class="phase-chip" title="P3">P3 · ۲</span>' in done_col
    assert "kcard" not in done_col
    assert "Backend skeleton" not in done_col
    assert "evidence" not in done_col

    empty_done = render_page("## Done\n", SAMPLE_ROADMAP, SAMPLE_BACKLOG)
    empty_col = empty_done.split('<section class="kcol kcol-done"')[1].split(
        "</section>"
    )[0]
    assert '<p class="empty">—</p>' in empty_col


def test_unknown_tasks_fall_back_to_english_text():
    page = render_page(SAMPLE_BOARD, SAMPLE_ROADMAP, SAMPLE_BACKLOG)
    assert "P9.8" in page
    assert "Unknown task title" in page
