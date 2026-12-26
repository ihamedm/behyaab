"""Dashboard collections, field mapping, imports and job status (P6.2)."""

from __future__ import annotations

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

from behyaab.auth import (
    COOKIE_NAME,
    DashboardUser,
    esc,
    forbidden_page,
    page_shell,
    resolve_session,
)
from behyaab.db import get_db
from behyaab.importer import ColumnMapping, FieldType, import_table, read_table
from behyaab.jobs import enqueue_item_job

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
      <a href="/dashboard/jobs">کارها</a>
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
        kind = "نمایه‌سازی آیتم" if job.kind == "index_item" else job.kind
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
