"""Seller search page for the electronics-shop demo."""

from __future__ import annotations

import html
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from psycopg.types.json import Jsonb

from behyaab.db import get_db
from behyaab.pricing import DEFAULT_ROLE, price_rule, sale_price
from behyaab.search import SearchRequest, execute_search, get_embedder

router = APIRouter(tags=["seller"])

Role = Literal["seller", "customer", "reseller"]
ROLE_LABELS_FA = {
    "seller": "فروشنده",
    "customer": "مشتری",
    "reseller": "همکار / عمده‌فروش",
}
SELLER_COLUMNS = (
    ("name", "نام قطعه"),
    ("part_code", "شماره قطعه"),
    ("shelf", "قفسه"),
    ("purchase_price", "قیمت خرید"),
    ("sale_price", "قیمت فروش"),
)
SAMPLE_QUERIES = ("رگولاتور پنج ولت", "78L05", "خازن الکترولیتی")


def _esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def _fa_digits(value: object) -> str:
    return str(value).translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))


def _price(value: object) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return _esc(value) if value is not None else "—"
    formatted = f"{value:,.0f}".replace(",", "٬")
    return f"{_fa_digits(formatted)} تومان"


def _cell(field: str, value: object) -> str:
    if field in {"purchase_price", "sale_price"}:
        return _price(value)
    if value is None or value == "":
        return "—"
    return _esc(value)


