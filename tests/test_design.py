"""Tests for the Behyaab design system applied to server-rendered pages."""

from __future__ import annotations

from uuid import UUID

from fastapi.testclient import TestClient

from behyaab.auth import render_login_page
from behyaab.demo import render_demo_page
from behyaab.main import create_app
from behyaab.roadmap import render_page
from behyaab.seller import render_seller_page
from behyaab.widget import render_widget_page

BOARD = """# Board
## Doing
- [P9.9] Doing thing · AgentX · 2026-01-02 · main
## Done
- [P0.1] Done thing · AgentX · 2026-01-02 · main
"""
ROADMAP = """# Roadmap
## Phase 0 · Foundation (~10 h)
- [x] P0.1 Done thing.
- [ ] P0.2 Todo thing.
"""
BACKLOG = """# Backlog
## Product
- [ ] Voice search
"""


def test_design_assets_are_served():
    client = TestClient(create_app())
    tokens = client.get("/static/tokens.css")
    assert tokens.status_code == 200
    assert "@font-face" in tokens.text
    assert 'url("fonts/Vazirmatn-Regular.woff2")' in tokens.text
    assert "--accent-solid" in tokens.text
    assert 'data-theme="dark"' in tokens.text
    assert client.get("/static/shared.css").status_code == 200
    assert client.get("/static/app.css").status_code == 200
    assert client.get("/static/theme.js").status_code == 200
    font = client.get("/static/fonts/Vazirmatn-Regular.woff2")
    assert font.status_code == 200
    assert len(font.content) > 1000
    icon = client.get("/static/icons/search.svg")
    assert icon.status_code == 200
    assert "<svg" in icon.text


def test_roadmap_page_uses_design_system():
    page = render_page(BOARD, ROADMAP, BACKLOG)
    assert "/static/tokens.css" in page
    assert "/static/shared.css" in page
    assert "/static/app.css" in page
    assert "/static/theme.js" in page
    assert 'class="topbar"' in page
    assert "data-toggle-theme" in page
    assert 'class="kanban"' in page
    assert 'class="kcol kcol-doing"' in page
    assert 'class="kcard"' in page
    assert 'role="progressbar"' in page
    assert "نقشه‌راه بهیاب" in page


def test_seller_widget_demo_and_login_pages_use_static_assets():
    seller = render_seller_page(
        "11111111-1111-1111-1111-111111111111", "رگولاتور", None
    )
    for href in ("/static/tokens.css", "/static/shared.css", "/static/app.css"):
        assert href in seller
    assert "/static/theme.js" in seller
    assert 'class="topbar' in seller
    assert "data-toggle-theme" in seller

    customer = render_seller_page(
        "11111111-1111-1111-1111-111111111111", "رگولاتور", None, "customer"
    )
    assert 'class="badge badge-info"' in customer

    widget = render_widget_page(UUID("11111111-1111-1111-1111-111111111111"), "قطعات")
    assert "/static/tokens.css" in widget
    assert "/static/theme.js" in widget
    assert 'class="widget-foot"' in widget

    demo = render_demo_page("fa", {})
    assert "/static/tokens.css" in demo
    assert "/static/theme.js" in demo

    login = render_login_page()
    assert "/static/tokens.css" in login
    assert "/static/theme.js" in login
    assert "data-toggle-theme" in login
    assert "/static/shared.css" in login
    assert "/static/app.css" in login
