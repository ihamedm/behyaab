"""Public bilingual demo landing site (P8.5).

``GET /demo`` is a small server-rendered showcase page linking the live demos
(seller parts search, city business directory, dashboard, API docs, widget) so
visitors can explore Behyaab without an account. Demo collection IDs are
resolved from the database so the links keep working after a fresh seed.
"""

from __future__ import annotations

import html
from typing import Annotated
from urllib.parse import quote

import psycopg
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse

from behyaab.db import get_db
from behyaab.i18n import digits, html_dir, html_lang, lang_switch_url, resolve_lang, tr

router = APIRouter(tags=["demo"])


def _esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def find_demo_collections(conn: psycopg.Connection) -> dict[str, str]:
    """Return collection IDs for the two electronics demo collections."""
    rows = conn.execute(
        "SELECT w.name, c.name, c.id FROM workspaces w"
        " JOIN collections c ON c.workspace_id = w.id"
        " WHERE (w.name = 'demo-electronics' AND c.name = 'sample-parts')"
        " OR (w.name = 'customer-electronics' AND c.name = 'parts')"
    ).fetchall()
    links: dict[str, str] = {}
    for workspace_name, collection_name, collection_id in rows:
        if workspace_name == "demo-electronics" and collection_name == "sample-parts":
            links["seller"] = str(collection_id)
        elif workspace_name == "customer-electronics" and collection_name == "parts":
            links["customer"] = str(collection_id)
    return links


def _card(
    title: str, body: str, links: list[tuple[str, str]], primary: bool = False
) -> str:
    anchors = "".join(
        f'<a class="button{" primary" if primary and index == 0 else ""}" '
        f'href="{_esc(href)}">{_esc(label)}</a>'
        for index, (href, label) in enumerate(links)
    )
    return (
        f'<article class="card"><h2>{_esc(title)}</h2>'
        f'<p>{_esc(body)}</p><div class="actions">{anchors}</div></article>'
    )