def _columns(role: str) -> tuple[tuple[str, str], ...]:
    sees_purchase = price_rule(role).sees_purchase_price
    return tuple(
        (field, label)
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


def _render_results(results: list, role: str) -> str:
    if not results:
        return '<p class="empty">نتیجه‌ای پیدا نشد.</p>'
    columns = _columns(role)
    header = "".join(f"<th>{label}</th>" for _, label in columns)
    rows = []
    for result in results:
        cells = "".join(
            f"<td>{_cell(field, result.fields.get(field))}</td>" for field, _ in columns
        )
        rows.append(f"<tr>{cells}</tr>")
    return (
        f'<p class="count">{_fa_digits(len(results))} نتیجه</p>'
        f'<div class="table-wrap"><table><thead><tr>{header}</tr></thead>'
        f"<tbody>{''.join(rows)}</tbody></table></div>"
    )


_CSS = """
:root { color-scheme: light; --bg:#f3f5f8; --card:#ffffff; --line:#dde2e8; --text:#1b2430;
  --muted:#687586; --green:#16a34a; --blue:#2563eb; }
* { box-sizing: border-box; margin: 0; padding: 0; }
body { font-family: "Vazirmatn", "IRANSans", "Segoe UI", Tahoma, sans-serif;
  background: var(--bg); color: var(--text); line-height: 1.8; padding: 28px 16px 48px; }
.wrap { max-width: 1080px; margin: 0 auto; }
header { display: flex; justify-content: space-between; align-items: baseline; gap: 12px;
  flex-wrap: wrap; margin-bottom: 18px; }
h1 { font-size: 24px; font-weight: 800; }
.sub { color: var(--muted); font-size: 13px; }
a { color: var(--blue); text-decoration: none; }
a:hover { text-decoration: underline; }
.search { display: flex; gap: 8px; background: var(--card); border: 1px solid var(--line);
  border-radius: 14px; padding: 14px; margin-bottom: 14px; }
.search input { flex: 1; border: 1px solid var(--line); border-radius: 9px; padding: 10px 12px;
  font: inherit; }
.search button { border: 0; border-radius: 9px; background: var(--green); color: #fff;
  padding: 0 22px; font: inherit; font-weight: 700; cursor: pointer; }
.search select { border: 1px solid var(--line); border-radius: 9px; padding: 10px 8px;
  font: inherit; background: #fff; }
.samples { display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 18px; font-size: 12.5px; }
.samples span { color: var(--muted); }
.samples a { background: #e8eef9; border-radius: 999px; padding: 2px 10px; color: #1d4ed8; }
.panel { background: var(--card); border: 1px solid var(--line); border-radius: 14px;
  padding: 16px 18px; box-shadow: 0 1px 2px rgba(15,23,42,.04); }
.empty { color: var(--muted); font-size: 13px; }
.count { color: var(--muted); font-size: 12px; margin-bottom: 8px; }
.table-wrap { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th, td { padding: 9px 10px; border-bottom: 1px solid var(--line); text-align: right; }
th { color: #475569; font-size: 12px; background: #f8fafc; white-space: nowrap; }
tbody tr:last-child td { border-bottom: 0; }
td:nth-child(2), td:nth-child(3) { font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  direction: ltr; text-align: right; unicode-bidi: isolate; }
td:nth-child(4), td:nth-child(5) { white-space: nowrap; }
.status { color: var(--muted); font-size: 12px; margin-top: 16px; }
@media (max-width: 640px) { .search { flex-direction: column; } .search button { padding: 10px; } }
"""


def _role_option(role: str, current: str) -> str:
    selected = " selected" if role == current else ""
    return f'<option value="{role}"{selected}>{_esc(ROLE_LABELS_FA[role])}</option>'


def render_seller_page(
    collection_id: UUID,
    query: str,
    results: list | None = None,
    role: str = DEFAULT_ROLE,
) -> str:
    base = f"/seller/{collection_id}"
    samples = " ".join(
        f'<a href="{base}?q={quote(sample)}&amp;role={role}">{_esc(sample)}</a>'
        for sample in SAMPLE_QUERIES
    )
    if results is None:
        body = '<p class="empty">نام قطعه، شماره قطعه یا مشخصات آن را بنویسید.</p>'
    else:
        body = _render_results(_priced_results(results, role), role)
    rule = price_rule(role)
    options = "".join(_role_option(name, role) for name in ROLE_LABELS_FA)
    access_text = (
        "قیمت خرید نمایش داده می‌شود."
        if rule.sees_purchase_price
        else "قیمت خرید نمایش داده نمی‌شود."
    )
    rule_text = (
        f"نقش: {_esc(ROLE_LABELS_FA[role])} · سود "
        f"{_fa_digits(rule.markup_percent)}٪ روی قیمت خرید · رُند به "
        f"{_fa_digits(f'{rule.round_to:,}'.replace(',', '٬'))} تومان · {access_text}"
    )
    return f"""<!doctype html>
<html lang="fa" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>بهیاب · جست‌وجوی فروشنده</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'%3E%3Ccircle cx='8' cy='8' r='6' fill='%2316a34a'/%3E%3C/svg%3E">
<style>{_CSS}</style>
</head>
<body>
<div class="wrap">
<header>
  <div>
    <h1>فروشگاه قطعات الکترونیک · جست‌وجوی فروشنده</h1>
    <p class="sub">نام قطعه، شماره قطعه، قفسه، قیمت خرید و قیمت فروش</p>
  </div>
  <a href="/roadmap">رودمپ پروژه</a>
</header>
<form class="search" method="get" action="{base}">
  <input type="search" name="q" value="{_esc(query)}" maxlength="2000"
    placeholder="مثلاً رگولاتور پنج ولت یا 78L05" aria-label="جست‌وجو">
  <select name="role" aria-label="نقش">{options}</select>
  <button type="submit">جست‌وجو</button>
</form>
<div class="samples"><span>نمونه:</span> {samples}</div>
<section class="panel">{body}</section>
<p class="status">{rule_text}<br>قیمت خرید مستقیم از پایگاه داده می‌آید و قیمت فروش با قاعده نقش در کد حساب می‌شود.</p>
</div>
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
            conn.execute(
                "INSERT INTO events (workspace_id, collection_id, event_type, payload)"
                " SELECT workspace_id, id, 'search_failed', %s"
                " FROM collections WHERE id = %s",
                (
                    Jsonb(
                        {
                            "query": query,
                            "role": role,
                            "reason": "no_lexical_matches",
                        }
                    ),
                    collection_id,
                ),
            )

        results = execute_search(
            conn,
            collection_id,
            SearchRequest(query=query, limit=20, mode="hybrid"),
            lambda: get_embedder(request),
            allow_restricted=True,
            on_lexical_miss=record_failed_query,
        )
    return HTMLResponse(render_seller_page(collection_id, query, results, role))
