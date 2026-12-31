"""Seller search page for the electronics-shop demo."""

from __future__ import annotations

import html
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse

from behyaab.db import get_db
from behyaab.events import record_event_for_collection
from behyaab.i18n import digits, html_dir, html_lang, resolve_lang, tr
from behyaab.pricing import DEFAULT_ROLE, price_rule, sale_price
from behyaab.search import SearchRequest, execute_search, get_embedder

router = APIRouter(tags=["seller"])

Role = Literal["seller", "customer", "reseller"]
ROLE_LABELS_FA = {
    "seller": "فروشنده",
    "customer": "مشتری",
    "reseller": "همکار / عمده‌فروش",
}
ROLE_LABELS_EN = {
    "seller": "Seller",
    "customer": "Customer",
    "reseller": "Reseller / Wholesale",
}
SELLER_COLUMNS = (
    ("name", "نام قطعه"),
    ("part_code", "شماره قطعه"),
    ("shelf", "قفسه"),
    ("purchase_price", "قیمت خرید"),
    ("sale_price", "قیمت فروش"),
)
SELLER_COLUMNS_EN = {
    "name": "Part name",
    "part_code": "Part number",
    "shelf": "Shelf",
    "purchase_price": "Purchase price",
    "sale_price": "Sale price",
}
SAMPLE_QUERIES = ("رگولاتور پنج ولت", "78L05", "خازن الکترولیتی")


def _esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def _fa_digits(value: object) -> str:
    return digits("fa", value)


def _price(value: object, lang: str = "fa") -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return _esc(value) if value is not None else "—"
    formatted = f"{value:,.0f}" if lang == "en" else f"{value:,.0f}".replace(",", "٬")
    return f"{digits(lang, formatted)} {tr(lang, 'تومان', 'Toman')}"


def _cell(field: str, value: object, lang: str = "fa") -> str:
    if field in {"purchase_price", "sale_price"}:
        return _price(value, lang)
    if value is None or value == "":
        return "—"
    return _esc(value)


def _columns(role: str, lang: str = "fa") -> tuple[tuple[str, str], ...]:
    sees_purchase = price_rule(role).sees_purchase_price
    return tuple(
        (field, tr(lang, label, SELLER_COLUMNS_EN[field]))
        for field, label in SELLER_COLUMNS
        if field != "purchase_price" or sees_purchase
    )


def _priced_results(results: list, role: str) -> list:
    rule = price_rule(role)
    priced = []
    for result in results:
        fields = dict(result.fields)
        purchase = fields.get("purchase_price")
        if (
            isinstance(purchase, (int, float))
            and not isinstance(purchase, bool)
            and purchase > 0
        ):
            fields["sale_price"] = sale_price(purchase, role)
        if not rule.sees_purchase_price:
            fields.pop("purchase_price", None)
        priced.append(result.model_copy(update={"fields": fields}))
    return priced


def _render_results(results: list, role: str, lang: str = "fa") -> str:
    if not results:
        return (
            '<div class="seller-empty">'
            '<svg width="40" height="40" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
            'stroke-width="1.75" stroke-linecap="round" aria-hidden="true">'
            '<path d="M 11 4 a 7 7 0 1 0 0.01 0 M 20 20 L 16.5 16.5"/></svg>'
            f'<div class="title">{tr(lang, "نتیجه‌ای پیدا نشد.", "No results found.")}</div>'
            "</div>"
        )
    columns = _columns(role, lang)
    header = "".join(f"<th>{_esc(label)}</th>" for _, label in columns)
    rows = []
    for result in results:
        cells = []
        for field, _ in columns:
            cell_class = ' class="ltr"' if field in {"part_code", "shelf"} else ""
            cells.append(
                f"<td{cell_class}>{_cell(field, result.fields.get(field), lang)}</td>"
            )
        rows.append(f"<tr>{''.join(cells)}</tr>")
    count_label = tr(
        lang,
        "نتیجه",
        "result" if len(results) == 1 else "results",
    )
    return (
        f'<p class="count">{digits(lang, len(results))} {count_label}</p>'
        f'<div class="table-wrap"><table class="data"><thead><tr>{header}</tr></thead>'
        f"<tbody>{''.join(rows)}</tbody></table></div>"
    )