def render_demo_page(
    lang: str = "fa",
    collections: dict[str, str] | None = None,
) -> str:
    collections = collections or {}
    title = tr(lang, "بهیاب · سایت دمو", "Behyaab · Demo site")
    heading = tr(lang, "بهیاب را زنده امتحان کنید", "Try Behyaab live")
    subtitle = tr(
        lang,
        "جست‌وجوی مفهومی فارسی، پاسخ‌های استناددار و ویجت قابل جاسازی روی داده ساختگی. "
        "حساب کاربری برای دموهای عمومی لازم نیست.",
        "Persian semantic search, cited answers and an embeddable widget over "
        "synthetic data. Public demos need no account.",
    )
    switch_label = tr(lang, "English", "فارسی")
    switch_url = lang_switch_url(lang, "/demo")
    cards: list[str] = []
    seller_id = collections.get("seller")
    if seller_id:
        seller_query = quote("رگولاتور پنج ولت")
        cards.append(
            _card(
                tr(lang, "دموی فروشگاه قطعات", "Electronics parts seller demo"),
                tr(
                    lang,
                    "جست‌وجوی ترکیبی روی ۵٬۰۰۰ قطعه: نام قطعه، کد فنی، قفسه و قیمت. "
                    "با نقش فروشنده، مشتری یا بنکدار قیمت خرید محرمانه پنهان می‌شود.",
                    "Hybrid search over 5,000 parts: name, part code, shelf and price. "
                    "Selling prices are role-based and purchase price stays hidden for "
                    "customer and reseller roles.",
                ),
                [
                    (
                        f"/seller/{seller_id}?q={seller_query}",
                        tr(lang, "باز کردن جست‌وجوی قطعات", "Open parts search"),
                    ),
                ],
                primary=True,
            )
        )
    customer_id = collections.get("customer")
    if customer_id:
        cards.append(
            _card(
                tr(lang, "کاتالوگ مشتری", "Customer catalogue"),
                tr(
                    lang,
                    "کاتالوگ ۵٬۰۰۰ قطعه واردشده از اکسل مشتری از طریق API، "
                    "با کنترل دسترسی فیلد قیمت خرید روی سرور.",
                    "5,000-part customer catalogue imported through the API, with "
                    "server-side restricted purchase-price filtering.",
                ),
                [
                    (
                        f"/seller/{customer_id}?q=LM2596&role=customer",
                        tr(lang, "مشاهده با نقش مشتری", "View as customer"),
                    )
                ],
            )
        )
    cards.append(
        _card(
            tr(lang, "دایرکتوری کسب‌وکارهای شهر", "City business directory"),
            tr(
                lang,
                "جست‌وجوی نیازمحور روی ۱۸۰ کسب‌وکار ساختگی با فیلتر منطقه و دسته‌بندی "
                "و پیشنهاد کوتاه استناددار در بالای نتایج.",
                "Need-based search over 180 synthetic businesses with area and category "
                "filters and a short cited recommendation above the results.",
            ),
            [("/directory", tr(lang, "ورود به دایرکتوری", "Open directory"))],
            primary=not seller_id,
        )
    )
    cards.append(
        _card(
            tr(lang, "ویجت جست‌وجو و پرسش", "Search and ask widget"),
            tr(
                lang,
                "یک خط اسکریپت برای افزودن جست‌وجو و گفت‌وگوی استناددار به هر سایت. "
                "راهنمای نصب در docs/WIDGET.md و بارگذار در /widget.js است.",
                "A one-line script embeds search and cited chat on any site. See "
                "docs/WIDGET.md for installation; the loader is served at /widget.js.",
            ),
            [
                ("/widget.js", tr(lang, "مشاهده بارگذار", "View loader script")),
                ("/docs", tr(lang, "مستندات API", "API docs")),
            ],
        )
    )
    cards.append(
        _card(
            tr(lang, "داشبورد مدیریت", "Admin dashboard"),
            tr(
                lang,
                "مدیریت مجموعه‌ها، بارگذاری CSV/Excel، نقشه ستون‌ها، وضعیت کارها، "
                "ارائه‌دهندگان مدل، خزنده سایت و آمار مصرف (نیازمند ورود).",
                "Manage collections, CSV/Excel imports, field mapping, job status, "
                "model providers, website crawler and usage analytics (sign-in required).",
            ),
            [
                ("/dashboard", tr(lang, "ورود به داشبورد", "Open dashboard")),
                ("/login", tr(lang, "صفحه ورود", "Login page")),
            ],
        )
    )
    cards.append(
        _card(
            tr(lang, "نقشه راه و مستندات", "Roadmap and documentation"),
            tr(
                lang,
                "وضعیت زنده پروژه و راهنماهای انگلیسی و فارسی: شروع سریع، API، "
                "تولید متن، عملیات و گزارش فنی.",
                "Live project board and English/Persian guides: quick start, API, "
                "generation, operations and technical report.",
            ),
            [
                ("/roadmap", tr(lang, "نقشه راه", "Roadmap")),
                ("/health", tr(lang, "وضعیت سرویس", "Health check")),
            ],
        )
    )
    cards_html = "".join(cards)
    return f"""<!doctype html>
<html lang="{html_lang(lang)}" dir="{html_dir(lang)}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(title)}</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'%3E%3Ccircle cx='8' cy='8' r='6' fill='%230f766e'/%3E%3C/svg%3E">
<style>
:root {{ --ink:#0f172a; --muted:#475569; --line:#dbe7e4; --brand:#0f766e; --bg:#f4faf8; --card:#ffffff; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; background:var(--bg); color:var(--ink); font-family:"Vazirmatn","Segoe UI",Tahoma,sans-serif; line-height:1.8; }}
.wrap {{ max-width:1080px; margin:0 auto; padding:28px 20px 56px; }}
.top {{ display:flex; justify-content:space-between; align-items:flex-start; gap:16px; margin-bottom:26px; }}
h1 {{ margin:0 0 6px; font-size:clamp(1.6rem, 3vw, 2.2rem); }}
.sub {{ margin:0; color:var(--muted); max-width:760px; }}
.lang {{ white-space:nowrap; background:var(--card); border:1px solid var(--line); border-radius:999px; padding:6px 14px; }}
.lang a {{ color:var(--brand); text-decoration:none; font-weight:600; }}
.grid {{ display:grid; grid-template-columns:repeat(auto-fit, minmax(280px, 1fr)); gap:16px; }}
.card {{ background:var(--card); border:1px solid var(--line); border-radius:16px; padding:18px 18px 14px; display:flex; flex-direction:column; }}
.card h2 {{ margin:0 0 8px; font-size:1.12rem; }}
.card p {{ margin:0 0 14px; color:var(--muted); flex:1; }}
.actions {{ display:flex; flex-wrap:wrap; gap:8px; }}
.button {{ display:inline-block; padding:8px 14px; border-radius:10px; border:1px solid var(--line); color:var(--ink); text-decoration:none; font-weight:600; background:#fff; }}
.button.primary {{ background:var(--brand); border-color:var(--brand); color:#fff; }}
.footer {{ margin-top:26px; color:var(--muted); font-size:.9rem; }}
.footer a {{ color:var(--brand); }}
</style>
</head>
<body>
<div class="wrap">
<header class="top">
  <div>
    <h1>{_esc(heading)}</h1>
    <p class="sub">{_esc(subtitle)}</p>
  </div>
  <div class="lang"><a href="{_esc(switch_url)}">{_esc(switch_label)}</a></div>
</header>
<main class="grid">{cards_html}</main>
<footer class="footer">
  <span>{tr(lang, f"نسخه نمایشی · {digits(lang, 180)} کسب‌وکار و ۵٬۰۰۰ قطعه ساختگی", "Demo instance · 180 businesses and 5,000 synthetic parts")}</span>
  · <a href="/roadmap">{tr(lang, "نقشه راه", "Roadmap")}</a>
  · <a href="/docs">{tr(lang, "Swagger", "Swagger")}</a>
</footer>
</div>
</body>
</html>"""


@router.get("/demo", response_class=HTMLResponse, include_in_schema=False)
def demo_page(
    request: Request,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> HTMLResponse:
    lang = resolve_lang(request)
    try:
        collections = find_demo_collections(conn)
    except psycopg.Error:
        collections = {}
    return HTMLResponse(
        render_demo_page(lang, collections),
        headers={"Cache-Control": "no-store"},
    )
