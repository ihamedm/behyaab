"""Dashboard collections, field mapping, imports and job status (P6.2)."""

from __future__ import annotations

import json
import logging
import re
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import parse_qs, quote
from uuid import UUID, uuid4

import psycopg
from fastapi import APIRouter, Depends, File, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import ValidationError

from behyaab.answers import (
    AnswerPayload,
    build_messages,
    build_sources,
    generate_answer,
    get_fallback_generator,
)
from behyaab.auth import (
    COOKIE_NAME,
    DashboardUser,
    esc,
    forbidden_page,
    page_shell,
    resolve_session,
)
from behyaab.conversations import (
    append_message,
    create_conversation,
    get_conversation,
    load_history,
)
from behyaab.crawler import (
    CrawlError,
    CrawlSource,
    create_crawl_source,
    delete_crawl_source,
    enqueue_crawl_source_now,
    list_crawl_sources,
    toggle_crawl_source,
)
from behyaab.db import get_db
from behyaab.importer import ColumnMapping, FieldType, import_table, read_table
from behyaab.jobs import enqueue_item_job
from behyaab.provider_config import (
    DEFAULT_BASE_URLS,
    DEFAULT_TIMEOUTS,
    ProviderConfigError,
    ProviderInput,
    ProviderSettings,
    encryption_key_configured,
    load_provider_settings,
    save_provider_settings,
)
from behyaab.rewrite import rewrite_follow_up
from behyaab.search import SearchRequest, execute_search, get_embedder
from behyaab.usage import (
    SpendLimitExceeded,
    check_spend_limits,
    record_usage,
    usage_from_outcome,
)

logger = logging.getLogger("behyaab.dashboard")

router = APIRouter(tags=["dashboard"], include_in_schema=False)
IMPORT_DIR = Path(tempfile.gettempdir()) / "behyaab-dashboard-imports"
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
FIELD_TYPES: tuple[FieldType, ...] = ("text", "code", "number", "boolean", "date")
FIELD_TYPE_LABELS_FA = {
    "text": "متن",
    "code": "کد",
    "number": "عدد",
    "boolean": "بله/خیر",
    "date": "تاریخ",
}
JOB_STATUS_LABELS_FA = {
    "queued": "در صف",
    "running": "در حال اجرا",
    "done": "انجام‌شده",
    "failed": "ناموفق",
}

FLAG_COLUMNS = ("searchable", "filterable", "returned", "restricted")
FLAG_LABELS_FA = {
    "searchable": "قابل جست‌وجو",
    "filterable": "قابل فیلتر",
    "returned": "در نتایج",
    "restricted": "محرمانه",
}


@dataclass(frozen=True)
class CollectionInfo:
    id: UUID
    name: str
    created_at: datetime


@dataclass(frozen=True)
class CollectionRow:
    info: CollectionInfo
    field_count: int
    item_count: int
    queued_jobs: int
    running_jobs: int
    failed_jobs: int


@dataclass(frozen=True)
class FieldInfo:
    name: str
    field_type: FieldType
    searchable: bool
    filterable: bool
    returned: bool
    restricted: bool
    ordinal: int


@dataclass(frozen=True)
class FieldUpdate:
    name: str
    field_type: FieldType
    searchable: bool
    filterable: bool
    returned: bool
    restricted: bool


@dataclass(frozen=True)
class JobInfo:
    id: UUID
    status: str
    kind: str
    attempts: int
    max_attempts: int
    error: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    collection_name: str = ""


@dataclass(frozen=True)
class ImportPreview:
    upload_id: str
    filename: str
    headers: tuple[str, ...]
    row_count: int


@dataclass(frozen=True)
class ProviderFormState:
    order: str
    cloud_enabled: bool
    cloud_base_url: str
    cloud_model: str
    cloud_has_key: bool
    local_enabled: bool
    local_base_url: str
    local_model: str
    local_has_key: bool


PROVIDER_ORDER_OPTIONS_FA = {
    "cloud_first": "اول مدل ابری، بعد مدل محلی",
    "local_first": "اول مدل محلی، بعد مدل ابری",
}
PROVIDER_ORDER_MAP = {
    "cloud_first": ("cloud", "local"),
    "local_first": ("local", "cloud"),
}


def _fa_digits(value: object) -> str:
    return str(value).translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))


def _dt(value: datetime | None) -> str:
    if value is None:
        return "—"
    return _fa_digits(value.strftime("%Y-%m-%d %H:%M"))


def list_collections(
    conn: psycopg.Connection, workspace_id: UUID
) -> list[CollectionRow]:
    rows = conn.execute(
        "SELECT c.id, c.name, c.created_at,"
        " (SELECT count(*) FROM collection_fields f WHERE f.collection_id = c.id),"
        " (SELECT count(*) FROM items i WHERE i.collection_id = c.id),"
        " (SELECT count(*) FROM jobs j WHERE j.collection_id = c.id"
        "   AND j.status = 'queued'),"
        " (SELECT count(*) FROM jobs j WHERE j.collection_id = c.id"
        "   AND j.status = 'running'),"
        " (SELECT count(*) FROM jobs j WHERE j.collection_id = c.id"
        "   AND j.status = 'failed')"
        " FROM collections c"
        " WHERE c.workspace_id = %s"
        " ORDER BY c.created_at DESC, c.name",
        (workspace_id,),
    ).fetchall()
    return [
        CollectionRow(
            info=CollectionInfo(id=row[0], name=row[1], created_at=row[2]),
            field_count=row[3],
            item_count=row[4],
            queued_jobs=row[5],
            running_jobs=row[6],
            failed_jobs=row[7],
        )
        for row in rows
    ]


def create_collection(conn: psycopg.Connection, workspace_id: UUID, name: str) -> UUID:
    cleaned = name.strip()
    if not cleaned or len(cleaned) > 200:
        raise ValueError("نام کالکشن باید بین ۱ تا ۲۰۰ نویسه باشد.")
    try:
        row = conn.execute(
            "INSERT INTO collections (workspace_id, name) VALUES (%s, %s) RETURNING id",
            (workspace_id, cleaned),
        ).fetchone()
    except psycopg.errors.UniqueViolation as exc:
        raise ValueError("کالکشنی با این نام در این فضای کاری وجود دارد.") from exc
    assert row is not None
    return row[0]


def get_collection(
    conn: psycopg.Connection, workspace_id: UUID, collection_id: UUID
) -> CollectionInfo | None:
    row = conn.execute(
        "SELECT id, name, created_at FROM collections"
        " WHERE id = %s AND workspace_id = %s",
        (collection_id, workspace_id),
    ).fetchone()
    if row is None:
        return None
    return CollectionInfo(id=row[0], name=row[1], created_at=row[2])


def list_fields(conn: psycopg.Connection, collection_id: UUID) -> list[FieldInfo]:
    rows = conn.execute(
        "SELECT name, field_type, searchable, filterable, returned, restricted,"
        " ordinal FROM collection_fields WHERE collection_id = %s"
        " ORDER BY ordinal, name",
        (collection_id,),
    ).fetchall()
    return [
        FieldInfo(
            name=row[0],
            field_type=row[1],
            searchable=row[2],
            filterable=row[3],
            returned=row[4],
            restricted=row[5],
            ordinal=row[6],
        )
        for row in rows
    ]


def update_fields(
    conn: psycopg.Connection,
    collection_id: UUID,
    updates: Iterable[FieldUpdate],
) -> int:
    updates = list(updates)
    reindex = False
    with conn.transaction():
        current = {
            row[0]: (row[1], row[2])
            for row in conn.execute(
                "SELECT name, searchable, restricted FROM collection_fields"
                " WHERE collection_id = %s",
                (collection_id,),
            ).fetchall()
        }
        for update in updates:
            if update.field_type not in FIELD_TYPES:
                raise ValueError(f"unknown field type: {update.field_type}")
            if current.get(update.name) != (
                update.searchable,
                update.restricted,
            ):
                reindex = True
            conn.execute(
                "UPDATE collection_fields SET field_type = %s, searchable = %s,"
                " filterable = %s, returned = %s, restricted = %s"
                " WHERE collection_id = %s AND name = %s",
                (
                    update.field_type,
                    update.searchable,
                    update.filterable,
                    update.returned,
                    update.restricted,
                    collection_id,
                    update.name,
                ),
            )
        if reindex:
            item_ids = [
                row[0]
                for row in conn.execute(
                    "SELECT id FROM items WHERE collection_id = %s",
                    (collection_id,),
                ).fetchall()
            ]
            for item_id in item_ids:
                enqueue_item_job(conn, collection_id, item_id)
    return len(updates)


