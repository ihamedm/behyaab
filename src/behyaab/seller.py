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
            f'<p class="empty">{tr(lang, "نتیجه‌ای پیدا نشد.", "No results found.")}</p>'
        )
    columns = _columns(role, lang)
    header = "".join(f"<th>{_esc(label)}</th>" for _, label in columns)
    rows = []
    for result in results:
        cells = "".join(
            f"<td>{_cell(field, result.fields.get(field), lang)}</td>"
            for field, _ in columns
        )
        rows.append(f"<tr>{cells}</tr>")
    count_label = tr(
        lang,
        "نتیجه",
        "result" if len(results) == 1 else "results",
    )
    return (
        f'<p class="count">{digits(lang, len(results))} {count_label}</p>'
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
        f'<a href="{base}?q={quote(sample)}&amp;role={role}">{_esc(sample)}</a>'
        for sample in SAMPLE_QUERIES
    )
    if results is None:
        body = f'<p class="empty">{tr(lang, "نام قطعه، شماره قطعه یا مشخصات آن را بنویسید.", "Enter a part name, part number or specification.")}</p>'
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
    return f"""<!doctype html>
<html lang="{html_lang(lang)}" dir="{html_dir(lang)}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(title)}</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'%3E%3Ccircle cx='8' cy='8' r='6' fill='%2316a34a'/%3E%3C/svg%3E">
<style>{_CSS}</style>
</head>
<body>
<div class="wrap">
<header>
  <div>
    <h1>{tr(lang, "فروشگاه قطعات الکترونیک · جست‌وجوی فروشنده", "Electronics parts shop · Seller search")}</h1>
    <p class="sub">{tr(lang, "نام قطعه، شماره قطعه، قفسه، قیمت خرید و قیمت فروش", "Part name, part number, shelf, purchase price and sale price")}</p>
  </div>
  <span><a href="/lang/{lang_target}?next={quote(base, safe="/")}">{lang_label}</a> · <a href="/roadmap">{tr(lang, "رودمپ پروژه", "Project roadmap")}</a></span>
</header>
<form class="search" method="get" action="{base}">
  <input type="search" name="q" value="{_esc(query)}" maxlength="2000"
    placeholder="{tr(lang, "مثلاً رگولاتور پنج ولت یا 78L05", "e.g. 5V voltage regulator or 78L05")}" aria-label="{tr(lang, "جست‌وجو", "Search")}">
  <select name="role" aria-label="{tr(lang, "نقش", "Role")}">{options}</select>
  <button type="submit">{tr(lang, "جست‌وجو", "Search")}</button>
</form>
<div class="samples"><span>{tr(lang, "نمونه:", "Examples:")}</span> {samples}</div>
<section class="panel">{body}</section>
<p class="status">{rule_text}<br>{tr(lang, "قیمت خرید مستقیم از پایگاه داده می‌آید و قیمت فروش با قاعده نقش در کد حساب می‌شود.", "Purchase price comes directly from the database and sale price is computed by role rules in code.")}</p>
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
    return HTMLResponse(
        render_seller_page(collection_id, query, results, role, resolve_lang(request))
    )
