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
    get_verifier,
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
from behyaab.events import (
    ANALYTICS_WINDOW_DAYS,
    ClickCount,
    QueryCount,
    RatingRow,
    RatingSummary,
    rating_summary,
    recent_ratings,
    top_clicks,
    top_queries,
    zero_result_queries,
)
from behyaab.i18n import digits, resolve_lang, tr
from behyaab.importer import ColumnMapping, FieldType, import_table, read_table
from behyaab.jobs import enqueue_item_job
from behyaab.metrics import (
    CollectionFreshness,
    LatencyStats,
    UsageSummary,
    answer_latency,
    collection_freshness,
    search_latency,
    usage_summary,
)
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
FIELD_TYPE_LABELS_EN = {
    "text": "Text",
    "code": "Code",
    "number": "Number",
    "boolean": "Boolean",
    "date": "Date",
}
JOB_STATUS_LABELS_FA = {
    "queued": "در صف",
    "running": "در حال اجرا",
    "done": "انجام‌شده",
    "failed": "ناموفق",
}
JOB_STATUS_LABELS_EN = {
    "queued": "Queued",
    "running": "Running",
    "done": "Done",
    "failed": "Failed",
}

FLAG_COLUMNS = ("searchable", "filterable", "returned", "restricted")
FLAG_LABELS_FA = {
    "searchable": "قابل جست‌وجو",
    "filterable": "قابل فیلتر",
    "returned": "در نتایج",
    "restricted": "محرمانه",
}
FLAG_LABELS_EN = {
    "searchable": "Searchable",
    "filterable": "Filterable",
    "returned": "Returned",
    "restricted": "Restricted",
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
PROVIDER_ORDER_OPTIONS_EN = {
    "cloud_first": "Cloud first, then local",
    "local_first": "Local first, then cloud",
}
PROVIDER_ORDER_MAP = {
    "cloud_first": ("cloud", "local"),
    "local_first": ("local", "cloud"),
}


def _fa_digits(value: object) -> str:
    return digits("fa", value)


def _dt(value: datetime | None, lang: str = "fa") -> str:
    if value is None:
        return "—"
    return digits(lang, value.strftime("%Y-%m-%d %H:%M"))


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


def create_collection(
    conn: psycopg.Connection, workspace_id: UUID, name: str, lang: str = "fa"
) -> UUID:
    cleaned = name.strip()
    if not cleaned or len(cleaned) > 200:
        raise ValueError(
            tr(
                lang,
                "نام کالکشن باید بین ۱ تا ۲۰۰ نویسه باشد.",
                "Collection name must be between 1 and 200 characters.",
            )
        )
    try:
        row = conn.execute(
            "INSERT INTO collections (workspace_id, name) VALUES (%s, %s) RETURNING id",
            (workspace_id, cleaned),
        ).fetchone()
    except psycopg.errors.UniqueViolation as exc:
        raise ValueError(
            tr(
                lang,
                "کالکشنی با این نام در این فضای کاری وجود دارد.",
                "A collection with this name already exists in this workspace.",
            )
        ) from exc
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


def _header(
    user: DashboardUser,
    title: str,
    meta_html: str = "",
    lang: str = "fa",
) -> str:
    meta = f'<div class="meta">{meta_html}</div>' if meta_html else ""
    return f"""<header>
  <div>
    <h1>{esc(title)}</h1>
    {meta}
    <div class="meta">
      <a href="/dashboard">{tr(lang, "داشبورد", "Dashboard")}</a> ·
      <a href="/dashboard/collections">{tr(lang, "کالکشن‌ها", "Collections")}</a> ·
      <a href="/dashboard/jobs">{tr(lang, "کارها", "Jobs")}</a>{
        f' · <a href="/dashboard/analytics">{tr(lang, "آمار", "Analytics")}</a>'
        if user.can("view_usage")
        else ""
    }{
        f' · <a href="/dashboard/playground">{tr(lang, "آزمایشگاه", "Playground")}</a>'
        if user.can("view_collections")
        else ""
    }{
        f' · <a href="/dashboard/crawler">{tr(lang, "خزنده وب", "Crawler")}</a>'
        if user.can("view_collections")
        else ""
    }{
        f' · <a href="/dashboard/providers">{tr(lang, "مدل‌های زبانی", "Models")}</a>'
        if user.can("manage_providers")
        else ""
    }
    </div>
  </div>
  <form method="post" action="/logout">
    <button class="logout" type="submit">{tr(lang, "خروج", "Sign out")}</button>
  </form>
</header>"""


def _banners(*, notice: str | None = None, error: str | None = None) -> str:
    parts = []
    if notice:
        parts.append(f'<div class="success" role="status">{esc(notice)}</div>')
    if error:
        parts.append(f'<div class="error" role="alert">{esc(error)}</div>')
    return "".join(parts)


def _render_not_found(
    message: str,
    lang: str = "fa",
    next_path: str = "/dashboard/collections",
) -> HTMLResponse:
    title = tr(lang, "یافت نشد", "Not found")
    body = f"""<div class="card">
<h1>{esc(title)}</h1>
<p>{esc(message)}</p>
<p><a href="/dashboard/collections">{tr(lang, "بازگشت به کالکشن‌ها", "Back to collections")}</a></p>
</div>"""
    return HTMLResponse(
        page_shell(title, body, lang=lang, next_path=next_path), status_code=404
    )


def _job_badges(counts: dict[str, int], lang: str = "fa") -> str:
    parts = []
    for key, label_fa in JOB_STATUS_LABELS_FA.items():
        value = counts.get(key, 0)
        if value:
            label = tr(lang, label_fa, JOB_STATUS_LABELS_EN[key])
            parts.append(
                f'<span class="badge">{esc(label)}: {digits(lang, value)}</span>'
            )
    return (
        "".join(parts)
        or f'<span class="small">{tr(lang, "بدون کار", "No jobs")}</span>'
    )


def _jobs_table(
    jobs: list[JobInfo], *, show_collection: bool = False, lang: str = "fa"
) -> str:
    if not jobs:
        return f'<p class="small">{tr(lang, "هنوز کاری ثبت نشده است.", "No jobs yet.")}</p>'
    header = (
        (f"<th>{tr(lang, 'کالکشن', 'Collection')}</th>" if show_collection else "")
        + f"<th>{tr(lang, 'وضعیت', 'Status')}</th>"
        + f"<th>{tr(lang, 'نوع', 'Type')}</th>"
        + f"<th>{tr(lang, 'تلاش', 'Attempts')}</th>"
        + f"<th>{tr(lang, 'خطا', 'Error')}</th>"
        + f"<th>{tr(lang, 'ساخته‌شده', 'Created')}</th>"
        + f"<th>{tr(lang, 'پایان', 'Finished')}</th>"
    )
    rows = []
    for job in jobs:
        status_class = (
            "ok" if job.status == "done" else ("bad" if job.status == "failed" else "")
        )
        status_label = tr(
            lang,
            JOB_STATUS_LABELS_FA.get(job.status, job.status),
            JOB_STATUS_LABELS_EN.get(job.status, job.status),
        )
        kind = {
            "index_item": tr(lang, "نمایه‌سازی آیتم", "Index item"),
            "crawl_source": tr(lang, "خزش سایت", "Website crawl"),
        }.get(job.kind, job.kind)
        collection_cell = f"<td>{esc(job.collection_name or '—')}</td>"
        error = esc((job.error or "—")[:240])
        rows.append(
            "<tr>"
            + (collection_cell if show_collection else "")
            + f'<td class="{status_class}">{esc(status_label)}</td>'
            f"<td>{esc(kind)}</td>"
            f"<td>{digits(lang, job.attempts)} / {digits(lang, job.max_attempts)}</td>"
            f"<td>{error}</td>"
            f"<td>{_dt(job.created_at, lang)}</td>"
            f"<td>{_dt(job.finished_at, lang)}</td>"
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
    lang: str = "fa",
) -> str:
    notice = tr(lang, "کالکشن ساخته شد.", "Collection created.") if created else None
    table_rows = []
    for row in rows:
        jobs_bits = []
        if row.queued_jobs:
            jobs_bits.append(
                f"{tr(lang, 'در صف', 'Queued')}: {digits(lang, row.queued_jobs)}"
            )
        if row.running_jobs:
            jobs_bits.append(
                f"{tr(lang, 'در حال اجرا', 'Running')}: {digits(lang, row.running_jobs)}"
            )
        if row.failed_jobs:
            jobs_bits.append(
                f"{tr(lang, 'ناموفق', 'Failed')}: {digits(lang, row.failed_jobs)}"
            )
        jobs_text = " · ".join(jobs_bits) or "—"
        table_rows.append(
            "<tr>"
            f'<td><a href="/dashboard/collections/{row.info.id}">'
            f"{esc(row.info.name)}</a></td>"
            f"<td>{digits(lang, row.field_count)}</td>"
            f"<td>{digits(lang, row.item_count)}</td>"
            f"<td>{jobs_text}</td>"
            f"<td>{_dt(row.info.created_at, lang)}</td>"
            "</tr>"
        )
    table = (
        '<table class="dash"><thead><tr>'
        f"<th>{tr(lang, 'نام کالکشن', 'Collection name')}</th>"
        f"<th>{tr(lang, 'فیلدها', 'Fields')}</th>"
        f"<th>{tr(lang, 'آیتم‌ها', 'Items')}</th>"
        f"<th>{tr(lang, 'کارها', 'Jobs')}</th>"
        f"<th>{tr(lang, 'ساخته‌شده', 'Created')}</th></tr></thead>"
        f"<tbody>{''.join(table_rows)}</tbody></table>"
        if rows
        else f'<p class="small">{tr(lang, "هنوز کالکشنی وجود ندارد.", "No collections yet.")}</p>'
    )
    create_card = ""
    if user.can("manage_collections"):
        create_card = f"""<div class="card section">
  <h2>{tr(lang, "ایجاد کالکشن جدید", "Create new collection")}</h2>
  <form method="post" action="/dashboard/collections" class="row">
    <input name="name" maxlength="200" required
      placeholder="{tr(lang, "نام کالکشن، مثلاً قطعات الکترونیک", "Collection name, e.g. Electronic parts")}"
      value="{esc(new_name)}" aria-label="{tr(lang, "نام کالکشن", "Collection name")}">
    <button type="submit">{tr(lang, "ایجاد کالکشن", "Create collection")}</button>
  </form>
</div>"""
    title = tr(lang, "کالکشن‌ها و داده‌ها", "Collections & data")
    meta = f"{tr(lang, 'فضای کاری', 'Workspace')}: {esc(user.workspace_name)}"
    body = (
        _header(user, title, meta, lang)
        + _banners(notice=notice, error=error)
        + f'<div class="card"><h2>{tr(lang, "کالکشن‌ها", "Collections")}</h2>{table}</div>'
        + create_card
    )
    return page_shell(title, body, lang=lang, next_path="/dashboard/collections")


def _fields_section(
    collection: CollectionInfo,
    fields: list[FieldInfo],
    *,
    editable: bool,
    lang: str = "fa",
) -> str:
    heading = tr(lang, "نگاشت فیلدها", "Field mapping")
    if not fields:
        empty = tr(
            lang,
            "هنوز فیلدی ثبت نشده است. با ورود یک فایل، فیلدها ساخته می‌شوند.",
            "No fields yet. Fields are created when you import a file.",
        )
        return f'<div class="card section"><h2>{heading}</h2><p class="small">{empty}</p></div>'
    rows = []
    for index, field in enumerate(fields):
        type_options = "".join(
            f'<option value="{name}"{" selected" if name == field.field_type else ""}>'
            f"{tr(lang, FIELD_TYPE_LABELS_FA[name], FIELD_TYPE_LABELS_EN[name])}</option>"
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
                f'<td><select name="ftype_{index}" aria-label="{tr(lang, "نوع", "Type of")} {esc(field.name)}">'
                f"{type_options}</select></td>{flag_cells}</tr>"
            )
        else:
            flag_cells = "".join(
                f"<td>{'✓' if getattr(field, flag) else '—'}</td>"
                for flag in FLAG_COLUMNS
            )
            rows.append(
                f"<tr><td>{esc(field.name)}</td>"
                f"<td>{tr(lang, FIELD_TYPE_LABELS_FA.get(field.field_type, field.field_type), FIELD_TYPE_LABELS_EN.get(field.field_type, field.field_type))}</td>"
                f"{flag_cells}</tr>"
            )
    header = (
        f"<th>{tr(lang, 'نام فیلد', 'Field name')}</th>"
        f"<th>{tr(lang, 'نوع', 'Type')}</th>"
        + "".join(
            f"<th>{tr(lang, FLAG_LABELS_FA[flag], FLAG_LABELS_EN[flag])}</th>"
            for flag in FLAG_COLUMNS
        )
    )
    table = (
        f'<table class="dash"><thead><tr>{header}</tr></thead>'
        f"<tbody>{''.join(rows)}</tbody></table>"
    )
    if editable:
        return f"""<div class="card section">
  <h2>{heading}</h2>
  <form method="post" action="/dashboard/collections/{collection.id}/fields">
    <input type="hidden" name="field_count" value="{len(fields)}">
    {table}
    <button type="submit">{tr(lang, "ذخیره نگاشت فیلدها", "Save field mapping")}</button>
  </form>
</div>"""
    return f'<div class="card section"><h2>{heading}</h2>{table}</div>'


def _import_section(
    collection: CollectionInfo,
    fields: list[FieldInfo],
    preview: ImportPreview | None,
    lang: str = "fa",
) -> str:
    if preview is None:
        return f"""<div class="card section">
  <h2>{tr(lang, "ورود داده از CSV / XLSX", "Import data from CSV / XLSX")}</h2>
  <p class="small">{tr(lang, "فایل را بارگذاری کنید تا ستون‌ها را به فیلدها نگاشت کنید. حداکثر حجم فایل ۲۰ مگابایت است.", "Upload a file to map its columns to fields. Maximum file size is 20 MB.")}</p>
  <form method="post" action="/dashboard/collections/{collection.id}/uploads"
    enctype="multipart/form-data" class="row">
    <input type="file" name="file" accept=".csv,.xlsx" required aria-label="{tr(lang, "فایل داده", "Data file")}">
    <button type="submit">{tr(lang, "بارگذاری و پیش‌نمایش", "Upload and preview")}</button>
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
            f"{tr(lang, FIELD_TYPE_LABELS_FA[name], FIELD_TYPE_LABELS_EN[name])}</option>"
            for name in FIELD_TYPES
        )
        checkboxes = "".join(
            f'<label class="check"><input type="checkbox" name="{flag}_{index}"'
            f"{' checked' if flags[flag] else ''}> {tr(lang, FLAG_LABELS_FA[flag], FLAG_LABELS_EN[flag])}</label>"
            for flag in FLAG_COLUMNS
        )
        rows.append(
            '<div class="import-row">'
            f'<div class="small">{esc(header)}</div>'
            f'<div><input name="field_{index}" value="{esc(mapped_name)}"'
            f' aria-label="{tr(lang, "نام فیلد برای", "Field name for")} {esc(header)}"></div>'
            f'<div><select name="ftype_{index}"'
            f' aria-label="{tr(lang, "نوع", "Type of")} {esc(header)}">{type_options}</select></div>'
            '<div class="flags">'
            f'<label class="check"><input type="checkbox" name="include_{index}"'
            f"{' checked' if include else ''}> {tr(lang, 'شامل شود', 'Include')}</label>"
            f"{checkboxes}</div>"
            "</div>"
        )
    return f"""<div class="card section">
  <h2>{tr(lang, "نگاشت ستون‌های فایل:", "File column mapping:")} {esc(preview.filename)}</h2>
  <p class="small">{digits(lang, len(preview.headers))} {tr(lang, "ستون،", "columns,")} {digits(lang, preview.row_count)} {tr(lang, "ردیف.", "rows.")}
    {tr(lang, "ستون شناسه بیرونی (کلید یکتای هر آیتم) را انتخاب کنید و ستون‌هایی را که باید فیلد شوند علامت بزنید.", "Choose the external ID column (each item's unique key) and mark the columns that should become fields.")}</p>
  <form method="post" action="/dashboard/collections/{collection.id}/import">
    <input type="hidden" name="upload_id" value="{esc(preview.upload_id)}">
    <label for="external_id">{tr(lang, "ستون شناسه بیرونی (external_id)", "External ID column (external_id)")}</label>
    <select id="external_id" name="external_id">{external_options}</select>
    <div class="import-head"><span>{tr(lang, "ستون فایل", "File column")}</span><span>{tr(lang, "نام فیلد", "Field name")}</span><span>{tr(lang, "نوع", "Type")}</span></div>
    {"".join(rows)}
    <button type="submit">{tr(lang, "ورود داده و صف نمایه‌سازی", "Import and queue indexing")}</button>
    <a class="small" href="/dashboard/collections/{collection.id}" style="margin-inline-start:10px">{tr(lang, "انصراف", "Cancel")}</a>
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
    lang: str = "fa",
) -> HTMLResponse:
    editable = user.can("manage_collections")
    meta = (
        f"{tr(lang, 'فضای کاری', 'Workspace')}: {esc(user.workspace_name)} · "
        f'{tr(lang, "شناسه", "ID")}: <span class="mono">{esc(collection.id)}</span>'
    )
    body = (
        _header(user, collection.name, meta, lang)
        + _banners(notice=notice, error=error)
        + _fields_section(collection, fields, editable=editable, lang=lang)
    )
    if editable:
        body += _import_section(collection, fields, preview, lang=lang)
    body += f"""<div class="card section">
  <h2>{tr(lang, "وضعیت کارهای نمایه‌سازی", "Indexing job status")}</h2>
  <p>{_job_badges(counts, lang)}</p>
  {_jobs_table(jobs, lang=lang)}
  <p class="small"><a href="/dashboard/jobs">{tr(lang, "همه کارهای فضای کاری", "All workspace jobs")}</a></p>
</div>"""
    return HTMLResponse(
        page_shell(
            collection.name,
            body,
            lang=lang,
            next_path=f"/dashboard/collections/{collection.id}",
        ),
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
    lang = resolve_lang(request)
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse(
            f"/login?next={quote(request.url.path)}", status_code=303
        )
    if not user.can("view_collections"):
        return forbidden_page(lang, "/dashboard/collections")
    rows = list_collections(conn, user.workspace_id)
    created = request.query_params.get("created") == "1"
    return HTMLResponse(
        render_collections_page(user, rows, created=created, lang=lang),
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
    lang = resolve_lang(request)
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse(
            f"/login?next={quote(request.url.path)}", status_code=303
        )
    if not user.can("manage_collections"):
        return forbidden_page(lang, "/dashboard/collections")
    form = await _form(request)
    name = _value(form, "name")
    try:
        collection_id = create_collection(conn, user.workspace_id, name, lang=lang)
    except ValueError as exc:
        rows = list_collections(conn, user.workspace_id)
        return HTMLResponse(
            render_collections_page(
                user, rows, error=str(exc), new_name=name.strip(), lang=lang
            ),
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
    lang = resolve_lang(request)
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse(
            f"/login?next={quote(request.url.path)}", status_code=303
        )
    if not user.can("view_collections"):
        return forbidden_page(lang, f"/dashboard/collections/{collection_id}")
    collection = get_collection(conn, user.workspace_id, collection_id)
    if collection is None:
        return _render_not_found(
            tr(lang, "کالکشن پیدا نشد.", "Collection not found."),
            lang,
            "/dashboard/collections",
        )
    notice_parts = []
    if request.query_params.get("created") == "1":
        notice_parts.append(tr(lang, "کالکشن ساخته شد.", "Collection created."))
    if request.query_params.get("fields_saved") == "1":
        notice_parts.append(tr(lang, "نگاشت فیلدها ذخیره شد.", "Field mapping saved."))
    imported = request.query_params.get("imported")
    if imported:
        try:
            inserted, updated, unchanged = (int(part) for part in imported.split(","))
        except ValueError:
            pass
        else:
            notice_parts.append(
                tr(
                    lang,
                    "ورود داده انجام شد: "
                    f"{digits(lang, inserted)} آیتم جدید، "
                    f"{digits(lang, updated)} به‌روزرسانی، "
                    f"{digits(lang, unchanged)} بدون تغییر. "
                    "کارهای نمایه‌سازی در صف قرار گرفتند.",
                    "Import complete: "
                    f"{inserted} new items, {updated} updated, "
                    f"{unchanged} unchanged. Indexing jobs were queued.",
                )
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
        lang=lang,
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
    lang = resolve_lang(request)
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse(
            f"/login?next={quote(request.url.path)}", status_code=303
        )
    if not user.can("manage_collections"):
        return forbidden_page(lang, f"/dashboard/collections/{collection_id}")
    collection = get_collection(conn, user.workspace_id, collection_id)
    if collection is None:
        return _render_not_found(
            tr(lang, "کالکشن پیدا نشد.", "Collection not found."),
            lang,
            "/dashboard/collections",
        )
    fields = list_fields(conn, collection_id)
    form = await _form(request)
    updates: list[FieldUpdate] = []
    try:
        try:
            count = int(_value(form, "field_count") or "0")
        except ValueError as exc:
            raise ValueError(
                tr(lang, "نگاشت فیلدها نامعتبر است.", "Field mapping is invalid.")
            ) from exc
        if count != len(fields):
            raise ValueError(
                tr(
                    lang,
                    "نگاشت فیلدها با وضعیت فعلی هم‌خوان نیست؛ دوباره تلاش کنید.",
                    "Field mapping does not match the current state; try again.",
                )
            )
        known = {field.name for field in fields}
        for index in range(count):
            name = _value(form, f"fname_{index}")
            if name not in known:
                raise ValueError(
                    tr(lang, "فیلد ناشناخته در نگاشت.", "Unknown field in mapping.")
                )
            field_type = _value(form, f"ftype_{index}")
            if field_type not in FIELD_TYPES:
                raise ValueError(
                    tr(lang, "نوع فیلد نامعتبر است.", "Invalid field type.")
                )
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
            lang=lang,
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
    lang = resolve_lang(request)
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse(
            f"/login?next={quote(request.url.path)}", status_code=303
        )
    if not user.can("manage_collections"):
        return forbidden_page(lang, f"/dashboard/collections/{collection_id}")
    collection = get_collection(conn, user.workspace_id, collection_id)
    if collection is None:
        return _render_not_found(
            tr(lang, "کالکشن پیدا نشد.", "Collection not found."),
            lang,
            "/dashboard/collections",
        )

    def detail(**kwargs: Any) -> HTMLResponse:
        return _render_collection_detail(
            user,
            collection,
            list_fields(conn, collection_id),
            job_counts(conn, collection_id),
            recent_jobs(conn, collection_id=collection_id),
            lang=lang,
            **kwargs,
        )

    filename = Path(file.filename or "").name
    suffix = Path(filename).suffix.lower()
    if suffix not in (".csv", ".xlsx"):
        return detail(
            error=tr(
                lang,
                "فقط فایل‌های CSV یا XLSX پذیرفته می‌شوند.",
                "Only CSV or XLSX files are accepted.",
            ),
            status_code=400,
        )
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        return detail(
            error=tr(
                lang,
                "حجم فایل بیش از ۲۰ مگابایت است.",
                "File size exceeds 20 MB.",
            ),
            status_code=413,
        )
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
            error=tr(
                lang,
                "خواندن فایل ممکن نشد؛ ساختار CSV/XLSX را بررسی کنید.",
                "Could not read the file; check the CSV/XLSX structure.",
            ),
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
    lang = resolve_lang(request)
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse(
            f"/login?next={quote(request.url.path)}", status_code=303
        )
    if not user.can("manage_collections"):
        return forbidden_page(lang, f"/dashboard/collections/{collection_id}")
    collection = get_collection(conn, user.workspace_id, collection_id)
    if collection is None:
        return _render_not_found(
            tr(lang, "کالکشن پیدا نشد.", "Collection not found."),
            lang,
            "/dashboard/collections",
        )

    def detail(error: str, status_code: int = 400) -> HTMLResponse:
        return _render_collection_detail(
            user,
            collection,
            list_fields(conn, collection_id),
            job_counts(conn, collection_id),
            recent_jobs(conn, collection_id=collection_id),
            error=error,
            status_code=status_code,
            lang=lang,
        )

    form = await _form(request)
    upload_id = _value(form, "upload_id").strip()
    if not re.fullmatch(r"[0-9a-f]{32}", upload_id):
        return detail(
            tr(
                lang,
                "شناسه فایل بارگذاری نامعتبر است؛ دوباره فایل را بارگذاری کنید.",
                "Upload ID is invalid; upload the file again.",
            )
        )
    files = sorted(IMPORT_DIR.glob(f"{upload_id}.*")) if IMPORT_DIR.exists() else []
    if len(files) != 1:
        return detail(
            tr(
                lang,
                "فایل بارگذاری پیدا نشد؛ دوباره فایل را بارگذاری کنید.",
                "Uploaded file not found; upload the file again.",
            )
        )
    path = files[0]
    try:
        headers, _ = read_table(path)
        external_id = _value(form, "external_id")
        if external_id not in headers:
            raise ValueError(
                tr(
                    lang,
                    "ستون شناسه بیرونی را از میان ستون‌های فایل انتخاب کنید.",
                    "Choose the external ID column from the file headers.",
                )
            )
        columns: dict[str, dict[str, Any]] = {}
        for index, header in enumerate(headers):
            if f"include_{index}" not in form:
                continue
            field_name = _value(form, f"field_{index}").strip() or header
            field_type = _value(form, f"ftype_{index}") or "text"
            if field_type not in FIELD_TYPES:
                raise ValueError(
                    tr(lang, "نوع فیلد نامعتبر است.", "Invalid field type.")
                )
            columns[header] = {
                "name": field_name,
                "type": field_type,
                "searchable": f"searchable_{index}" in form,
                "filterable": f"filterable_{index}" in form,
                "returned": f"returned_{index}" in form,
                "restricted": f"restricted_{index}" in form,
            }
        if not columns:
            raise ValueError(
                tr(
                    lang,
                    "حداقل یک ستون را برای ورود داده علامت بزنید.",
                    "Mark at least one column for import.",
                )
            )
        mapping = ColumnMapping.model_validate(
            {"external_id": external_id, "columns": columns}
        )
        result = import_table(conn, collection_id, path, mapping)
    except (ValueError, ValidationError) as exc:
        path.unlink(missing_ok=True)
        return detail(tr(lang, "ورود داده انجام نشد:", "Import failed:") + f" {exc}")
    except Exception:
        path.unlink(missing_ok=True)
        logger.exception(
            "dashboard import failed collection_id=%s user_id=%s",
            collection_id,
            user.id,
        )
        return detail(
            tr(lang, "ورود داده با خطا مواجه شد.", "Import failed."),
            status_code=500,
        )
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
    lang = resolve_lang(request)
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse(
            f"/login?next={quote(request.url.path)}", status_code=303
        )
    if not user.can("view_collections"):
        return forbidden_page(lang, "/dashboard/jobs")
    counts_rows = conn.execute(
        "SELECT status, count(*) FROM jobs WHERE workspace_id = %s GROUP BY status",
        (user.workspace_id,),
    ).fetchall()
    counts = {"queued": 0, "running": 0, "done": 0, "failed": 0}
    for status, count in counts_rows:
        counts[status] = count
    jobs = recent_jobs(conn, workspace_id=user.workspace_id, limit=50)
    title = tr(lang, "وضعیت کارها", "Job status")
    body = (
        _header(
            user,
            title,
            f"{tr(lang, 'فضای کاری', 'Workspace')}: {esc(user.workspace_name)}",
            lang,
        )
        + f'<div class="card"><h2>{tr(lang, "خلاصه وضعیت", "Status summary")}</h2><p>{_job_badges(counts, lang)}</p>'
        f"{_jobs_table(jobs, show_collection=True, lang=lang)}</div>"
    )
    return HTMLResponse(
        page_shell(title, body, lang=lang, next_path="/dashboard/jobs"),
        headers={"Cache-Control": "no-store"},
    )


def _analytics_queries_table(
    rows: list[QueryCount], *, empty_text: str, lang: str
) -> str:
    if not rows:
        return f'<p class="small">{esc(empty_text)}</p>'
    body = "".join(
        f"<tr><td>{esc(row.query)}</td><td>{digits(lang, row.count)}</td></tr>"
        for row in rows
    )
    return (
        '<table class="dash"><thead><tr>'
        f"<th>{tr(lang, 'پرس‌وجو', 'Query')}</th>"
        f"<th>{tr(lang, 'تعداد', 'Count')}</th>"
        f"</tr></thead><tbody>{body}</tbody></table>"
    )


def _analytics_clicks_table(
    rows: list[ClickCount], *, empty_text: str, lang: str
) -> str:
    if not rows:
        return f'<p class="small">{esc(empty_text)}</p>'
    body = "".join(
        "<tr>"
        f'<td><span class="mono">{esc(row.external_id)}</span></td>'
        f"<td>{digits(lang, row.count)}</td>"
        "</tr>"
        for row in rows
    )
    return (
        '<table class="dash"><thead><tr>'
        f"<th>{tr(lang, 'شناسه بیرونی', 'External ID')}</th>"
        f"<th>{tr(lang, 'کلیک', 'Clicks')}</th>"
        f"</tr></thead><tbody>{body}</tbody></table>"
    )


def _analytics_ratings_html(
    summary: RatingSummary, rows: list[RatingRow], *, lang: str
) -> str:
    if summary.count == 0:
        return f'<p class="small">{tr(lang, "هنوز امتیازی ثبت نشده است.", "No ratings recorded yet.")}</p>'
    average = f"{summary.average:.2f}" if summary.average is not None else "—"
    rating_word = tr(lang, "امتیاز", "rating" if summary.count == 1 else "ratings")
    text = (
        f"{digits(lang, summary.count)} {rating_word} · "
        f"{tr(lang, 'میانگین', 'Average')}: {digits(lang, average)} / {digits(lang, 5)}"
    )
    if not rows:
        return f'<p class="small">{esc(text)}</p>'
    body = "".join(
        "<tr>"
        f"<td>{digits(lang, row.rating)}</td>"
        f"<td>{esc(row.query)}</td>"
        f'<td><span class="mono">{esc(row.external_id) or "—"}</span></td>'
        f"<td>{_dt(row.created_at, lang)}</td>"
        "</tr>"
        for row in rows
    )
    return (
        f'<p class="small">{esc(text)}</p>'
        '<table class="dash"><thead><tr>'
        f"<th>{tr(lang, 'امتیاز', 'Rating')}</th>"
        f"<th>{tr(lang, 'پرس‌وجو', 'Query')}</th>"
        f"<th>{tr(lang, 'شناسه بیرونی', 'External ID')}</th>"
        f"<th>{tr(lang, 'زمان', 'Time')}</th>"
        f"</tr></thead><tbody>{body}</tbody></table>"
    )


def _latency_html(answer: LatencyStats, search: LatencyStats, *, lang: str) -> str:
    if answer.samples == 0 and search.samples == 0:
        return f'<p class="small">{tr(lang, "هنوز درخواست پاسخ یا جست‌وجویی ثبت نشده است.", "No answer or search requests recorded yet.")}</p>'

    def value(number: float | None) -> str:
        return "—" if number is None else digits(lang, f"{number:.1f}")

    body = (
        "<tr>"
        f"<td>{tr(lang, 'پاسخ', 'Answer')}</td>"
        f"<td>{digits(lang, answer.samples)}</td>"
        f"<td>{value(answer.average_ms)}</td>"
        f"<td>{value(answer.p50_ms)}</td>"
        f"<td>{value(answer.p95_ms)}</td>"
        "</tr>"
        "<tr>"
        f"<td>{tr(lang, 'جست‌وجو', 'Search')}</td>"
        f"<td>{digits(lang, search.samples)}</td>"
        f"<td>{value(search.average_ms)}</td>"
        f"<td>{value(search.p50_ms)}</td>"
        f"<td>{value(search.p95_ms)}</td>"
        "</tr>"
    )
    return (
        '<table class="dash"><thead><tr>'
        f"<th>{tr(lang, 'نوع', 'Type')}</th>"
        f"<th>{tr(lang, 'نمونه', 'Samples')}</th>"
        f"<th>{tr(lang, 'میانگین (ms)', 'Average (ms)')}</th>"
        f"<th>{tr(lang, 'میانه (ms)', 'P50 (ms)')}</th>"
        f"<th>{tr(lang, 'P95 (ms)', 'P95 (ms)')}</th>"
        f"</tr></thead><tbody>{body}</tbody></table>"
    )


def _usage_html(usage: UsageSummary, *, lang: str) -> str:
    if usage.answer_count == 0:
        return f'<p class="small">{tr(lang, "هنوز پاسخی ثبت نشده است.", "No answers recorded yet.")}</p>'
    rate = (
        "—"
        if usage.fallback_rate is None
        else f"{digits(lang, f'{usage.fallback_rate:.1f}')}٪"
        if lang == "fa"
        else f"{digits(lang, f'{usage.fallback_rate:.1f}')}%"
    )
    return f"""<dl>
  <dt>{tr(lang, "تعداد پاسخ‌ها", "Answer requests")}</dt><dd>{digits(lang, usage.answer_count)}</dd>
  <dt>{tr(lang, "جایگزینی", "Fallbacks")}</dt><dd>{digits(lang, usage.fallback_count)} ({esc(rate)})</dd>
  <dt>{tr(lang, "هزینه (USD)", "Cost (USD)")}</dt><dd>${digits(lang, f"{usage.cost_usd:.4f}")}</dd>
  <dt>{tr(lang, "کل توکن‌ها", "Total tokens")}</dt><dd>{digits(lang, usage.total_tokens)}</dd>
</dl>"""


def _freshness_html(rows: list[CollectionFreshness], *, lang: str) -> str:
    if not rows:
        return f'<p class="small">{tr(lang, "هنوز کالکشنی وجود ندارد.", "No collections yet.")}</p>'
    body = "".join(
        "<tr>"
        f"<td>{esc(row.collection_name)}</td>"
        f"<td>{_dt(row.last_indexed_at, lang) if row.last_indexed_at else tr(lang, 'هرگز', 'Never')}</td>"
        f"<td>{digits(lang, row.item_count)}</td>"
        f"<td>{digits(lang, row.unindexed_items)}</td>"
        f"<td>{digits(lang, row.queued_jobs)}</td>"
        f"<td>{digits(lang, row.running_jobs)}</td>"
        f"<td>{digits(lang, row.failed_jobs)}</td>"
        "</tr>"
        for row in rows
    )
    return (
        '<table class="dash"><thead><tr>'
        f"<th>{tr(lang, 'کالکشن', 'Collection')}</th>"
        f"<th>{tr(lang, 'آخرین نمایه‌سازی', 'Last indexed')}</th>"
        f"<th>{tr(lang, 'آیتم‌ها', 'Items')}</th>"
        f"<th>{tr(lang, 'نمایه‌نشده', 'Unindexed')}</th>"
        f"<th>{tr(lang, 'در صف', 'Queued')}</th>"
        f"<th>{tr(lang, 'در حال اجرا', 'Running')}</th>"
        f"<th>{tr(lang, 'ناموفق', 'Failed')}</th>"
        f"</tr></thead><tbody>{body}</tbody></table>"
    )


def render_analytics_page(
    user: DashboardUser,
    *,
    top_queries: list[QueryCount],
    zero_queries: list[QueryCount],
    clicks: list[ClickCount],
    ratings: RatingSummary,
    recent: list[RatingRow],
    answer: LatencyStats,
    search: LatencyStats,
    usage: UsageSummary,
    freshness: list[CollectionFreshness],
    window_days: int = ANALYTICS_WINDOW_DAYS,
    lang: str = "fa",
) -> str:
    title = tr(lang, "آمار و تحلیل", "Analytics")
    note = tr(
        lang,
        f"بازه: {digits(lang, window_days)} روز گذشته. رویدادهای قدیمی‌تر از بازهٔ نگهداری توسط worker حذف می‌شوند و اطلاعات شخصی در payloadها پوشانده می‌شود.",
        f"Window: last {window_days} days. Events older than the retention window are deleted by the worker and personal data is masked in payloads.",
    )
    body = (
        _header(
            user,
            title,
            f"{tr(lang, 'فضای کاری', 'Workspace')}: {esc(user.workspace_name)}",
            lang,
        )
        + f'<div class="card section"><p class="small">{esc(note)}</p></div>'
        + '<div class="card section">'
        + f"<h2>{tr(lang, 'تأخیر', 'Latency')}</h2>"
        + _latency_html(answer, search, lang=lang)
        + "</div>"
        + '<div class="card section">'
        + f"<h2>{tr(lang, 'هزینه و نرخ جایگزینی', 'Cost & fallback rate')}</h2>"
        + _usage_html(usage, lang=lang)
        + "</div>"
        + '<div class="card section">'
        + f"<h2>{tr(lang, 'تازگی نمایه‌سازی', 'Index freshness')}</h2>"
        + _freshness_html(freshness, lang=lang)
        + "</div>"
        + '<div class="card section">'
        + f"<h2>{tr(lang, 'پرس‌وجوهای پرتکرار', 'Top queries')}</h2>"
        + _analytics_queries_table(
            top_queries,
            empty_text=tr(
                lang, "هنوز جست‌وجویی ثبت نشده است.", "No searches recorded yet."
            ),
            lang=lang,
        )
        + "</div>"
        + '<div class="card section">'
        + f"<h2>{tr(lang, 'پرس‌وجوهای بدون نتیجه', 'Zero-result queries')}</h2>"
        + _analytics_queries_table(
            zero_queries,
            empty_text=tr(
                lang, "همه جست‌وجوها نتیجه داشتند.", "No zero-result searches."
            ),
            lang=lang,
        )
        + "</div>"
        + '<div class="card section">'
        + f"<h2>{tr(lang, 'کلیک‌ها', 'Clicks')}</h2>"
        + _analytics_clicks_table(
            clicks,
            empty_text=tr(lang, "هنوز کلیکی ثبت نشده است.", "No clicks recorded yet."),
            lang=lang,
        )
        + "</div>"
        + '<div class="card section">'
        + f"<h2>{tr(lang, 'امتیازها', 'Ratings')}</h2>"
        + _analytics_ratings_html(ratings, recent, lang=lang)
        + "</div>"
    )
    return page_shell(title, body, lang=lang, next_path="/dashboard/analytics")


@router.get(
    "/dashboard/analytics",
    response_class=HTMLResponse,
    response_model=None,
    include_in_schema=False,
)
def analytics_page(
    request: Request,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> HTMLResponse | RedirectResponse:
    lang = resolve_lang(request)
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse(
            f"/login?next={quote(request.url.path)}", status_code=303
        )
    if not user.can("view_usage"):
        return forbidden_page(lang, "/dashboard/analytics")
    workspace_id = user.workspace_id
    return HTMLResponse(
        render_analytics_page(
            user,
            top_queries=top_queries(conn, workspace_id),
            zero_queries=zero_result_queries(conn, workspace_id),
            clicks=top_clicks(conn, workspace_id),
            ratings=rating_summary(conn, workspace_id),
            recent=recent_ratings(conn, workspace_id),
            answer=answer_latency(conn, workspace_id),
            search=search_latency(conn, workspace_id),
            usage=usage_summary(conn, workspace_id),
            freshness=collection_freshness(conn, workspace_id),
            lang=lang,
        ),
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
    lang: str = "fa",
) -> str:
    key_note = (
        tr(
            lang,
            "کلید ذخیره شده است (رمزنگاری‌شده)؛ برای تغییر، کلید تازه وارد کنید."
            " کلید ذخیره‌شده هرگز نمایش داده نمی‌شود.",
            "A key is stored (encrypted); enter a new key to replace it. "
            "The stored key is never displayed.",
        )
        if has_key
        else tr(lang, "کلید API ثبت نشده است.", "No API key is stored yet.")
    )
    clear = (
        '<label class="check"><input type="checkbox"'
        f' name="{kind}_clear_key"> {tr(lang, "پاک کردن کلید ذخیره‌شده", "Clear stored key")}</label>'
        if has_key
        else ""
    )
    checked = " checked" if enabled else ""
    return f"""<div class="card section">
  <h2>{esc(label)}</h2>
  <p class="small">{esc(help_text)}</p>
  <label class="check"><input type="checkbox" name="{kind}_enabled"{checked}>
    {tr(lang, "فعال باشد", "Enabled")}</label>
  <label for="{kind}_base_url">{tr(lang, "نشانی سرویس (base_url)", "Service URL (base_url)")}</label>
  <input id="{kind}_base_url" name="{kind}_base_url" dir="ltr"
    value="{esc(base_url)}" placeholder="{esc(base_placeholder)}">
  <label for="{kind}_model">{tr(lang, "نام مدل", "Model name")}</label>
  <input id="{kind}_model" name="{kind}_model" dir="ltr"
    value="{esc(model)}" placeholder="{esc(model_placeholder)}">
  <label for="{kind}_api_key">{tr(lang, "کلید API", "API key")}</label>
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
    lang: str = "fa",
) -> str:
    order_options = "".join(
        f'<option value="{key}"{" selected" if key == state.order else ""}>'
        f"{esc(tr(lang, PROVIDER_ORDER_OPTIONS_FA[key], PROVIDER_ORDER_OPTIONS_EN[key]))}</option>"
        for key in PROVIDER_ORDER_OPTIONS_FA
    )
    source_note = (
        tr(
            lang,
            "تنظیمات ذخیره‌شده این فضای کاری برای پاسخ‌های تولیدی استفاده می‌شود.",
            "Saved settings for this workspace are used for generated answers.",
        )
        if configured
        else tr(
            lang,
            "تنظیمات این فضای کاری هنوز ذخیره نشده است؛ تنظیمات محیطی "
            "(BEHYAAB_CLOUD_LLM_* و BEHYAAB_LOCAL_LLM_*) استفاده می‌شود.",
            "This workspace has no saved settings yet; environment settings "
            "(BEHYAAB_CLOUD_LLM_* and BEHYAAB_LOCAL_LLM_*) are used.",
        )
    )
    encryption_note = (
        '<div class="error">'
        + tr(
            lang,
            "برای ذخیره کلید API، متغیر محیطی BEHYAAB_PROVIDER_ENCRYPTION_KEY را روی سرور تنظیم کنید.",
            "To store an API key, set the BEHYAAB_PROVIDER_ENCRYPTION_KEY environment variable on the server.",
        )
        + "</div>"
        if not encryption_configured
        else ""
    )
    cloud = _provider_key_section(
        "cloud",
        tr(lang, "مدل ابری (OpenAI-compatible)", "Cloud model (OpenAI-compatible)"),
        tr(
            lang,
            "اگر فعال باشد، پرسش کاربر و متن منابع بازیابی‌شده برای تولید پاسخ به"
            " سرویس ابری ارسال می‌شود. برای جلوگیری از ارسال داده به ابر، آن را"
            " غیرفعال کنید.",
            "When enabled, the user query and retrieved source text are sent to "
            "the cloud service to generate answers. Disable it to stop sending "
            "data to the cloud.",
        ),
        state.cloud_enabled,
        state.cloud_base_url,
        state.cloud_model,
        state.cloud_has_key,
        "https://api.openai.com/v1",
        "gpt-4o-mini",
        lang,
    )
    local = _provider_key_section(
        "local",
        tr(lang, "مدل محلی (Ollama / llama.cpp)", "Local model (Ollama / llama.cpp)"),
        tr(
            lang,
            "مدل محلی از پروتکل OpenAI-compatible روی نشانی محلی استفاده می‌کند؛"
            " مثلاً Ollama روی http://localhost:11434/v1.",
            "The local model uses the OpenAI-compatible protocol on a local "
            "address, e.g. Ollama at http://localhost:11434/v1.",
        ),
        state.local_enabled,
        state.local_base_url,
        state.local_model,
        state.local_has_key,
        "http://localhost:11434/v1",
        "qwen2.5:1.5b",
        lang,
    )
    title = tr(lang, "مدل‌های زبانی", "Language models")
    body = (
        _header(
            user,
            title,
            f"{tr(lang, 'فضای کاری', 'Workspace')}: {esc(user.workspace_name)}",
            lang,
        )
        + _banners(notice=notice, error=error)
        + encryption_note
        + f'<p class="small">{esc(source_note)}</p>'
        + f"""<form method="post" action="/dashboard/providers">
<div class="card section">
  <h2>{tr(lang, "ترتیب جایگزینی", "Fallback order")}</h2>
  <label for="order">{tr(lang, "اگر مدل اول در دسترس نباشد یا خطا بدهد، مدل بعدی امتحان می‌شود و در نهایت نتایج جست‌وجو بدون پاسخ تولیدی نمایش داده می‌شوند.", "If the first model is unavailable or fails, the next model is tried; if all fail, search results are shown without a generated answer.")}</label>
  <select id="order" name="order">{order_options}</select>
</div>
{cloud}
{local}
<button type="submit">{tr(lang, "ذخیره تنظیمات مدل‌ها", "Save model settings")}</button>
</form>"""
    )
    return page_shell(title, body, lang=lang, next_path="/dashboard/providers")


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
    lang = resolve_lang(request)
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse(
            f"/login?next={quote(request.url.path)}", status_code=303
        )
    if not user.can("manage_providers"):
        return forbidden_page(lang, "/dashboard/providers")
    rows = load_provider_settings(conn, user.workspace_id)
    saved = request.query_params.get("saved") == "1"
    return HTMLResponse(
        render_providers_page(
            user,
            _provider_state(rows),
            configured=bool(rows),
            encryption_configured=encryption_key_configured(),
            notice=(
                tr(lang, "تنظیمات مدل‌ها ذخیره شد.", "Model settings saved.")
                if saved
                else None
            ),
            lang=lang,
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
    lang = resolve_lang(request)
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse(
            f"/login?next={quote(request.url.path)}", status_code=303
        )
    if not user.can("manage_providers"):
        return forbidden_page(lang, "/dashboard/providers")
    rows = load_provider_settings(conn, user.workspace_id)
    existing = {row.kind: row for row in rows}
    form = await _form(request)
    order_key = _value(form, "order")
    state = _submitted_provider_state(form, rows)
    if order_key not in PROVIDER_ORDER_MAP:
        error = tr(lang, "ترتیب جایگزینی نامعتبر است.", "Fallback order is invalid.")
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
                lang=lang,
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
            lang=lang,
        ),
        status_code=400,
        headers={"Cache-Control": "no-store"},
    )


PLAYGROUND_MODES_FA = {
    "search": "جست‌وجو",
    "chat": "پرسش و پاسخ استناددار",
}
PLAYGROUND_MODES_EN = {
    "search": "Search",
    "chat": "Cited question & answer",
}
PLAYGROUND_STATUS_FA = {
    "ok": "پاسخ استناددار",
    "i_dont_know": "پاسخی پیدا نشد",
    "results_only": "فقط نتایج",
}
PLAYGROUND_STATUS_EN = {
    "ok": "Cited answer",
    "i_dont_know": "No answer found",
    "results_only": "Results only",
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


def _search_results_html(results: list[Any], lang: str = "fa") -> str:
    heading = tr(lang, "نتایج جست‌وجو", "Search results")
    if not results:
        return (
            f'<div class="card section"><h2>{heading}</h2>'
            f'<p class="small">{tr(lang, "نتیجه‌ای پیدا نشد.", "No results found.")}</p></div>'
        )
    rows = "".join(
        "<tr>"
        f"<td>{digits(lang, index)}</td>"
        f'<td><span class="mono">{esc(result.external_id)}</span></td>'
        f"<td>{_fields_html(result.fields)}</td>"
        f'<td class="mono">{esc(f"{result.score:.4f}")}</td>'
        "</tr>"
        for index, result in enumerate(results, start=1)
    )
    return (
        f'<div class="card section"><h2>{heading}</h2>'
        f'<p class="small">{digits(lang, len(results))} {tr(lang, "نتیجه", "results")}</p>'
        f'<table class="dash"><thead><tr><th>#</th>'
        f"<th>{tr(lang, 'شناسه بیرونی', 'External ID')}</th>"
        f"<th>{tr(lang, 'فیلدها', 'Fields')}</th>"
        f"<th>{tr(lang, 'امتیاز', 'Score')}</th></tr></thead>"
        f"<tbody>{rows}</tbody></table></div>"
    )


def _verified_answer_html(answer: AnswerPayload, lang: str = "fa") -> str:
    if not answer.verification:
        return esc(answer.answer)
    labels = {
        "not_entailed": tr(lang, "پشتیبانی‌نشده", "Unsupported"),
        "contradicted": tr(lang, "تناقض با منبع", "Contradicts source"),
    }
    classes = {
        "not_entailed": "sentence sentence-unsupported",
        "contradicted": "sentence sentence-contradicted",
    }
    spans: list[str] = []
    seen: list[str] = []
    for item in answer.verification:
        verdict = item.get("verdict") if isinstance(item, dict) else None
        text = item.get("text", "") if isinstance(item, dict) else ""
        label = labels.get(verdict)
        if label is not None:
            if verdict not in seen:
                seen.append(verdict)
            spans.append(
                f'<span class="{classes[verdict]}" title="{esc(label)}">'
                f"{esc(text)}</span>"
            )
        else:
            spans.append(esc(text))
    legend = ""
    if seen:
        keys = "".join(
            f'<span class="verdict-key {"unsupported" if verdict == "not_entailed" else "contradicted"}">'
            f"{esc(labels[verdict])}</span>"
            for verdict in seen
        )
        legend = f'<div class="verdict-legend">{keys}</div>'
    return f'<div class="answer-verified">{" ".join(spans)}</div>{legend}'


def _answer_html(
    answer: AnswerPayload, *, rewritten_query: str | None, lang: str = "fa"
) -> str:
    cited_ids = {citation.id for citation in answer.citations}
    rows = "".join(
        "<tr>"
        f"<td>[{digits(lang, source.index)}]</td>"
        f'<td><span class="mono">{esc(source.external_id)}</span></td>'
        f"<td>{_fields_html(source.fields)}</td>"
        f"<td>{'✓' if source.id in cited_ids else '—'}</td>"
        "</tr>"
        for source in answer.sources
    )
    sources = (
        '<table class="dash"><thead><tr>'
        f"<th>{tr(lang, 'منبع', 'Source')}</th>"
        f"<th>{tr(lang, 'شناسه بیرونی', 'External ID')}</th>"
        f"<th>{tr(lang, 'فیلدها', 'Fields')}</th>"
        f"<th>{tr(lang, 'استناد', 'Cited')}</th></tr></thead>"
        f"<tbody>{rows}</tbody></table>"
        if rows
        else f'<p class="small">{tr(lang, "منبعی برای این پرسش پیدا نشد.", "No sources found for this question.")}</p>'
    )
    rewritten = (
        f'<p class="small">{tr(lang, "پرسش بازنویسی‌شده", "Rewritten question")}: {esc(rewritten_query)}</p>'
        if rewritten_query
        else ""
    )
    status = tr(
        lang,
        PLAYGROUND_STATUS_FA.get(answer.status, answer.status),
        PLAYGROUND_STATUS_EN.get(answer.status, answer.status),
    )
    return (
        '<div class="card section">'
        f"<h2>{esc(status)}</h2>"
        f'<p class="small">{tr(lang, "تولیدکننده", "Provider")}: {esc(answer.provider)}</p>'
        f"{rewritten}"
        f"{_verified_answer_html(answer, lang)}</div>"
        f'<div class="card section"><h2>{tr(lang, "منابع", "Sources")}</h2>{sources}</div>'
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
    lang: str = "fa",
) -> str:
    if not collections:
        form = (
            f'<p class="small">{tr(lang, "هنوز کالکشنی وجود ندارد.", "No collections yet.")} '
            f'<a href="/dashboard/collections">{tr(lang, "ابتدا کالکشن بسازید و داده وارد کنید", "Create a collection and import data first")}</a>.</p>'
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
            f"{esc(tr(lang, PLAYGROUND_MODES_FA[key], PLAYGROUND_MODES_EN[key]))}</option>"
            for key in PLAYGROUND_MODES_FA
        )
        hidden = (
            '<input type="hidden" name="conversation_id"'
            f' value="{esc(conversation_id)}">'
            if conversation_id
            else ""
        )
        form = f"""<form method="post" action="/dashboard/playground">
  {hidden}
  <label for="collection_id">{tr(lang, "کالکشن", "Collection")}</label>
  <select id="collection_id" name="collection_id">{options}</select>
  <label for="mode">{tr(lang, "حالت", "Mode")}</label>
  <select id="mode" name="mode">{mode_options}</select>
  <label for="query">{tr(lang, "پرسش", "Question")}</label>
  <input id="query" name="query" maxlength="2000" required value="{esc(query)}"
    placeholder="{tr(lang, "مثلاً رگولاتور پنج ولت", "e.g. 5V voltage regulator")}">
  <button type="submit">{tr(lang, "اجرا", "Run")}</button>
  <p class="small">{tr(lang, "پاسخ‌ها با تنظیمات «مدل‌های زبانی» این فضای کاری تولید می‌شوند. فیلدهای محرمانه در نتایج و منابع نمایش داده نمی‌شوند.", "Answers use this workspace's Language models settings. Restricted fields are not shown in results or sources.")}</p>
</form>"""
    title = tr(lang, "آزمایشگاه جست‌وجو و پرسش", "Search & chat playground")
    body = (
        _header(
            user,
            title,
            f"{tr(lang, 'فضای کاری', 'Workspace')}: {esc(user.workspace_name)}",
            lang,
        )
        + _banners(error=error)
        + f'<div class="card section"><h2>{tr(lang, "اجرای آزمایش", "Run a test")}</h2>{form}</div>'
    )
    if results is not None:
        body += _search_results_html(results, lang)
    if answer is not None:
        body += _answer_html(answer, rewritten_query=rewritten_query, lang=lang)
    return page_shell(title, body, lang=lang, next_path="/dashboard/playground")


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
    lang = resolve_lang(request)
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse(
            f"/login?next={quote(request.url.path)}", status_code=303
        )
    if not user.can("view_collections"):
        return forbidden_page(lang, "/dashboard/playground")
    return HTMLResponse(
        render_playground_page(
            user, list_collections(conn, user.workspace_id), lang=lang
        ),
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
    lang = resolve_lang(request)
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse(
            f"/login?next={quote(request.url.path)}", status_code=303
        )
    if not user.can("view_collections"):
        return forbidden_page(lang, "/dashboard/playground")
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
                lang=lang,
                **kwargs,
            ),
            status_code=status_code,
            headers={"Cache-Control": "no-store"},
        )

    if mode not in PLAYGROUND_MODES_FA:
        return page(
            error=tr(lang, "حالت اجرا نامعتبر است.", "Invalid run mode."),
            status_code=400,
        )
    try:
        collection_uuid = UUID(collection_raw)
    except ValueError:
        return page(
            error=tr(
                lang, "کالکشن انتخاب‌شده پیدا نشد.", "Selected collection not found."
            ),
            status_code=400,
        )
    collection = get_collection(conn, user.workspace_id, collection_uuid)
    if collection is None:
        return page(
            error=tr(
                lang, "کالکشن انتخاب‌شده پیدا نشد.", "Selected collection not found."
            ),
            status_code=400,
        )
    if not query:
        return page(
            error=tr(lang, "پرسش را وارد کنید.", "Enter a question."), status_code=400
        )
    if len(query) > 2000:
        return page(
            error=tr(
                lang,
                "پرسش بیش از حد طولانی است (حداکثر ۲۰۰۰ نویسه).",
                "Question is too long (maximum 2000 characters).",
            ),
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
            error=tr(
                lang,
                "سقف مصرف روزانه یا ماهانه این فضای کاری پر شده است.",
                "This workspace reached its daily or monthly spend limit.",
            ),
            status_code=429,
        )
    if conversation_raw:
        try:
            conversation_uuid = UUID(conversation_raw)
        except ValueError:
            return page(
                error=tr(
                    lang,
                    "گفت‌وگوی انتخاب‌شده پیدا نشد.",
                    "Selected conversation not found.",
                ),
                status_code=400,
            )
        conversation = get_conversation(
            conn, conversation_uuid, user.workspace_id, collection.id
        )
        if conversation is None:
            return page(
                error=tr(
                    lang,
                    "گفت‌وگوی انتخاب‌شده پیدا نشد.",
                    "Selected conversation not found.",
                ),
                status_code=400,
            )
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
        query,
        sources,
        messages,
        chain,
        on_trace=record_answer_usage,
        verifier=get_verifier(request),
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
CRAWLER_STATUS_EN = {"ok": "OK", "failed": "Failed"}
CRAWLER_NOTICES_FA = {
    "created": "منبع خزنده ساخته شد و کراول اولیه در صف قرار می‌گیرد.",
    "ran": "کراول فوری در صف قرار گرفت.",
    "active": "یک کراول برای این منبع در حال اجرا یا در صف است.",
    "toggled": "وضعیت فعال بودن منبع تغییر کرد.",
    "deleted": "منبع خزنده حذف شد.",
}
CRAWLER_NOTICES_EN = {
    "created": "Crawler source created; the first crawl is queued.",
    "ran": "Immediate crawl queued.",
    "active": "A crawl for this source is already queued or running.",
    "toggled": "Source enabled state changed.",
    "deleted": "Crawler source deleted.",
}


def _crawler_sources_table(
    sources: list[CrawlSource], *, can_manage: bool, lang: str = "fa"
) -> str:
    if not sources:
        return f'<p class="small">{tr(lang, "هنوز منبع خزنده‌ای تعریف نشده است.", "No crawler sources yet.")}</p>'
    rows = []
    for source in sources:
        status = tr(
            lang,
            CRAWLER_STATUS_FA.get(source.last_status or "", source.last_status or "—"),
            CRAWLER_STATUS_EN.get(source.last_status or "", source.last_status or "—"),
        )
        status_class = (
            "ok"
            if source.last_status == "ok"
            else ("bad" if source.last_status == "failed" else "")
        )
        actions = ""
        if can_manage:
            actions = f"""<form method="post" action="/dashboard/crawler/{source.id}/run" class="inline">
  <button type="submit" style="margin:0;padding:4px 9px;font-size:12px">{tr(lang, "اجرای فوری", "Run now")}</button>
</form>
<form method="post" action="/dashboard/crawler/{source.id}/toggle" class="inline">
  <button type="submit" style="margin:0;padding:4px 9px;font-size:12px;background:#64748b">
    {tr(lang, "غیرفعال‌سازی", "Disable") if source.enabled else tr(lang, "فعال‌سازی", "Enable")}
  </button>
</form>
<form method="post" action="/dashboard/crawler/{source.id}/delete" class="inline">
  <button type="submit" style="margin:0;padding:4px 9px;font-size:12px;background:#b91c1c">{tr(lang, "حذف", "Delete")}</button>
</form>"""
        rows.append(
            "<tr>"
            f"<td>{esc(source.collection_name)}</td>"
            f'<td><span class="mono" dir="ltr">{esc(source.start_url)}</span></td>'
            f"<td>{digits(lang, source.schedule_minutes)} {tr(lang, 'دقیقه', 'min')}</td>"
            f"<td>{tr(lang, 'فعال', 'Enabled') if source.enabled else tr(lang, 'غیرفعال', 'Disabled')}</td>"
            f"<td>{_dt(source.next_run_at, lang)}</td>"
            f"<td>{_dt(source.last_run_at, lang)}</td>"
            f'<td class="{status_class}">{esc(status)}'
            + (
                f" · {digits(lang, source.last_pages)} "
                + tr(
                    lang,
                    "صفحه",
                    "page" if source.last_pages == 1 else "pages",
                )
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
        f"<th>{tr(lang, 'کالکشن', 'Collection')}</th>"
        f"<th>{tr(lang, 'نشانی شروع', 'Start URL')}</th>"
        f"<th>{tr(lang, 'بازه', 'Interval')}</th>"
        f"<th>{tr(lang, 'فعال', 'Enabled')}</th>"
        f"<th>{tr(lang, 'اجرای بعدی', 'Next run')}</th>"
        f"<th>{tr(lang, 'آخرین اجرا', 'Last run')}</th>"
        f"<th>{tr(lang, 'وضعیت', 'Status')}</th>"
        f"<th>{tr(lang, 'خطا', 'Error')}</th>"
        f"<th>{tr(lang, 'عملیات', 'Actions')}</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table>"
    )


def render_crawler_page(
    user: DashboardUser,
    collections: list[CollectionRow],
    sources: list[CrawlSource],
    *,
    notice: str | None = None,
    error: str | None = None,
    lang: str = "fa",
) -> str:
    can_manage = user.can("manage_collections")
    form = ""
    sep = tr(lang, "، ", ", ")
    if can_manage:
        if collections:
            options = "".join(
                f'<option value="{row.info.id}">{esc(row.info.name)}</option>'
                for row in collections
            )
            form = f"""<form method="post" action="/dashboard/crawler/sources" class="row">
  <div style="flex:1;min-width:170px">
    <label for="collection_id">{tr(lang, "کالکشن", "Collection")}</label>
    <select id="collection_id" name="collection_id">{options}</select>
  </div>
  <div style="flex:2;min-width:230px">
    <label for="start_url">{tr(lang, "نشانی شروع سایت", "Site start URL")}</label>
    <input id="start_url" name="start_url" type="url" required
      placeholder="https://example.com" dir="ltr">
  </div>
  <div style="flex:0 0 150px">
    <label for="schedule_minutes">{tr(lang, "بازهٔ همگام‌سازی (دقیقه)", "Sync interval (minutes)")}</label>
    <input id="schedule_minutes" name="schedule_minutes" type="number"
      min="1" max="10080" value="60" required>
  </div>
  <button type="submit" style="margin-top:28px">{tr(lang, "افزودن منبع", "Add source")}</button>
</form>
<p class="small">{tr(lang, "فیلدهای", "Fields")} <span class="mono">url</span>{sep}<span class="mono">title</span> {tr(lang, "و", "and")}
<span class="mono">content</span> {tr(lang, "به‌طور خودکار در کالکشن ساخته می‌شوند. نشانی‌های غیرعمومی (localhost، شبکه‌های داخلی و لینک‌های محلی) مسدود هستند.", "are created automatically in the collection. Non-public addresses (localhost, internal networks and local links) are blocked.")}</p>"""
        else:
            form = (
                f'<p class="small">{tr(lang, "ابتدا یک", "First create a")} '
                f'<a href="/dashboard/collections">{tr(lang, "کالکشن", "collection")}</a> '
                f"{tr(lang, 'بسازید.', '.')}</p>"
            )
    title = tr(lang, "خزنده وب", "Website crawler")
    body = (
        _header(
            user,
            title,
            f"{tr(lang, 'فضای کاری', 'Workspace')}: {esc(user.workspace_name)}",
            lang,
        )
        + _banners(notice=notice, error=error)
        + f'<div class="card section"><h2>{tr(lang, "افزودن منبع خزنده", "Add crawler source")}</h2>{form}</div>'
        + f'<div class="card section"><h2>{tr(lang, "منابع خزنده", "Crawler sources")}</h2>'
        + _crawler_sources_table(sources, can_manage=can_manage, lang=lang)
        + f'<p class="small">{tr(lang, "کراول‌ها از sitemap (یا robots.txt) استفاده می‌کنند و در نبود آن پیوندهای داخلی همان میزبان را دنبال می‌کنند. تغییر نکردن صفحه باعث نمایه‌سازی دوباره نمی‌شود.", "Crawls use the sitemap (or robots.txt) and fall back to internal links on the same host. Unchanged pages are not re-indexed.")}</p></div>'
    )
    return page_shell(title, body, lang=lang, next_path="/dashboard/crawler")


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
    lang = resolve_lang(request)
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse(
            f"/login?next={quote(request.url.path)}", status_code=303
        )
    if not user.can("view_collections"):
        return forbidden_page(lang, "/dashboard/crawler")
    notice_keys = [
        key for key in CRAWLER_NOTICES_FA if request.query_params.get(key) == "1"
    ]
    notice = None
    if notice_keys:
        key = notice_keys[0]
        notice = tr(lang, CRAWLER_NOTICES_FA[key], CRAWLER_NOTICES_EN[key])
    return HTMLResponse(
        render_crawler_page(
            user,
            list_collections(conn, user.workspace_id),
            list_crawl_sources(conn, user.workspace_id),
            notice=notice,
            lang=lang,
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
    lang = resolve_lang(request)
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse(
            f"/login?next={quote(request.url.path)}", status_code=303
        )
    if not user.can("manage_collections"):
        return forbidden_page(lang, "/dashboard/crawler")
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
                lang=lang,
            ),
            status_code=400,
            headers={"Cache-Control": "no-store"},
        )

    try:
        collection_id = UUID(collection_raw)
    except ValueError:
        return page(
            tr(lang, "کالکشن انتخاب‌شده پیدا نشد.", "Selected collection not found.")
        )
    try:
        schedule_minutes = int(schedule_raw)
    except ValueError:
        return page(
            tr(
                lang,
                "بازهٔ همگام‌سازی باید یک عدد صحیح بین ۱ تا ۱۰۰۸۰ دقیقه باشد.",
                "Sync interval must be an integer between 1 and 10080 minutes.",
            )
        )
    try:
        create_crawl_source(
            conn,
            user.workspace_id,
            collection_id,
            start_url,
            schedule_minutes,
            lang,
        )
    except LookupError:
        return _render_not_found(
            tr(lang, "کالکشن انتخاب‌شده پیدا نشد.", "Selected collection not found."),
            lang,
            "/dashboard/crawler",
        )
    except CrawlError:
        return page(
            tr(
                lang,
                "نشانی سایت باید یک نشانی عمومی http یا https باشد؛ "
                "نشانی‌های محلی و شبکهٔ داخلی مجاز نیستند.",
                "The site URL must be a public http or https address; local "
                "and internal network addresses are not allowed.",
            )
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
    lang = resolve_lang(request)
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse(
            f"/login?next={quote(request.url.path)}", status_code=303
        )
    if not user.can("manage_collections"):
        return forbidden_page(lang, "/dashboard/crawler")
    try:
        queued = enqueue_crawl_source_now(conn, user.workspace_id, source_id)
    except LookupError:
        return _render_not_found(
            tr(lang, "منبع خزنده پیدا نشد.", "Crawler source not found."),
            lang,
            "/dashboard/crawler",
        )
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
    lang = resolve_lang(request)
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse(
            f"/login?next={quote(request.url.path)}", status_code=303
        )
    if not user.can("manage_collections"):
        return forbidden_page(lang, "/dashboard/crawler")
    if toggle_crawl_source(conn, user.workspace_id, source_id) is None:
        return _render_not_found(
            tr(lang, "منبع خزنده پیدا نشد.", "Crawler source not found."),
            lang,
            "/dashboard/crawler",
        )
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
    lang = resolve_lang(request)
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse(
            f"/login?next={quote(request.url.path)}", status_code=303
        )
    if not user.can("manage_collections"):
        return forbidden_page(lang, "/dashboard/crawler")
    if not delete_crawl_source(conn, user.workspace_id, source_id):
        return _render_not_found(
            tr(lang, "منبع خزنده پیدا نشد.", "Crawler source not found."),
            lang,
            "/dashboard/crawler",
        )
    return RedirectResponse("/dashboard/crawler?deleted=1", status_code=303)