def job_counts(conn: psycopg.Connection, collection_id: UUID) -> dict[str, int]:
    counts = {"queued": 0, "running": 0, "done": 0, "failed": 0}
    for status, count in conn.execute(
        "SELECT status, count(*) FROM jobs WHERE collection_id = %s GROUP BY status",
        (collection_id,),
    ).fetchall():
        counts[status] = count
    return counts


def recent_jobs(
    conn: psycopg.Connection,
    *,
    collection_id: UUID | None = None,
    workspace_id: UUID | None = None,
    limit: int = 20,
) -> list[JobInfo]:
    if collection_id is not None:
        where = "j.collection_id = %s"
        params: tuple[Any, ...] = (collection_id, limit)
    else:
        where = "j.workspace_id = %s"
        params = (workspace_id, limit)
    rows = conn.execute(
        "SELECT j.id, j.status, j.kind, j.attempts, j.max_attempts, j.error,"
        " j.created_at, j.started_at, j.finished_at, COALESCE(c.name, '')"
        " FROM jobs j LEFT JOIN collections c ON c.id = j.collection_id"
        f" WHERE {where}"
        " ORDER BY j.created_at DESC, j.id DESC LIMIT %s",
        params,
    ).fetchall()
    return [
        JobInfo(
            id=row[0],
            status=row[1],
            kind=row[2],
            attempts=row[3],
            max_attempts=row[4],
            error=row[5],
            created_at=row[6],
            started_at=row[7],
            finished_at=row[8],
            collection_name=row[9],
        )
        for row in rows
    ]


def _header(user: DashboardUser, title: str, meta_html: str = "") -> str:
    meta = f'<div class="meta">{meta_html}</div>' if meta_html else ""
    return f"""<header>
  <div>
    <h1>{esc(title)}</h1>
    {meta}
    <div class="meta">
      <a href="/dashboard">داشبورد</a> ·
      <a href="/dashboard/collections">کالکشن‌ها</a> ·
      <a href="/dashboard/jobs">کارها</a>{
        ' · <a href="/dashboard/playground">آزمایشگاه</a>'
        if user.can("view_collections")
        else ""
    }{
        ' · <a href="/dashboard/crawler">خزنده وب</a>'
        if user.can("view_collections")
        else ""
    }{
        ' · <a href="/dashboard/providers">مدل‌های زبانی</a>'
        if user.can("manage_providers")
        else ""
    }
    </div>
  </div>
  <form method="post" action="/logout">
    <button class="logout" type="submit">خروج</button>
  </form>
</header>"""


def _banners(*, notice: str | None = None, error: str | None = None) -> str:
    parts = []
    if notice:
        parts.append(f'<div class="success" role="status">{esc(notice)}</div>')
    if error:
        parts.append(f'<div class="error" role="alert">{esc(error)}</div>')
    return "".join(parts)


def _render_not_found(message: str) -> HTMLResponse:
    body = f"""<div class="card">
<h1>یافت نشد</h1>
<p>{esc(message)}</p>
<p><a href="/dashboard/collections">بازگشت به کالکشن‌ها</a></p>
</div>"""
    return HTMLResponse(page_shell("یافت نشد", body), status_code=404)


def _job_badges(counts: dict[str, int]) -> str:
    parts = []
    for key, label in JOB_STATUS_LABELS_FA.items():
        value = counts.get(key, 0)
        if value:
            parts.append(
                f'<span class="badge">{esc(label)}: {_fa_digits(value)}</span>'
            )
    return "".join(parts) or '<span class="small">بدون کار</span>'


def _jobs_table(jobs: list[JobInfo], *, show_collection: bool = False) -> str:
    if not jobs:
        return '<p class="small">هنوز کاری ثبت نشده است.</p>'
    header = (
        ("<th>کالکشن</th>" if show_collection else "")
        + """<th>وضعیت</th><th>نوع</th><th>تلاش</th><th>خطا</th>
      <th>ساخته‌شده</th><th>پایان</th>"""
    )
    rows = []
    for job in jobs:
        status_class = (
            "ok" if job.status == "done" else ("bad" if job.status == "failed" else "")
        )
        status_label = JOB_STATUS_LABELS_FA.get(job.status, job.status)
        kind = {
            "index_item": "نمایه‌سازی آیتم",
            "crawl_source": "خزش سایت",
        }.get(job.kind, job.kind)
        collection_cell = f"<td>{esc(job.collection_name or '—')}</td>"
        error = esc((job.error or "—")[:240])
        rows.append(
            "<tr>"
            + (collection_cell if show_collection else "")
            + f'<td class="{status_class}">{esc(status_label)}</td>'
            f"<td>{esc(kind)}</td>"
            f"<td>{_fa_digits(job.attempts)} / {_fa_digits(job.max_attempts)}</td>"
            f"<td>{error}</td>"
            f"<td>{_dt(job.created_at)}</td>"
            f"<td>{_dt(job.finished_at)}</td>"
            "</tr>"
        )
    return (
        f'<table class="dash"><thead><tr>{header}</tr></thead>'
        f"<tbody>{''.join(rows)}</tbody></table>"
    )


def render_collections_page(
    user: DashboardUser,
    rows: list[CollectionRow],
    *,
    created: bool = False,
    error: str | None = None,
    new_name: str = "",
) -> str:
    notice = "کالکشن ساخته شد." if created else None
    table_rows = []
    for row in rows:
        jobs_bits = []
        if row.queued_jobs:
            jobs_bits.append(f"در صف: {_fa_digits(row.queued_jobs)}")
        if row.running_jobs:
            jobs_bits.append(f"در حال اجرا: {_fa_digits(row.running_jobs)}")
        if row.failed_jobs:
            jobs_bits.append(f"ناموفق: {_fa_digits(row.failed_jobs)}")
        jobs_text = " · ".join(jobs_bits) or "—"
        table_rows.append(
            "<tr>"
            f'<td><a href="/dashboard/collections/{row.info.id}">'
            f"{esc(row.info.name)}</a></td>"
            f"<td>{_fa_digits(row.field_count)}</td>"
            f"<td>{_fa_digits(row.item_count)}</td>"
            f"<td>{jobs_text}</td>"
            f"<td>{_dt(row.info.created_at)}</td>"
            "</tr>"
        )
    table = (
        '<table class="dash"><thead><tr><th>نام کالکشن</th><th>فیلدها</th>'
        "<th>آیتم‌ها</th><th>کارها</th><th>ساخته‌شده</th></tr></thead>"
        f"<tbody>{''.join(table_rows)}</tbody></table>"
        if rows
        else '<p class="small">هنوز کالکشنی وجود ندارد.</p>'
    )
    create_card = ""
    if user.can("manage_collections"):
        create_card = f"""<div class="card section">
  <h2>ایجاد کالکشن جدید</h2>
  <form method="post" action="/dashboard/collections" class="row">
    <input name="name" maxlength="200" required
      placeholder="نام کالکشن، مثلاً قطعات الکترونیک"
      value="{esc(new_name)}" aria-label="نام کالکشن">
    <button type="submit">ایجاد کالکشن</button>
  </form>
</div>"""
    body = (
        _header(
            user,
            "کالکشن‌ها و داده‌ها",
            f"فضای کاری: {esc(user.workspace_name)}",
        )
        + _banners(notice=notice, error=error)
        + f'<div class="card"><h2>کالکشن‌ها</h2>{table}</div>'
        + create_card
    )
    return page_shell("کالکشن‌ها و داده‌ها", body)