def _role_option(role: str, current: str, lang: str = "fa") -> str:
    selected = " selected" if role == current else ""
    label = tr(lang, ROLE_LABELS_FA[role], ROLE_LABELS_EN[role])
    return f'<option value="{role}"{selected}>{_esc(label)}</option>'


def render_seller_page(
    collection_id: UUID,
    query: str,
    results: list | None = None,
    role: str = DEFAULT_ROLE,
    lang: str = "fa",
) -> str:
    base = f"/seller/{collection_id}"
    samples = " ".join(
        f'<a class="chip" href="{base}?q={quote(sample)}&amp;role={role}">{_esc(sample)}</a>'
        for sample in SAMPLE_QUERIES
    )
    if results is None:
        body = (
            '<div class="seller-empty">'
            '<svg width="40" height="40" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
            'stroke-width="1.75" stroke-linecap="round" aria-hidden="true">'
            '<path d="M 11 4 a 7 7 0 1 0 0.01 0 M 20 20 L 16.5 16.5"/></svg>'
            f'<div class="title">{tr(lang, "نام قطعه، شماره قطعه یا مشخصات آن را بنویسید.", "Enter a part name, part number or specification.")}</div>'
            "</div>"
        )
    else:
        body = _render_results(_priced_results(results, role), role, lang)
    rule = price_rule(role)
    options = "".join(_role_option(name, role, lang) for name in ROLE_LABELS_FA)
    access_text = (
        tr(lang, "قیمت خرید نمایش داده می‌شود.", "Purchase price is shown.")
        if rule.sees_purchase_price
        else tr(lang, "قیمت خرید نمایش داده نمی‌شود.", "Purchase price is hidden.")
    )
    rounded = (
        f"{rule.round_to:,}" if lang == "en" else f"{rule.round_to:,}".replace(",", "٬")
    )
    rule_text = tr(
        lang,
        f"نقش: {_esc(ROLE_LABELS_FA[role])} · سود "
        f"{digits(lang, rule.markup_percent)}٪ روی قیمت خرید · رُند به "
        f"{digits(lang, rounded)} تومان · {access_text}",
        f"Role: {_esc(ROLE_LABELS_EN[role])} · {digits(lang, rule.markup_percent)}% "
        f"markup on purchase price · rounded to {digits(lang, rounded)} Toman · "
        f"{access_text}",
    )
    lang_target = "fa" if lang == "en" else "en"
    lang_label = "فارسی" if lang == "en" else "English"
    title = tr(lang, "بهیاب · جست‌وجوی فروشنده", "Behyaab · Seller search")
    role_label = tr(lang, ROLE_LABELS_FA[role], ROLE_LABELS_EN[role])
    theme_label = tr(lang, "پوسته", "Theme")
    return f"""<!doctype html>
<html lang="{html_lang(lang)}" dir="{html_dir(lang)}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(title)}</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'%3E%3Ccircle cx='8' cy='8' r='6' fill='%230F62FE'/%3E%3C/svg%3E">
<link rel="stylesheet" href="/static/tokens.css">
<link rel="stylesheet" href="/static/kashi/kashi.css">
<link rel="stylesheet" href="/static/brand.css">
<link rel="stylesheet" href="/static/shared.css">
<link rel="stylesheet" href="/static/app.css">
<script src="/static/theme.js"></script>
</head>
<body>
<header class="topbar seller-topbar">
  <a class="brand" href="/roadmap">
    <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M 12 2 L 2 7 L 12 12 L 22 7 Z M 2 17 L 12 22 L 22 17 M 2 12 L 12 17 L 22 12"/></svg>
    {tr(lang, "بهیاب · جست‌وجوی فروشنده", "Behyaab · Seller search")}
  </a>
  <nav>
    <a href="/roadmap">{tr(lang, "رودمپ پروژه", "Project roadmap")}</a>
    <a href="{base}" aria-current="page">{tr(lang, "جست‌وجوی فروشنده", "Seller search")}</a>
    <a href="/dashboard">{tr(lang, "میزکار", "Dashboard")}</a>
    <a href="/demo">{tr(lang, "دمو", "Demo")}</a>
  </nav>
  <span class="spacer"></span>
  <span class="badge badge-info">{_esc(role_label)}</span>
  <a class="btn btn-ghost btn-sm" style="margin-top:0" href="/lang/{lang_target}?next={quote(base, safe="/")}">{lang_label}</a>
  <button type="button" class="btn btn-ghost btn-sm theme-toggle" style="margin-top:0" data-toggle-theme aria-label="{_esc(theme_label)}">
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" aria-hidden="true"><path d="M 20 13.5 C 16 14.5 11.5 11.5 11.5 6.5 C 11.5 5.3 11.8 4.1 12.3 3 C 7 4.4 4 8.8 4 13 C 4 18 8 22 13 22 C 17.5 22 21.2 18.5 21.9 14.3 C 21.3 13.9 20.7 13.6 20 13.5 Z"/></svg>
    <span>{_esc(theme_label)}</span>
  </button>
</header>
<main class="page">
<div class="container">
  <div class="page-head">
    <h1>{tr(lang, "جست‌وجوی قطعات", "Parts search")}</h1>
    <span class="sub">{tr(lang, "فروشگاه قطعات الکترونیک · جست‌وجوی فروشنده · نام قطعه، شماره قطعه، قفسه، قیمت خرید و قیمت فروش", "Electronics parts shop · Seller search · part name, part number, shelf, purchase price and sale price")}</span>
  </div>
  <form class="search search-lg seller-search-row" method="get" action="{base}" role="search">
    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" aria-hidden="true"><path d="M 11 4 a 7 7 0 1 0 0.01 0 M 20 20 L 16.5 16.5"/></svg>
    <input type="search" name="q" value="{_esc(query)}" maxlength="2000"
      placeholder="{tr(lang, "مثلاً رگولاتور پنج ولت یا 78L05", "e.g. 5V voltage regulator or 78L05")}" aria-label="{tr(lang, "جست‌وجو", "Search")}">
    <select name="role" aria-label="{tr(lang, "نقش", "Role")}" style="width:auto">{options}</select>
    <button type="submit" class="btn btn-primary" style="margin-top:0">{tr(lang, "جست‌وجو", "Search")}</button>
  </form>
  <div class="samples seller-meta-row"><span>{tr(lang, "نمونه:", "Examples:")}</span> {samples}</div>
  <section class="card seller-panel">{body}</section>
  <p class="seller-status">{rule_text}<br>{tr(lang, "قیمت خرید مستقیم از پایگاه داده می‌آید و قیمت فروش با قاعده نقش در کد حساب می‌شود.", "Purchase price comes directly from the database and sale price is computed by role rules in code.")}</p>
</div>
</main>
</body>
</html>"""


@router.get(
    "/seller/{collection_id}",
    response_class=HTMLResponse,
    include_in_schema=False,
)
def seller_search(
    collection_id: UUID,
    request: Request,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
    q: str = "",
    role: Role = DEFAULT_ROLE,
) -> HTMLResponse:
    query = q.strip()
    if len(query) > 2000:
        raise HTTPException(status_code=422, detail="query too long")
    results = None
    if query:

        def record_failed_query() -> None:
            record_event_for_collection(
                conn,
                collection_id,
                "search_failed",
                {
                    "query": query,
                    "role": role,
                    "reason": "no_lexical_matches",
                },
            )

        results = execute_search(
            conn,
            collection_id,
            SearchRequest(query=query, limit=20, mode="hybrid"),
            lambda: get_embedder(request),
            allow_restricted=True,
            on_lexical_miss=record_failed_query,
        )
    return HTMLResponse(
        render_seller_page(collection_id, query, results, role, resolve_lang(request))
    )