def _fields_section(
    collection: CollectionInfo,
    fields: list[FieldInfo],
    *,
    editable: bool,
) -> str:
    if not fields:
        return '<div class="card section"><h2>نگاشت فیلدها</h2><p class="small">هنوز فیلدی ثبت نشده است. با ورود یک فایل، فیلدها ساخته می‌شوند.</p></div>'
    rows = []
    for index, field in enumerate(fields):
        type_options = "".join(
            f'<option value="{name}"{" selected" if name == field.field_type else ""}>'
            f"{FIELD_TYPE_LABELS_FA[name]}</option>"
            for name in FIELD_TYPES
        )
        if editable:
            flag_cells = "".join(
                "<td>"
                f'<label class="check"><input type="checkbox" name="{flag}_{index}"'
                f"{' checked' if getattr(field, flag) else ''}></label>"
                "</td>"
                for flag in FLAG_COLUMNS
            )
            rows.append(
                "<tr>"
                f"<td>{esc(field.name)}"
                f'<input type="hidden" name="fname_{index}" value="{esc(field.name)}"></td>'
                f'<td><select name="ftype_{index}" aria-label="نوع {esc(field.name)}">'
                f"{type_options}</select></td>{flag_cells}</tr>"
            )
        else:
            flag_cells = "".join(
                f"<td>{'✓' if getattr(field, flag) else '—'}</td>"
                for flag in FLAG_COLUMNS
            )
            rows.append(
                f"<tr><td>{esc(field.name)}</td>"
                f"<td>{FIELD_TYPE_LABELS_FA.get(field.field_type, field.field_type)}</td>"
                f"{flag_cells}</tr>"
            )
    header = "<th>نام فیلد</th><th>نوع</th>" + "".join(
        f"<th>{FLAG_LABELS_FA[flag]}</th>" for flag in FLAG_COLUMNS
    )
    table = (
        f'<table class="dash"><thead><tr>{header}</tr></thead>'
        f"<tbody>{''.join(rows)}</tbody></table>"
    )
    if editable:
        return f"""<div class="card section">
  <h2>نگاشت فیلدها</h2>
  <form method="post" action="/dashboard/collections/{collection.id}/fields">
    <input type="hidden" name="field_count" value="{len(fields)}">
    {table}
    <button type="submit">ذخیره نگاشت فیلدها</button>
  </form>
</div>"""
    return f'<div class="card section"><h2>نگاشت فیلدها</h2>{table}</div>'


def _import_section(
    collection: CollectionInfo,
    fields: list[FieldInfo],
    preview: ImportPreview | None,
) -> str:
    if preview is None:
        return f"""<div class="card section">
  <h2>ورود داده از CSV / XLSX</h2>
  <p class="small">فایل را بارگذاری کنید تا ستون‌ها را به فیلدها نگاشت کنید. حداکثر حجم فایل ۲۰ مگابایت است.</p>
  <form method="post" action="/dashboard/collections/{collection.id}/uploads"
    enctype="multipart/form-data" class="row">
    <input type="file" name="file" accept=".csv,.xlsx" required aria-label="فایل داده">
    <button type="submit">بارگذاری و پیش‌نمایش</button>
  </form>
</div>"""
    by_name = {field.name: field for field in fields}
    external_options = "".join(
        f'<option value="{esc(header)}">{esc(header)}</option>'
        for header in preview.headers
    )
    rows = []
    for index, header in enumerate(preview.headers):
        existing = by_name.get(header)
        mapped_name = existing.name if existing else header
        field_type = existing.field_type if existing else "text"
        flags = {
            "searchable": existing.searchable if existing else True,
            "filterable": existing.filterable if existing else False,
            "returned": existing.returned if existing else True,
            "restricted": existing.restricted if existing else False,
        }
        include = existing is not None or index != 0
        type_options = "".join(
            f'<option value="{name}"{" selected" if name == field_type else ""}>'
            f"{FIELD_TYPE_LABELS_FA[name]}</option>"
            for name in FIELD_TYPES
        )
        checkboxes = "".join(
            f'<label class="check"><input type="checkbox" name="{flag}_{index}"'
            f"{' checked' if flags[flag] else ''}> {FLAG_LABELS_FA[flag]}</label>"
            for flag in FLAG_COLUMNS
        )
        rows.append(
            '<div class="import-row">'
            f'<div class="small">{esc(header)}</div>'
            f'<div><input name="field_{index}" value="{esc(mapped_name)}"'
            f' aria-label="نام فیلد برای {esc(header)}"></div>'
            f'<div><select name="ftype_{index}"'
            f' aria-label="نوع {esc(header)}">{type_options}</select></div>'
            '<div class="flags">'
            f'<label class="check"><input type="checkbox" name="include_{index}"'
            f"{' checked' if include else ''}> شامل شود</label>"
            f"{checkboxes}</div>"
            "</div>"
        )
    return f"""<div class="card section">
  <h2>نگاشت ستون‌های فایل: {esc(preview.filename)}</h2>
  <p class="small">{_fa_digits(len(preview.headers))} ستون، {_fa_digits(preview.row_count)} ردیف.
    ستون شناسه بیرونی (کلید یکتای هر آیتم) را انتخاب کنید و ستون‌هایی را که باید فیلد شوند علامت بزنید.</p>
  <form method="post" action="/dashboard/collections/{collection.id}/import">
    <input type="hidden" name="upload_id" value="{esc(preview.upload_id)}">
    <label for="external_id">ستون شناسه بیرونی (external_id)</label>
    <select id="external_id" name="external_id">{external_options}</select>
    <div class="import-head"><span>ستون فایل</span><span>نام فیلد</span><span>نوع</span></div>
    {"".join(rows)}
    <button type="submit">ورود داده و صف نمایه‌سازی</button>
    <a class="small" href="/dashboard/collections/{collection.id}" style="margin-right:10px">انصراف</a>
  </form>
</div>"""


def _render_collection_detail(
    user: DashboardUser,
    collection: CollectionInfo,
    fields: list[FieldInfo],
    counts: dict[str, int],
    jobs: list[JobInfo],
    *,
    notice: str | None = None,
    error: str | None = None,
    preview: ImportPreview | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    editable = user.can("manage_collections")
    meta = (
        f"فضای کاری: {esc(user.workspace_name)} · "
        f'شناسه: <span class="mono">{esc(collection.id)}</span>'
    )
    body = (
        _header(user, collection.name, meta)
        + _banners(notice=notice, error=error)
        + _fields_section(collection, fields, editable=editable)
    )
    if editable:
        body += _import_section(collection, fields, preview)
    body += f"""<div class="card section">
  <h2>وضعیت کارهای نمایه‌سازی</h2>
  <p>{_job_badges(counts)}</p>
  {_jobs_table(jobs)}
  <p class="small"><a href="/dashboard/jobs">همه کارهای فضای کاری</a></p>
</div>"""
    return HTMLResponse(
        page_shell(collection.name, body),
        status_code=status_code,
        headers={"Cache-Control": "no-store"},
    )


async def _form(request: Request) -> dict[str, list[str]]:
    raw = (await request.body()).decode("utf-8", errors="replace")
    return parse_qs(raw, keep_blank_values=True)


def _value(form: dict[str, list[str]], key: str) -> str:
    return (form.get(key) or [""])[0]


def _display_name(user: DashboardUser) -> str:
    return user.display_name


@router.get(
    "/dashboard/collections",
    response_class=HTMLResponse,
    response_model=None,
    include_in_schema=False,
)
def collections_page(
    request: Request,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> HTMLResponse | RedirectResponse:
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse(
            f"/login?next={quote(request.url.path)}", status_code=303
        )
    if not user.can("view_collections"):
        return forbidden_page()
    rows = list_collections(conn, user.workspace_id)
    created = request.query_params.get("created") == "1"
    return HTMLResponse(
        render_collections_page(user, rows, created=created),
        headers={"Cache-Control": "no-store"},
    )


@router.post(
    "/dashboard/collections",
    response_class=HTMLResponse,
    response_model=None,
    include_in_schema=False,
)
async def create_collection_page(
    request: Request,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> HTMLResponse | RedirectResponse:
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse(
            f"/login?next={quote(request.url.path)}", status_code=303
        )
    if not user.can("manage_collections"):
        return forbidden_page()
    form = await _form(request)
    name = _value(form, "name")
    try:
        collection_id = create_collection(conn, user.workspace_id, name)
    except ValueError as exc:
        rows = list_collections(conn, user.workspace_id)
        return HTMLResponse(
            render_collections_page(user, rows, error=str(exc), new_name=name.strip()),
            status_code=400,
            headers={"Cache-Control": "no-store"},
        )
    logger.info(
        "dashboard collection created workspace_id=%s collection_id=%s user_id=%s",
        user.workspace_id,
        collection_id,
        user.id,
    )
    response = RedirectResponse(
        f"/dashboard/collections/{collection_id}?created=1", status_code=303
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get(
    "/dashboard/collections/{collection_id}",
    response_class=HTMLResponse,
    response_model=None,
    include_in_schema=False,
)
def collection_detail_page(
    collection_id: UUID,
    request: Request,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> HTMLResponse | RedirectResponse:
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse(
            f"/login?next={quote(request.url.path)}", status_code=303
        )
    if not user.can("view_collections"):
        return forbidden_page()
    collection = get_collection(conn, user.workspace_id, collection_id)
    if collection is None:
        return _render_not_found("کالکشن پیدا نشد.")
    notice_parts = []
    if request.query_params.get("created") == "1":
        notice_parts.append("کالکشن ساخته شد.")
    if request.query_params.get("fields_saved") == "1":
        notice_parts.append("نگاشت فیلدها ذخیره شد.")
    imported = request.query_params.get("imported")
    if imported:
        try:
            inserted, updated, unchanged = (int(part) for part in imported.split(","))
        except ValueError:
            pass
        else:
            notice_parts.append(
                "ورود داده انجام شد: "
                f"{_fa_digits(inserted)} آیتم جدید، "
                f"{_fa_digits(updated)} به‌روزرسانی، "
                f"{_fa_digits(unchanged)} بدون تغییر. "
                "کارهای نمایه‌سازی در صف قرار گرفتند."
            )
    fields = list_fields(conn, collection.id)
    counts = job_counts(conn, collection.id)
    jobs = recent_jobs(conn, collection_id=collection.id)
    return _render_collection_detail(
        user,
        collection,
        fields,
        counts,
        jobs,
        notice=" ".join(notice_parts) or None,
    )


@router.post(
    "/dashboard/collections/{collection_id}/fields",
    response_class=HTMLResponse,
    response_model=None,
    include_in_schema=False,
)
async def update_collection_fields_page(
    collection_id: UUID,
    request: Request,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> HTMLResponse | RedirectResponse:
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse(
            f"/login?next={quote(request.url.path)}", status_code=303
        )
    if not user.can("manage_collections"):
        return forbidden_page()
    collection = get_collection(conn, user.workspace_id, collection_id)
    if collection is None:
        return _render_not_found("کالکشن پیدا نشد.")
    fields = list_fields(conn, collection_id)
    form = await _form(request)
    updates: list[FieldUpdate] = []
    try:
        try:
            count = int(_value(form, "field_count") or "0")
        except ValueError as exc:
            raise ValueError("نگاشت فیلدها نامعتبر است.") from exc
        if count != len(fields):
            raise ValueError(
                "نگاشت فیلدها با وضعیت فعلی هم‌خوان نیست؛ دوباره تلاش کنید."
            )
        known = {field.name for field in fields}
        for index in range(count):
            name = _value(form, f"fname_{index}")
            if name not in known:
                raise ValueError("فیلد ناشناخته در نگاشت.")
            field_type = _value(form, f"ftype_{index}")
            if field_type not in FIELD_TYPES:
                raise ValueError("نوع فیلد نامعتبر است.")
            updates.append(
                FieldUpdate(
                    name=name,
                    field_type=field_type,  # type: ignore[arg-type]
                    searchable=f"searchable_{index}" in form,
                    filterable=f"filterable_{index}" in form,
                    returned=f"returned_{index}" in form,
                    restricted=f"restricted_{index}" in form,
                )
            )
        update_fields(conn, collection_id, updates)
    except ValueError as exc:
        return _render_collection_detail(
            user,
            collection,
            fields,
            job_counts(conn, collection_id),
            recent_jobs(conn, collection_id=collection_id),
            error=str(exc),
            status_code=400,
        )
    logger.info(
        "dashboard fields updated collection_id=%s user_id=%s fields=%s",
        collection_id,
        user.id,
        len(updates),
    )
    response = RedirectResponse(
        f"/dashboard/collections/{collection_id}?fields_saved=1", status_code=303
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post(
    "/dashboard/collections/{collection_id}/uploads",
    response_class=HTMLResponse,
    response_model=None,
    include_in_schema=False,
)
async def upload_collection_file(
    collection_id: UUID,
    request: Request,
    file: Annotated[UploadFile, File()],
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> HTMLResponse | RedirectResponse:
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse(
            f"/login?next={quote(request.url.path)}", status_code=303
        )
    if not user.can("manage_collections"):
        return forbidden_page()
    collection = get_collection(conn, user.workspace_id, collection_id)
    if collection is None:
        return _render_not_found("کالکشن پیدا نشد.")

    def detail(**kwargs: Any) -> HTMLResponse:
        return _render_collection_detail(
            user,
            collection,
            list_fields(conn, collection_id),
            job_counts(conn, collection_id),
            recent_jobs(conn, collection_id=collection_id),
            **kwargs,
        )

    filename = Path(file.filename or "").name
    suffix = Path(filename).suffix.lower()
    if suffix not in (".csv", ".xlsx"):
        return detail(error="فقط فایل‌های CSV یا XLSX پذیرفته می‌شوند.", status_code=400)
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        return detail(error="حجم فایل بیش از ۲۰ مگابایت است.", status_code=413)
    IMPORT_DIR.mkdir(parents=True, exist_ok=True)
    upload_id = uuid4().hex
    path = IMPORT_DIR / f"{upload_id}{suffix}"
    path.write_bytes(data)
    try:
        headers, rows = read_table(path)
    except Exception:  # noqa: BLE001 - malformed uploads must become a form error
        path.unlink(missing_ok=True)
        logger.warning(
            "dashboard upload unreadable collection_id=%s user_id=%s",
            collection_id,
            user.id,
        )
        return detail(
            error="خواندن فایل ممکن نشد؛ ساختار CSV/XLSX را بررسی کنید.",
            status_code=400,
        )
    preview = ImportPreview(
        upload_id=upload_id,
        filename=filename,
        headers=tuple(headers),
        row_count=len(rows),
    )
    return detail(preview=preview)


@router.post(
    "/dashboard/collections/{collection_id}/import",
    response_class=HTMLResponse,
    response_model=None,
    include_in_schema=False,
)
async def import_collection_file(
    collection_id: UUID,
    request: Request,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> HTMLResponse | RedirectResponse:
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse(
            f"/login?next={quote(request.url.path)}", status_code=303
        )
    if not user.can("manage_collections"):
        return forbidden_page()
    collection = get_collection(conn, user.workspace_id, collection_id)
    if collection is None:
        return _render_not_found("کالکشن پیدا نشد.")

    def detail(error: str, status_code: int = 400) -> HTMLResponse:
        return _render_collection_detail(
            user,
            collection,
            list_fields(conn, collection_id),
            job_counts(conn, collection_id),
            recent_jobs(conn, collection_id=collection_id),
            error=error,
            status_code=status_code,
        )

    form = await _form(request)
    upload_id = _value(form, "upload_id").strip()
    if not re.fullmatch(r"[0-9a-f]{32}", upload_id):
        return detail("شناسه فایل بارگذاری نامعتبر است؛ دوباره فایل را بارگذاری کنید.")
    files = sorted(IMPORT_DIR.glob(f"{upload_id}.*")) if IMPORT_DIR.exists() else []
    if len(files) != 1:
        return detail("فایل بارگذاری پیدا نشد؛ دوباره فایل را بارگذاری کنید.")
    path = files[0]
    try:
        headers, _ = read_table(path)
        external_id = _value(form, "external_id")
        if external_id not in headers:
            raise ValueError("ستون شناسه بیرونی را از میان ستون‌های فایل انتخاب کنید.")
        columns: dict[str, dict[str, Any]] = {}
        for index, header in enumerate(headers):
            if f"include_{index}" not in form:
                continue
            field_name = _value(form, f"field_{index}").strip() or header
            field_type = _value(form, f"ftype_{index}") or "text"
            if field_type not in FIELD_TYPES:
                raise ValueError("نوع فیلد نامعتبر است.")
            columns[header] = {
                "name": field_name,
                "type": field_type,
                "searchable": f"searchable_{index}" in form,
                "filterable": f"filterable_{index}" in form,
                "returned": f"returned_{index}" in form,
                "restricted": f"restricted_{index}" in form,
            }
        if not columns:
            raise ValueError("حداقل یک ستون را برای ورود داده علامت بزنید.")
        mapping = ColumnMapping.model_validate(
            {"external_id": external_id, "columns": columns}
        )
        result = import_table(conn, collection_id, path, mapping)
    except (ValueError, ValidationError) as exc:
        path.unlink(missing_ok=True)
        return detail(f"ورود داده انجام نشد: {exc}")
    except Exception:
        path.unlink(missing_ok=True)
        logger.exception(
            "dashboard import failed collection_id=%s user_id=%s",
            collection_id,
            user.id,
        )
        return detail("ورود داده با خطا مواجه شد.", status_code=500)
    path.unlink(missing_ok=True)
    logger.info(
        "dashboard import collection_id=%s user_id=%s inserted=%s updated=%s"
        " unchanged=%s",
        collection_id,
        user.id,
        result.inserted,
        result.updated,
        result.unchanged,
    )
    response = RedirectResponse(
        f"/dashboard/collections/{collection_id}"
        f"?imported={result.inserted},{result.updated},{result.unchanged}",
        status_code=303,
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get(
    "/dashboard/jobs",
    response_class=HTMLResponse,
    response_model=None,
    include_in_schema=False,
)
def jobs_page(
    request: Request,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> HTMLResponse | RedirectResponse:
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse(
            f"/login?next={quote(request.url.path)}", status_code=303
        )
    if not user.can("view_collections"):
        return forbidden_page()
    counts_rows = conn.execute(
        "SELECT status, count(*) FROM jobs WHERE workspace_id = %s GROUP BY status",
        (user.workspace_id,),
    ).fetchall()
    counts = {"queued": 0, "running": 0, "done": 0, "failed": 0}
    for status, count in counts_rows:
        counts[status] = count
    jobs = recent_jobs(conn, workspace_id=user.workspace_id, limit=50)
    body = (
        _header(user, "وضعیت کارها", f"فضای کاری: {esc(user.workspace_name)}")
        + f'<div class="card"><h2>خلاصه وضعیت</h2><p>{_job_badges(counts)}</p>'
        f"{_jobs_table(jobs, show_collection=True)}</div>"
    )
    return HTMLResponse(
        page_shell("وضعیت کارها", body),
        headers={"Cache-Control": "no-store"},
    )


def _provider_state(
    rows: list[ProviderSettings], order: str | None = None
) -> ProviderFormState:
    by_kind = {row.kind: row for row in rows}
    cloud = by_kind.get("cloud")
    local = by_kind.get("local")
    if order is None:
        order = "local_first" if rows and rows[0].kind == "local" else "cloud_first"
    return ProviderFormState(
        order=order,
        cloud_enabled=cloud.enabled if cloud else False,
        cloud_base_url=cloud.base_url if cloud else DEFAULT_BASE_URLS["cloud"],
        cloud_model=cloud.model if cloud else "",
        cloud_has_key=bool(cloud and cloud.has_api_key),
        local_enabled=local.enabled if local else False,
        local_base_url=local.base_url if local else DEFAULT_BASE_URLS["local"],
        local_model=local.model if local else "",
        local_has_key=bool(local and local.has_api_key),
    )


def _provider_key_section(
    kind: str,
    label: str,
    help_text: str,
    enabled: bool,
    base_url: str,
    model: str,
    has_key: bool,
    base_placeholder: str,
    model_placeholder: str,
) -> str:
    key_note = (
        "کلید ذخیره شده است (رمزنگاری‌شده)؛ برای تغییر، کلید تازه وارد کنید."
        " کلید ذخیره‌شده هرگز نمایش داده نمی‌شود."
        if has_key
        else "کلید API ثبت نشده است."
    )
    clear = (
        '<label class="check"><input type="checkbox"'
        f' name="{kind}_clear_key"> پاک کردن کلید ذخیره‌شده</label>'
        if has_key
        else ""
    )
    checked = " checked" if enabled else ""
    return f"""<div class="card section">
  <h2>{esc(label)}</h2>
  <p class="small">{esc(help_text)}</p>
  <label class="check"><input type="checkbox" name="{kind}_enabled"{checked}>
    فعال باشد</label>
  <label for="{kind}_base_url">نشانی سرویس (base_url)</label>
  <input id="{kind}_base_url" name="{kind}_base_url" dir="ltr"
    value="{esc(base_url)}" placeholder="{esc(base_placeholder)}">
  <label for="{kind}_model">نام مدل</label>
  <input id="{kind}_model" name="{kind}_model" dir="ltr"
    value="{esc(model)}" placeholder="{esc(model_placeholder)}">
  <label for="{kind}_api_key">کلید API</label>
  <input id="{kind}_api_key" name="{kind}_api_key" type="password" dir="ltr"
    autocomplete="new-password" value="">
  <p class="small">{esc(key_note)}</p>
  {clear}
</div>"""


def render_providers_page(
    user: DashboardUser,
    state: ProviderFormState,
    *,
    configured: bool,
    encryption_configured: bool,
    notice: str | None = None,
    error: str | None = None,
) -> str:
    order_options = "".join(
        f'<option value="{key}"{" selected" if key == state.order else ""}>'
        f"{esc(label)}</option>"
        for key, label in PROVIDER_ORDER_OPTIONS_FA.items()
    )
    source_note = (
        "تنظیمات ذخیره‌شده این فضای کاری برای پاسخ‌های تولیدی استفاده می‌شود."
        if configured
        else "تنظیمات این فضای کاری هنوز ذخیره نشده است؛ تنظیمات محیطی "
        "(BEHYAAB_CLOUD_LLM_* و BEHYAAB_LOCAL_LLM_*) استفاده می‌شود."
    )
    encryption_note = (
        '<div class="error">برای ذخیره کلید API، متغیر محیطی '
        "BEHYAAB_PROVIDER_ENCRYPTION_KEY را روی سرور تنظیم کنید.</div>"
        if not encryption_configured
        else ""
    )
    cloud = _provider_key_section(
        "cloud",
        "مدل ابری (OpenAI-compatible)",
        "اگر فعال باشد، پرسش کاربر و متن منابع بازیابی‌شده برای تولید پاسخ به"
        " سرویس ابری ارسال می‌شود. برای جلوگیری از ارسال داده به ابر، آن را"
        " غیرفعال کنید.",
        state.cloud_enabled,
        state.cloud_base_url,
        state.cloud_model,
        state.cloud_has_key,
        "https://api.openai.com/v1",
        "gpt-4o-mini",
    )
    local = _provider_key_section(
        "local",
        "مدل محلی (Ollama / llama.cpp)",
        "مدل محلی از پروتکل OpenAI-compatible روی نشانی محلی استفاده می‌کند؛"
        " مثلاً Ollama روی http://localhost:11434/v1.",
        state.local_enabled,
        state.local_base_url,
        state.local_model,
        state.local_has_key,
        "http://localhost:11434/v1",
        "qwen2.5:1.5b",
    )
    body = (
        _header(user, "مدل‌های زبانی", f"فضای کاری: {esc(user.workspace_name)}")
        + _banners(notice=notice, error=error)
        + encryption_note
        + f'<p class="small">{esc(source_note)}</p>'
        + f"""<form method="post" action="/dashboard/providers">
<div class="card section">
  <h2>ترتیب جایگزینی</h2>
  <label for="order">اگر مدل اول در دسترس نباشد یا خطا بدهد، مدل بعدی امتحان
    می‌شود و در نهایت نتایج جست‌وجو بدون پاسخ تولیدی نمایش داده می‌شوند.</label>
  <select id="order" name="order">{order_options}</select>
</div>
{cloud}
{local}
<button type="submit">ذخیره تنظیمات مدل‌ها</button>
</form>"""
    )
    return page_shell("مدل‌های زبانی", body)


def _submitted_provider_state(
    form: dict[str, list[str]], rows: list[ProviderSettings]
) -> ProviderFormState:
    order = _value(form, "order")
    if order not in PROVIDER_ORDER_MAP:
        order = "cloud_first"
    existing = {row.kind: row for row in rows}
    return ProviderFormState(
        order=order,
        cloud_enabled="cloud_enabled" in form,
        cloud_base_url=_value(form, "cloud_base_url").strip(),
        cloud_model=_value(form, "cloud_model").strip(),
        cloud_has_key=bool(existing.get("cloud") and existing["cloud"].has_api_key),
        local_enabled="local_enabled" in form,
        local_base_url=_value(form, "local_base_url").strip(),
        local_model=_value(form, "local_model").strip(),
        local_has_key=bool(existing.get("local") and existing["local"].has_api_key),
    )


def _provider_input(
    form: dict[str, list[str]], kind: str, existing: ProviderSettings | None
) -> ProviderInput:
    raw_key = _value(form, f"{kind}_api_key").strip()
    if raw_key:
        api_key: str | None = raw_key
    elif f"{kind}_clear_key" in form:
        api_key = ""
    else:
        api_key = None
    return ProviderInput(
        enabled=f"{kind}_enabled" in form,
        base_url=_value(form, f"{kind}_base_url"),
        model=_value(form, f"{kind}_model"),
        timeout_seconds=(
            existing.timeout_seconds if existing is not None else DEFAULT_TIMEOUTS[kind]
        ),
        api_key=api_key,
    )


@router.get(
    "/dashboard/providers",
    response_class=HTMLResponse,
    response_model=None,
    include_in_schema=False,
)
def providers_page(
    request: Request,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> HTMLResponse | RedirectResponse:
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse(
            f"/login?next={quote(request.url.path)}", status_code=303
        )
    if not user.can("manage_providers"):
        return forbidden_page()
    rows = load_provider_settings(conn, user.workspace_id)
    saved = request.query_params.get("saved") == "1"
    return HTMLResponse(
        render_providers_page(
            user,
            _provider_state(rows),
            configured=bool(rows),
            encryption_configured=encryption_key_configured(),
            notice="تنظیمات مدل‌ها ذخیره شد." if saved else None,
        ),
        headers={"Cache-Control": "no-store"},
    )


@router.post(
    "/dashboard/providers",
    response_class=HTMLResponse,
    response_model=None,
    include_in_schema=False,
)
async def save_providers_page(
    request: Request,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> HTMLResponse | RedirectResponse:
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse(
            f"/login?next={quote(request.url.path)}", status_code=303
        )
    if not user.can("manage_providers"):
        return forbidden_page()
    rows = load_provider_settings(conn, user.workspace_id)
    existing = {row.kind: row for row in rows}
    form = await _form(request)
    order_key = _value(form, "order")
    state = _submitted_provider_state(form, rows)
    if order_key not in PROVIDER_ORDER_MAP:
        error = "ترتیب جایگزینی نامعتبر است."
    else:
        inputs = {
            kind: _provider_input(form, kind, existing.get(kind))
            for kind in ("cloud", "local")
        }
        try:
            save_provider_settings(
                conn,
                user.workspace_id,
                inputs,
                PROVIDER_ORDER_MAP[order_key],
            )
        except ProviderConfigError as exc:
            error = str(exc)
        else:
            logger.info(
                "dashboard providers updated workspace_id=%s user_id=%s"
                " order=%s cloud_enabled=%s local_enabled=%s",
                user.workspace_id,
                user.id,
                order_key,
                inputs["cloud"].enabled,
                inputs["local"].enabled,
            )
            response = RedirectResponse("/dashboard/providers?saved=1", status_code=303)
            response.headers["Cache-Control"] = "no-store"
            return response
    return HTMLResponse(
        render_providers_page(
            user,
            state,
            configured=bool(rows),
            encryption_configured=encryption_key_configured(),
            error=error,
        ),
        status_code=400,
        headers={"Cache-Control": "no-store"},
    )


PLAYGROUND_MODES_FA = {
    "search": "جست‌وجو",
    "chat": "پرسش و پاسخ استناددار",
}
PLAYGROUND_STATUS_FA = {
    "ok": "پاسخ استناددار",
    "i_dont_know": "پاسخی پیدا نشد",
    "results_only": "فقط نتایج",
}


def _field_value(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _fields_html(fields: dict[str, Any]) -> str:
    if not fields:
        return "—"
    return " · ".join(
        f'<span class="mono">{esc(key)}</span>: {esc(_field_value(value))}'
        for key, value in sorted(fields.items())
    )


def _search_results_html(results: list[Any]) -> str:
    if not results:
        return (
            '<div class="card section"><h2>نتایج جست‌وجو</h2>'
            '<p class="small">نتیجه‌ای پیدا نشد.</p></div>'
        )
    rows = "".join(
        "<tr>"
        f"<td>{_fa_digits(index)}</td>"
        f'<td><span class="mono">{esc(result.external_id)}</span></td>'
        f"<td>{_fields_html(result.fields)}</td>"
        f'<td class="mono">{esc(f"{result.score:.4f}")}</td>'
        "</tr>"
        for index, result in enumerate(results, start=1)
    )
    return (
        '<div class="card section"><h2>نتایج جست‌وجو</h2>'
        f'<p class="small">{_fa_digits(len(results))} نتیجه</p>'
        '<table class="dash"><thead><tr><th>#</th><th>شناسه بیرونی</th>'
        "<th>فیلدها</th><th>امتیاز</th></tr></thead>"
        f"<tbody>{rows}</tbody></table></div>"
    )


def _answer_html(answer: AnswerPayload, *, rewritten_query: str | None) -> str:
    cited_ids = {citation.id for citation in answer.citations}
    rows = "".join(
        "<tr>"
        f"<td>[{_fa_digits(source.index)}]</td>"
        f'<td><span class="mono">{esc(source.external_id)}</span></td>'
        f"<td>{_fields_html(source.fields)}</td>"
        f"<td>{'✓' if source.id in cited_ids else '—'}</td>"
        "</tr>"
        for source in answer.sources
    )
    sources = (
        '<table class="dash"><thead><tr><th>منبع</th><th>شناسه بیرونی</th>'
        "<th>فیلدها</th><th>استناد</th></tr></thead>"
        f"<tbody>{rows}</tbody></table>"
        if rows
        else '<p class="small">منبعی برای این پرسش پیدا نشد.</p>'
    )
    rewritten = (
        f'<p class="small">پرسش بازنویسی‌شده: {esc(rewritten_query)}</p>'
        if rewritten_query
        else ""
    )
    status = PLAYGROUND_STATUS_FA.get(answer.status, answer.status)
    return (
        '<div class="card section">'
        f"<h2>{esc(status)}</h2>"
        f'<p class="small">تولیدکننده: {esc(answer.provider)}</p>'
        f"{rewritten}"
        '<p style="white-space: pre-wrap; font-size: 14px; color: var(--text)">'
        f"{esc(answer.answer)}</p></div>"
        f'<div class="card section"><h2>منابع</h2>{sources}</div>'
    )


def render_playground_page(
    user: DashboardUser,
    collections: list[CollectionRow],
    *,
    collection_id: str = "",
    query: str = "",
    mode: str = "search",
    conversation_id: str | None = None,
    error: str | None = None,
    results: list[Any] | None = None,
    answer: AnswerPayload | None = None,
    rewritten_query: str | None = None,
) -> str:
    if not collections:
        form = (
            '<p class="small">هنوز کالکشنی وجود ندارد. '
            '<a href="/dashboard/collections">ابتدا کالکشن بسازید و داده وارد کنید</a>.</p>'
        )
    else:
        selected_collection = collection_id or str(collections[0].info.id)
        options = "".join(
            f'<option value="{row.info.id}"'
            f"{' selected' if str(row.info.id) == selected_collection else ''}>"
            f"{esc(row.info.name)}</option>"
            for row in collections
        )
        mode_options = "".join(
            f'<option value="{key}"{" selected" if key == mode else ""}>'
            f"{esc(label)}</option>"
            for key, label in PLAYGROUND_MODES_FA.items()
        )
        hidden = (
            '<input type="hidden" name="conversation_id"'
            f' value="{esc(conversation_id)}">'
            if conversation_id
            else ""
        )
        form = f"""<form method="post" action="/dashboard/playground">
  {hidden}
  <label for="collection_id">کالکشن</label>
  <select id="collection_id" name="collection_id">{options}</select>
  <label for="mode">حالت</label>
  <select id="mode" name="mode">{mode_options}</select>
  <label for="query">پرسش</label>
  <input id="query" name="query" maxlength="2000" required value="{esc(query)}"
    placeholder="مثلاً رگولاتور پنج ولت">
  <button type="submit">اجرا</button>
  <p class="small">پاسخ‌ها با تنظیمات «مدل‌های زبانی» این فضای کاری تولید می‌شوند.
  فیلدهای محرمانه در نتایج و منابع نمایش داده نمی‌شوند.</p>
</form>"""
    body = (
        _header(
            user,
            "آزمایشگاه جست‌وجو و پرسش",
            f"فضای کاری: {esc(user.workspace_name)}",
        )
        + _banners(error=error)
        + f'<div class="card section"><h2>اجرای آزمایش</h2>{form}</div>'
    )
    if results is not None:
        body += _search_results_html(results)
    if answer is not None:
        body += _answer_html(answer, rewritten_query=rewritten_query)
    return page_shell("آزمایشگاه جست‌وجو و پرسش", body)


@router.get(
    "/dashboard/playground",
    response_class=HTMLResponse,
    response_model=None,
    include_in_schema=False,
)
def playground_page(
    request: Request,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> HTMLResponse | RedirectResponse:
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse(
            f"/login?next={quote(request.url.path)}", status_code=303
        )
    if not user.can("view_collections"):
        return forbidden_page()
    return HTMLResponse(
        render_playground_page(user, list_collections(conn, user.workspace_id)),
        headers={"Cache-Control": "no-store"},
    )


@router.post(
    "/dashboard/playground",
    response_class=HTMLResponse,
    response_model=None,
    include_in_schema=False,
)
async def playground_submit(
    request: Request,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> HTMLResponse | RedirectResponse:
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse(
            f"/login?next={quote(request.url.path)}", status_code=303
        )
    if not user.can("view_collections"):
        return forbidden_page()
    form = await _form(request)
    collections = list_collections(conn, user.workspace_id)
    collection_raw = _value(form, "collection_id").strip()
    query = _value(form, "query").strip()
    mode = _value(form, "mode").strip() or "search"
    conversation_raw = _value(form, "conversation_id").strip()

    def page(**kwargs: Any) -> HTMLResponse:
        status_code = kwargs.pop("status_code", 200)
        return HTMLResponse(
            render_playground_page(
                user,
                collections,
                collection_id=collection_raw,
                query=query,
                mode=mode,
                **kwargs,
            ),
            status_code=status_code,
            headers={"Cache-Control": "no-store"},
        )

    if mode not in PLAYGROUND_MODES_FA:
        return page(error="حالت اجرا نامعتبر است.", status_code=400)
    try:
        collection_uuid = UUID(collection_raw)
    except ValueError:
        return page(error="کالکشن انتخاب‌شده پیدا نشد.", status_code=400)
    collection = get_collection(conn, user.workspace_id, collection_uuid)
    if collection is None:
        return page(error="کالکشن انتخاب‌شده پیدا نشد.", status_code=400)
    if not query:
        return page(error="پرسش را وارد کنید.", status_code=400)
    if len(query) > 2000:
        return page(
            error="پرسش بیش از حد طولانی است (حداکثر ۲۰۰۰ نویسه).",
            status_code=400,
        )
    if mode == "search":
        results = execute_search(
            conn,
            collection.id,
            SearchRequest(query=query, limit=10, mode="hybrid"),
            lambda: get_embedder(request),
            allow_restricted=False,
            workspace_id=user.workspace_id,
        )
        logger.info(
            "dashboard playground search workspace_id=%s collection_id=%s"
            " user_id=%s results=%s",
            user.workspace_id,
            collection.id,
            user.id,
            len(results),
        )
        return page(results=results)

    try:
        check_spend_limits(conn, user.workspace_id)
    except SpendLimitExceeded as exc:
        logger.warning("dashboard playground answer blocked by spend limit: %s", exc)
        return page(
            error="سقف مصرف روزانه یا ماهانه این فضای کاری پر شده است.",
            status_code=429,
        )
    if conversation_raw:
        try:
            conversation_uuid = UUID(conversation_raw)
        except ValueError:
            return page(error="گفت‌وگوی انتخاب‌شده پیدا نشد.", status_code=400)
        conversation = get_conversation(
            conn, conversation_uuid, user.workspace_id, collection.id
        )
        if conversation is None:
            return page(error="گفت‌وگوی انتخاب‌شده پیدا نشد.", status_code=400)
        conversation_id = conversation.id
    else:
        conversation_id = create_conversation(conn, user.workspace_id, collection.id)
    # Dashboard answers never see or send restricted fields to a model.
    history = load_history(conn, conversation_id, allow_restricted=False)
    follow_up = rewrite_follow_up(
        query, [(message.role, message.content) for message in history]
    )
    search_query = follow_up.rewritten_query if follow_up.is_follow_up else query
    rewritten_query = follow_up.rewritten_query if follow_up.is_follow_up else None
    append_message(
        conn,
        conversation_id,
        "user",
        query,
        rewritten_query=rewritten_query,
        restricted=False,
    )
    results = execute_search(
        conn,
        collection.id,
        SearchRequest(query=search_query, limit=5, mode="hybrid"),
        lambda: get_embedder(request),
        allow_restricted=False,
        workspace_id=user.workspace_id,
    )
    sources = build_sources(results)
    messages = build_messages(query, sources, history=history)
    chain = get_fallback_generator(request, conn, user.workspace_id)

    def record_answer_usage(
        payload: AnswerPayload, outcome: Any, latency_ms: int
    ) -> None:
        usage = usage_from_outcome(outcome, messages, payload.answer, latency_ms)
        record_usage(
            conn,
            user.workspace_id,
            collection.id,
            usage,
            status=payload.status,
        )

    answer = generate_answer(
        query, sources, messages, chain, on_trace=record_answer_usage
    )
    append_message(
        conn,
        conversation_id,
        "assistant",
        answer.answer,
        restricted=False,
        citations=[citation.model_dump(mode="json") for citation in answer.citations],
    )
    logger.info(
        "dashboard playground answer workspace_id=%s collection_id=%s"
        " user_id=%s status=%s",
        user.workspace_id,
        collection.id,
        user.id,
        answer.status,
    )
    return page(
        answer=answer,
        rewritten_query=rewritten_query,
        conversation_id=str(conversation_id),
    )


CRAWLER_STATUS_FA = {"ok": "موفق", "failed": "ناموفق"}
CRAWLER_NOTICES_FA = {
    "created": "منبع خزنده ساخته شد و کراول اولیه در صف قرار می‌گیرد.",
    "ran": "کراول فوری در صف قرار گرفت.",
    "active": "یک کراول برای این منبع در حال اجرا یا در صف است.",
    "toggled": "وضعیت فعال بودن منبع تغییر کرد.",
    "deleted": "منبع خزنده حذف شد.",
}


def _crawler_sources_table(sources: list[CrawlSource], *, can_manage: bool) -> str:
    if not sources:
        return '<p class="small">هنوز منبع خزنده‌ای تعریف نشده است.</p>'
    rows = []
    for source in sources:
        status = CRAWLER_STATUS_FA.get(
            source.last_status or "", source.last_status or "—"
        )
        status_class = (
            "ok"
            if source.last_status == "ok"
            else ("bad" if source.last_status == "failed" else "")
        )
        actions = ""
        if can_manage:
            actions = f"""<form method="post" action="/dashboard/crawler/{source.id}/run" class="inline">
  <button type="submit" style="margin:0;padding:4px 9px;font-size:12px">اجرای فوری</button>
</form>
<form method="post" action="/dashboard/crawler/{source.id}/toggle" class="inline">
  <button type="submit" style="margin:0;padding:4px 9px;font-size:12px;background:#64748b">
    {"غیرفعال‌سازی" if source.enabled else "فعال‌سازی"}
  </button>
</form>
<form method="post" action="/dashboard/crawler/{source.id}/delete" class="inline">
  <button type="submit" style="margin:0;padding:4px 9px;font-size:12px;background:#b91c1c">حذف</button>
</form>"""
        rows.append(
            "<tr>"
            f"<td>{esc(source.collection_name)}</td>"
            f'<td><span class="mono" dir="ltr">{esc(source.start_url)}</span></td>'
            f"<td>{_fa_digits(source.schedule_minutes)} دقیقه</td>"
            f"<td>{'فعال' if source.enabled else 'غیرفعال'}</td>"
            f"<td>{_dt(source.next_run_at)}</td>"
            f"<td>{_dt(source.last_run_at)}</td>"
            f'<td class="{status_class}">{esc(status)}'
            + (
                f" · {_fa_digits(source.last_pages)} صفحه"
                if source.last_pages is not None
                else ""
            )
            + "</td>"
            f'<td class="small">{esc((source.last_error or "—")[:240])}</td>'
            f'<td class="row" style="gap:4px">{actions or "—"}</td>'
            "</tr>"
        )
    return (
        '<table class="dash"><thead><tr>'
        "<th>کالکشن</th><th>نشانی شروع</th><th>بازه</th><th>فعال</th>"
        "<th>اجرای بعدی</th><th>آخرین اجرا</th><th>وضعیت</th><th>خطا</th>"
        f"<th>عملیات</th></tr></thead><tbody>{''.join(rows)}</tbody></table>"
    )


def render_crawler_page(
    user: DashboardUser,
    collections: list[CollectionRow],
    sources: list[CrawlSource],
    *,
    notice: str | None = None,
    error: str | None = None,
) -> str:
    can_manage = user.can("manage_collections")
    form = ""
    if can_manage:
        if collections:
            options = "".join(
                f'<option value="{row.info.id}">{esc(row.info.name)}</option>'
                for row in collections
            )
            form = f"""<form method="post" action="/dashboard/crawler/sources" class="row">
  <div style="flex:1;min-width:170px">
    <label for="collection_id">کالکشن</label>
    <select id="collection_id" name="collection_id">{options}</select>
  </div>
  <div style="flex:2;min-width:230px">
    <label for="start_url">نشانی شروع سایت</label>
    <input id="start_url" name="start_url" type="url" required
      placeholder="https://example.com" dir="ltr">
  </div>
  <div style="flex:0 0 150px">
    <label for="schedule_minutes">بازهٔ همگام‌سازی (دقیقه)</label>
    <input id="schedule_minutes" name="schedule_minutes" type="number"
      min="1" max="10080" value="60" required>
  </div>
  <button type="submit" style="margin-top:28px">افزودن منبع</button>
</form>
<p class="small">فیلدهای <span class="mono">url</span>، <span class="mono">title</span> و
<span class="mono">content</span> به‌طور خودکار در کالکشن ساخته می‌شوند. نشانی‌های
غیرعمومی (localhost، شبکه‌های داخلی و لینک‌های محلی) مسدود هستند.</p>"""
        else:
            form = (
                '<p class="small">ابتدا یک <a href="/dashboard/collections">کالکشن</a> '
                "بسازید.</p>"
            )
    body = (
        _header(
            user,
            "خزنده وب",
            f"فضای کاری: {esc(user.workspace_name)}",
        )
        + _banners(notice=notice, error=error)
        + f'<div class="card section"><h2>افزودن منبع خزنده</h2>{form}</div>'
        + '<div class="card section"><h2>منابع خزنده</h2>'
        + _crawler_sources_table(sources, can_manage=can_manage)
        + '<p class="small">کراول‌ها از sitemap (یا robots.txt) استفاده می‌کنند و در نبود '
        "آن پیوندهای داخلی همان میزبان را دنبال می‌کنند. تغییر نکردن صفحه باعث "
        "نمایه‌سازی دوباره نمی‌شود.</p></div>"
    )
    return page_shell("خزنده وب", body)


@router.get(
    "/dashboard/crawler",
    response_class=HTMLResponse,
    response_model=None,
    include_in_schema=False,
)
def crawler_page(
    request: Request,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> HTMLResponse | RedirectResponse:
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse(
            f"/login?next={quote(request.url.path)}", status_code=303
        )
    if not user.can("view_collections"):
        return forbidden_page()
    notice_keys = [
        key for key in CRAWLER_NOTICES_FA if request.query_params.get(key) == "1"
    ]
    return HTMLResponse(
        render_crawler_page(
            user,
            list_collections(conn, user.workspace_id),
            list_crawl_sources(conn, user.workspace_id),
            notice=CRAWLER_NOTICES_FA[notice_keys[0]] if notice_keys else None,
        ),
        headers={"Cache-Control": "no-store"},
    )


@router.post(
    "/dashboard/crawler/sources",
    response_class=HTMLResponse,
    response_model=None,
    include_in_schema=False,
)
async def create_crawler_source_page(
    request: Request,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> HTMLResponse | RedirectResponse:
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse(
            f"/login?next={quote(request.url.path)}", status_code=303
        )
    if not user.can("manage_collections"):
        return forbidden_page()
    form = await _form(request)
    collection_raw = _value(form, "collection_id").strip()
    start_url = _value(form, "start_url").strip()
    schedule_raw = _value(form, "schedule_minutes").strip()

    def page(error: str) -> HTMLResponse:
        return HTMLResponse(
            render_crawler_page(
                user,
                list_collections(conn, user.workspace_id),
                list_crawl_sources(conn, user.workspace_id),
                error=error,
            ),
            status_code=400,
            headers={"Cache-Control": "no-store"},
        )

    try:
        collection_id = UUID(collection_raw)
    except ValueError:
        return page("کالکشن انتخاب‌شده پیدا نشد.")
    try:
        schedule_minutes = int(schedule_raw)
    except ValueError:
        return page("بازهٔ همگام‌سازی باید یک عدد صحیح بین ۱ تا ۱۰۰۸۰ دقیقه باشد.")
    try:
        create_crawl_source(
            conn, user.workspace_id, collection_id, start_url, schedule_minutes
        )
    except LookupError:
        return _render_not_found("کالکشن انتخاب‌شده پیدا نشد.")
    except CrawlError:
        return page(
            "نشانی سایت باید یک نشانی عمومی http یا https باشد؛ "
            "نشانی‌های محلی و شبکهٔ داخلی مجاز نیستند."
        )
    except ValueError as exc:
        return page(str(exc))
    logger.info(
        "crawler source created workspace_id=%s collection_id=%s user_id=%s",
        user.workspace_id,
        collection_id,
        user.id,
    )
    return RedirectResponse("/dashboard/crawler?created=1", status_code=303)


@router.post(
    "/dashboard/crawler/{source_id}/run",
    response_class=HTMLResponse,
    response_model=None,
    include_in_schema=False,
)
def run_crawler_source_page(
    source_id: UUID,
    request: Request,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> HTMLResponse | RedirectResponse:
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse(
            f"/login?next={quote(request.url.path)}", status_code=303
        )
    if not user.can("manage_collections"):
        return forbidden_page()
    try:
        queued = enqueue_crawl_source_now(conn, user.workspace_id, source_id)
    except LookupError:
        return _render_not_found("منبع خزنده پیدا نشد.")
    return RedirectResponse(
        "/dashboard/crawler?ran=1" if queued else "/dashboard/crawler?active=1",
        status_code=303,
    )


@router.post(
    "/dashboard/crawler/{source_id}/toggle",
    response_class=HTMLResponse,
    response_model=None,
    include_in_schema=False,
)
def toggle_crawler_source_page(
    source_id: UUID,
    request: Request,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> HTMLResponse | RedirectResponse:
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse(
            f"/login?next={quote(request.url.path)}", status_code=303
        )
    if not user.can("manage_collections"):
        return forbidden_page()
    if toggle_crawl_source(conn, user.workspace_id, source_id) is None:
        return _render_not_found("منبع خزنده پیدا نشد.")
    return RedirectResponse("/dashboard/crawler?toggled=1", status_code=303)


@router.post(
    "/dashboard/crawler/{source_id}/delete",
    response_class=HTMLResponse,
    response_model=None,
    include_in_schema=False,
)
def delete_crawler_source_page(
    source_id: UUID,
    request: Request,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> HTMLResponse | RedirectResponse:
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse(
            f"/login?next={quote(request.url.path)}", status_code=303
        )
    if not user.can("manage_collections"):
        return forbidden_page()
    if not delete_crawl_source(conn, user.workspace_id, source_id):
        return _render_not_found("منبع خزنده پیدا نشد.")
    return RedirectResponse("/dashboard/crawler?deleted=1", status_code=303)
