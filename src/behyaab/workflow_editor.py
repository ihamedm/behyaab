"""Workflow dashboard pages, visual editor, validation and versioning (P9.5/P9.6).

The React Flow editor bundle is served from ``static/workflows/`` and talks to
the JSON endpoints here using the dashboard session cookie. Validation uses
the same ``collect_validation_issues`` function as create/publish/run. Drafts
are stored separately in ``workflows.draft_json`` and may be invalid; only a
valid publish increments ``current_version`` and writes an immutable version.
Test runs execute through the shared runtime, record a workflow run and never
change versions.
"""

from __future__ import annotations

import copy
import json
import logging
import uuid
from typing import Annotated, Any
from urllib.parse import parse_qs

import psycopg
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from behyaab.auth import (
    COOKIE_NAME,
    DashboardUser,
    esc,
    forbidden_page,
    page_shell,
    resolve_session,
)
from behyaab.db import get_db
from behyaab.i18n import digits, resolve_lang, tr
from behyaab.workflow_runtime import run_workflow_and_record
from behyaab.workflow_templates import (
    create_workflow_from_template,
    list_workflow_templates,
)
from behyaab.workflows import (
    DEFAULT_MAX_RESULTS,
    DEFAULT_WORKFLOW_TIMEOUT_MS,
    WorkflowIssue,
    WorkflowValidationError,
    collect_validation_issues,
    create_workflow,
    get_workflow,
    get_workflow_draft,
    get_workflow_statistics,
    get_workflow_version,
    list_workflow_runs,
    list_workflow_versions,
    list_workflows,
    save_workflow_draft,
    update_workflow,
)

logger = logging.getLogger("behyaab.workflow_editor")

router = APIRouter(tags=["dashboard workflows"], include_in_schema=False)

MAX_EDITOR_JSON_BYTES = 256 * 1024

_ISSUE_MESSAGES_FA = {
    "condition_ports": "گرهٔ شرط باید دقیقاً یک خروجی true و یک خروجی false داشته باشد.",
    "config_type": "پیکربندی گره باید یک شیء JSON باشد.",
    "cycle": "گردش‌کار حلقه دارد؛ گراف باید بدون چرخه باشد.",
    "duplicate_id": "شناسه تکراری است.",
    "entry": "گرهٔ شروع باید به گرهٔ ورودی اشاره کند.",
    "input_count": "گردش‌کار باید دقیقاً یک گرهٔ ورودی داشته باشد.",
    "invalid_id": "شناسه نامعتبر است.",
    "invalid_port": "پورت خروجی برای این گره معتبر نیست.",
    "invalid_target": "گرهٔ ورودی نمی‌تواند یال ورودی داشته باشد.",
    "invalid_type": "نوع گره ناشناخته است.",
    "invalid_value": "مقدار نامعتبر است.",
    "length": "طول مقدار مجاز نیست.",
    "limit": "به سقف مجاز رسیده‌اید.",
    "missing_input": "این گره یال ورودی ندارد.",
    "multiple_inputs": "هر گره حداکثر یک یال ورودی می‌تواند داشته باشد.",
    "multiple_outputs": "فقط گرهٔ شرط می‌تواند دو یال خروجی داشته باشد.",
    "non_terminal_leaf": "برگ پایانی باید گرهٔ پاسخ باشد.",
    "ownership": "این مقدار با فضای کاری یا کالکشن گردش‌کار هم‌خوان نیست.",
    "range": "مقدار خارج از بازهٔ مجاز است.",
    "reply_count": "گردش‌کار باید حداقل یک گرهٔ پاسخ داشته باشد.",
    "reply_outgoing": "گرهٔ پاسخ نمی‌تواند یال خروجی داشته باشد.",
    "required": "این فیلد الزامی است.",
    "template_path": "مسیر قالب {{ }} نامعتبر است یا به گرهٔ ناشناخته اشاره می‌کند.",
    "template_root": "ریشهٔ قالب مجاز نیست.",
    "template_syntax": "نحو قالب {{ }} نامعتبر است.",
    "type": "نوع مقدار نامعتبر است.",
    "unknown_config_key": "کلید پیکربندی برای این نوع گره شناخته‌شده نیست.",
    "unknown_key": "کلید ناشناخته است.",
    "unknown_node": "گرهٔ مبدأ یا مقصد یال وجود ندارد.",
    "unreachable": "این گره از گرهٔ ورودی قابل دسترسی نیست.",
    "unsupported_version": "نسخهٔ اسکیمای گردش‌کار پشتیبانی نمی‌شود.",
    "uuid": "شناسه باید یک UUID معتبر باشد.",
}


def localize_issues(issues: list[WorkflowIssue], lang: str) -> list[dict[str, str]]:
    return [
        {
            "path": issue.path,
            "code": issue.code,
            "message": tr(
                lang,
                _ISSUE_MESSAGES_FA.get(issue.code, issue.message),
                issue.message,
            ),
        }
        for issue in issues
    ]


def validate_for_workspace(
    conn: psycopg.Connection,
    workspace_id: uuid.UUID,
    definition: Any,
    *,
    expected_collection_id: uuid.UUID | None = None,
) -> list[WorkflowIssue]:
    """Run the shared validator plus workspace/collection ownership checks."""
    issues = collect_validation_issues(
        definition,
        expected_workspace_id=workspace_id,
        expected_collection_id=expected_collection_id,
    )
    if not isinstance(definition, dict):
        return issues
    has_collection_issue = any(
        issue.path == "collection_id" and issue.code in ("uuid", "ownership")
        for issue in issues
    )
    if has_collection_issue:
        return issues
    try:
        collection_id = uuid.UUID(str(definition.get("collection_id")))
    except (ValueError, TypeError, AttributeError):
        issues.append(WorkflowIssue("collection_id", "uuid", "must be a valid UUID"))
        return issues
    row = conn.execute(
        "SELECT 1 FROM collections WHERE id = %s AND workspace_id = %s",
        (collection_id, workspace_id),
    ).fetchone()
    if row is None:
        issues.append(
            WorkflowIssue(
                "collection_id",
                "ownership",
                "collection does not belong to workspace",
            )
        )
    return issues


def _can_view(user: DashboardUser) -> bool:
    return user.can("view_workflows") or user.can("manage_workflows")


def _json_error(status_code: int, detail: str) -> JSONResponse:
    return JSONResponse(
        {"detail": detail},
        status_code=status_code,
        headers={"Cache-Control": "no-store"},
    )


def _definition_from_payload(payload: Any) -> Any:
    if isinstance(payload, dict) and "definition" in payload:
        return payload["definition"]
    return payload


def _reject_json_constant(value: str) -> Any:
    raise ValueError(f"invalid JSON constant: {value}")


async def _read_json(request: Request) -> Any:
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_EDITOR_JSON_BYTES:
            raise ValueError("payload too large")
        chunks.append(chunk)
    try:
        return json.loads(
            b"".join(chunks).decode("utf-8"),
            parse_constant=_reject_json_constant,
        )
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError("invalid JSON body") from exc


def _normalized_for_version(
    definition: dict[str, Any],
    workflow: dict[str, Any],
    workspace_id: uuid.UUID,
) -> dict[str, Any]:
    normalized = copy.deepcopy(definition)
    normalized["id"] = workflow["id"]
    normalized["workspace_id"] = str(workspace_id)
    normalized["collection_id"] = workflow["collection_id"]
    normalized["version"] = int(workflow["current_version"]) + 1
    return normalized


def _starter_definition(
    workspace_id: uuid.UUID,
    collection_id: uuid.UUID,
    name: str,
    lang: str,
) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "workspace_id": str(workspace_id),
        "collection_id": str(collection_id),
        "name": name,
        "description": "",
        "enabled": True,
        "version": 1,
        "entry": "n_input",
        "limits": {
            "timeout_ms": DEFAULT_WORKFLOW_TIMEOUT_MS,
            "max_steps": 16,
            "max_results": DEFAULT_MAX_RESULTS,
        },
        "nodes": [
            {
                "id": "n_input",
                "type": "input",
                "label": tr(lang, "ورودی", "Input"),
                "config": {},
            },
            {
                "id": "n_reply",
                "type": "reply",
                "label": tr(lang, "پاسخ نهایی", "Final reply"),
                "config": {"format": "auto"},
            },
        ],
        "edges": [
            {
                "id": "e1",
                "source": "n_input",
                "source_port": "out",
                "target": "n_reply",
                "target_port": "in",
            }
        ],
        "ui": {
            "positions": {
                "n_input": {"x": 80, "y": 160},
                "n_reply": {"x": 420, "y": 160},
            },
            "zoom": 1,
        },
        "metadata": {},
    }


def _list_collections(
    conn: psycopg.Connection, workspace_id: uuid.UUID
) -> list[tuple[uuid.UUID, str]]:
    rows = conn.execute(
        "SELECT id, name FROM collections WHERE workspace_id = %s ORDER BY name, id",
        (workspace_id,),
    ).fetchall()
    return [(row[0], row[1]) for row in rows]


def _not_found_page(lang: str, *, title: str | None = None) -> HTMLResponse:
    title = title or tr(lang, "گردش‌کار یافت نشد", "Workflow not found")
    body = (
        f"<h1>{esc(title)}</h1>"
        f'<p><a href="/dashboard/workflows">{tr(lang, "بازگشت به گردش‌کارها", "Back to workflows")}</a></p>'
    )
    return HTMLResponse(
        page_shell(title, body, lang=lang, next_path="/dashboard/workflows"),
        status_code=404,
        headers={"Cache-Control": "no-store"},
    )


def render_workflows_list(
    user: DashboardUser,
    workflows: list[dict[str, Any]],
    collections: list[tuple[uuid.UUID, str]],
    *,
    lang: str = "fa",
    error: str | None = None,
) -> str:
    collection_names = {str(cid): name for cid, name in collections}
    rows = "".join(
        "<tr>"
        f'<td><a href="/dashboard/workflows/{esc(item["id"])}">'
        f"{esc(item['name'])}</a></td>"
        f"<td>{esc(collection_names.get(str(item['collection_id']), '—'))}</td>"
        f'<td class="num">v{digits(lang, item["current_version"])}</td>'
        f"<td>{tr(lang, 'فعال', 'Enabled') if item['enabled'] else tr(lang, 'غیرفعال', 'Disabled')}</td>"
        f'<td class="num ltr">{esc(item["updated_at"].strftime("%Y-%m-%d %H:%M"))}</td>'
        "</tr>"
        for item in workflows
    )
    if rows:
        table_html = (
            '<div class="table-wrap"><table class="dash"><thead><tr>'
            f"<th>{tr(lang, 'نام', 'Name')}</th>"
            f"<th>{tr(lang, 'کالکشن', 'Collection')}</th>"
            f"<th>{tr(lang, 'نسخه', 'Version')}</th>"
            f"<th>{tr(lang, 'وضعیت', 'Status')}</th>"
            f"<th>{tr(lang, 'آخرین به‌روزرسانی', 'Updated')}</th>"
            f"</tr></thead><tbody>{rows}</tbody></table></div>"
        )
    else:
        table_html = f'<p class="small">{tr(lang, "هنوز گردش‌کاری ساخته نشده است.", "No workflows yet.")}</p>'
    new_card = ""
    templates_card = ""
    if user.can("manage_workflows"):
        if collections:
            options = "".join(
                f'<option value="{esc(cid)}">{esc(name)}</option>'
                for cid, name in collections
            )
            new_card = f"""<div class="card section">
  <h2>{tr(lang, "گردش‌کار جدید", "New workflow")}</h2>
  <p class="small">{tr(lang, "یک گردش‌کار ساده با گره‌های ورودی و پاسخ ساخته می‌شود و می‌توانید آن را در ویرایشگر گرافیکی تغییر دهید.", "Creates a simple input → reply workflow that you can edit on the visual canvas.")}</p>
  <form method="post" action="/dashboard/workflows" class="row">
    <div style="flex:1;min-width:190px">
      <label for="workflow_name">{tr(lang, "نام گردش‌کار", "Workflow name")}</label>
      <input id="workflow_name" name="name" required maxlength="120"
        placeholder="{tr(lang, "جست‌وجوی فروشگاه", "Store search")}">
    </div>
    <div style="flex:1;min-width:190px">
      <label for="workflow_collection">{tr(lang, "کالکشن", "Collection")}</label>
      <select id="workflow_collection" name="collection_id" required>{options}</select>
    </div>
    <button type="submit" style="margin-top:28px">{tr(lang, "ساخت و ویرایش", "Create & edit")}</button>
  </form>
</div>"""
            template_items = "".join(
                f"""<div class="section" style="border-top:1px solid var(--border-subtle);padding-top:var(--sp-4)">
  <h3 style="margin:0 0 var(--sp-1)">{esc(item["name"])}</h3>
  <p class="small">{esc(item["description"])}</p>
  <form method="post" action="/dashboard/workflows/templates/{esc(item["id"])}" class="row">
    <div style="flex:1;min-width:190px">
      <label>{tr(lang, "نام گردش‌کار", "Workflow name")}
        <input name="name" value="{esc(item["name"])}" required maxlength="120">
      </label>
    </div>
    <div style="flex:1;min-width:190px">
      <label>{tr(lang, "کالکشن", "Collection")}
        <select name="collection_id" required>{options}</select>
      </label>
    </div>
    <button type="submit" style="margin-top:28px">{tr(lang, "استفاده از قالب", "Use template")}</button>
  </form>
</div>"""
                for item in list_workflow_templates(lang)
            )
            templates_card = f"""<div class="card section">
  <h2>{tr(lang, "قالب‌های آماده", "Templates")}</h2>
  <p class="small">{tr(lang, "قالب‌های دمو را در کالکشن خود کپی کنید و در ویرایشگر گرافیکی تغییر دهید.", "Copy a demo workflow template into your collection and edit it on the visual canvas.")}</p>
  {template_items}
</div>"""
        else:
            new_card = f"""<div class="card section">
  <h2>{tr(lang, "گردش‌کار جدید", "New workflow")}</h2>
  <p class="small">{tr(lang, "برای ساخت گردش‌کار ابتدا یک کالکشن بسازید.", "Create a collection before adding a workflow.")}</p>
</div>"""
    error_html = f'<div class="error" role="alert">{esc(error)}</div>' if error else ""
    title = tr(lang, "گردش‌کارها", "Workflows")
    body = f"""<header>
  <div>
    <h1>{esc(title)}</h1>
    <div class="meta">{esc(user.workspace_name)} · <a href="/dashboard">{tr(lang, "بازگشت به داشبورد", "Back to dashboard")}</a></div>
  </div>
  <form method="post" action="/logout">
    <button class="logout" type="submit">{tr(lang, "خروج", "Sign out")}</button>
  </form>
</header>
{error_html}
<div class="card">
  <h2>{tr(lang, "گردش‌کارهای فضای کاری", "Workspace workflows")}</h2>
  <p class="small">{tr(lang, "ویرایشگر گرافیکی گردش‌کارها با اعتبارسنجی زنده و پیش‌نویس.", "Visual workflow editor with live validation and drafts.")}</p>
  {table_html}
</div>
{new_card}
{templates_card}"""
    return page_shell(
        title, body, lang=lang, next_path="/dashboard/workflows", user=user, active="/dashboard/workflows"
    )


def _safe_json_for_script(value: Any) -> str:
    return (
        json.dumps(value, ensure_ascii=False)
        .replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
    )


def render_workflow_editor_page(
    user: DashboardUser,
    workflow: dict[str, Any],
    definition: dict[str, Any],
    *,
    has_draft: bool,
    lang: str = "fa",
) -> str:
    can_manage = user.can("manage_workflows")
    data = {
        "workflowId": workflow["id"],
        "definition": definition,
        "lang": lang,
        "canManage": can_manage,
        "hasDraft": has_draft,
        "endpoints": {
            "validate": "/dashboard/workflows/validate",
            "draft": f"/dashboard/workflows/{workflow['id']}/draft",
            "publish": f"/dashboard/workflows/{workflow['id']}/publish",
            "testRun": f"/dashboard/workflows/{workflow['id']}/test-run",
        },
        "versionsUrl": f"/dashboard/workflows/{workflow['id']}/versions",
        "publishedVersion": workflow["current_version"],
    }
    title = tr(lang, "ویرایشگر گردش‌کار", "Workflow editor")
    body = f"""<link rel="stylesheet" href="/static/workflows/editor.css">
<div id="workflow-editor-root" class="wf-root">
  <p class="small">{tr(lang, "ویرایشگر گرافیکی در حال بارگذاری است…", "Loading the visual editor…")}</p>
</div>
<noscript>
  <p class="error">{tr(lang, "برای استفاده از ویرایشگر گرافیکی جاوااسکریپت را فعال کنید.", "Enable JavaScript to use the visual editor.")}</p>
</noscript>
<script type="application/json" id="workflow-editor-data">{_safe_json_for_script(data)}</script>
<script type="module" src="/static/workflows/editor.js"></script>"""
    return page_shell(
        title,
        body,
        lang=lang,
        next_path=f"/dashboard/workflows/{workflow['id']}",
        user=user,
        active="/dashboard/workflows",
    )


@router.get("/dashboard/workflows", response_class=HTMLResponse, response_model=None)
def workflows_list(
    request: Request,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> HTMLResponse | RedirectResponse:
    lang = resolve_lang(request)
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse("/login?next=/dashboard/workflows", status_code=303)
    if not _can_view(user):
        return forbidden_page(lang, "/dashboard/workflows")
    return HTMLResponse(
        render_workflows_list(
            user,
            list_workflows(conn, user.workspace_id),
            _list_collections(conn, user.workspace_id),
            lang=lang,
        ),
        headers={"Cache-Control": "no-store"},
    )


@router.post("/dashboard/workflows", response_class=HTMLResponse, response_model=None)
async def create_workflow_page(
    request: Request,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> HTMLResponse | RedirectResponse:
    lang = resolve_lang(request)
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse("/login?next=/dashboard/workflows", status_code=303)
    if not user.can("manage_workflows"):
        return forbidden_page(lang, "/dashboard/workflows")
    raw = (await request.body()).decode("utf-8", errors="replace")
    form = parse_qs(raw, keep_blank_values=True)
    name = (form.get("name") or [""])[0].strip()
    error: str | None = None
    collection_id: uuid.UUID | None = None
    try:
        collection_id = uuid.UUID((form.get("collection_id") or [""])[0])
    except ValueError:
        error = tr(
            lang, "کالکشن انتخاب‌شده معتبر نیست.", "Selected collection is invalid."
        )
    if error is None and collection_id is not None:
        definition = _starter_definition(user.workspace_id, collection_id, name, lang)
        try:
            with conn.transaction():
                created = create_workflow(
                    conn,
                    user.workspace_id,
                    collection_id,
                    definition,
                    created_by=user.id,
                )
        except LookupError:
            error = tr(
                lang,
                "کالکشن در این فضای کاری یافت نشد.",
                "Collection was not found in this workspace.",
            )
        except psycopg.errors.UniqueViolation:
            error = tr(
                lang,
                "گردش‌کاری با این نام از قبل وجود دارد.",
                "A workflow with this name already exists.",
            )
        except WorkflowValidationError as exc:
            issues = localize_issues(list(exc.issues), lang)
            error = "; ".join(
                f"{issue['path']}: {issue['message']}"
                if issue["path"]
                else issue["message"]
                for issue in issues[:5]
            )
        else:
            response = RedirectResponse(
                f"/dashboard/workflows/{created['id']}", status_code=303
            )
            response.headers["Cache-Control"] = "no-store"
            return response
    if error is None:
        error = tr(lang, "ساخت گردش‌کار ممکن نشد.", "Workflow could not be created.")
    return HTMLResponse(
        render_workflows_list(
            user,
            list_workflows(conn, user.workspace_id),
            _list_collections(conn, user.workspace_id),
            lang=lang,
            error=error,
        ),
        status_code=400,
        headers={"Cache-Control": "no-store"},
    )


@router.post(
    "/dashboard/workflows/templates/{template_id}",
    response_class=HTMLResponse,
    response_model=None,
)
async def create_workflow_from_template_page(
    template_id: str,
    request: Request,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> HTMLResponse | RedirectResponse:
    lang = resolve_lang(request)
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse("/login?next=/dashboard/workflows", status_code=303)
    if not user.can("manage_workflows"):
        return forbidden_page(lang, "/dashboard/workflows")
    template = next(
        (item for item in list_workflow_templates(lang) if item["id"] == template_id),
        None,
    )
    if template is None:
        return _not_found_page(
            lang, title=tr(lang, "قالب یافت نشد", "Template not found")
        )
    raw = (await request.body()).decode("utf-8", errors="replace")
    form = parse_qs(raw, keep_blank_values=True)
    name = (form.get("name") or [""])[0].strip() or template["name"]
    error: str | None = None
    collection_id: uuid.UUID | None = None
    try:
        collection_id = uuid.UUID((form.get("collection_id") or [""])[0])
    except ValueError:
        error = tr(
            lang, "کالکشن انتخاب‌شده معتبر نیست.", "Selected collection is invalid."
        )
    if error is None and collection_id is not None:
        try:
            with conn.transaction():
                created = create_workflow_from_template(
                    conn,
                    user.workspace_id,
                    collection_id,
                    template_id,
                    name=name,
                    created_by=user.id,
                    lang=lang,
                )
        except LookupError:
            error = tr(
                lang,
                "کالکشن در این فضای کاری یافت نشد.",
                "Collection was not found in this workspace.",
            )
        except psycopg.errors.UniqueViolation:
            error = tr(
                lang,
                "گردش‌کاری با این نام از قبل وجود دارد.",
                "A workflow with this name already exists.",
            )
        except WorkflowValidationError as exc:
            issues = localize_issues(list(exc.issues), lang)
            error = "; ".join(
                f"{issue['path']}: {issue['message']}"
                if issue["path"]
                else issue["message"]
                for issue in issues[:5]
            )
        else:
            response = RedirectResponse(
                f"/dashboard/workflows/{created['id']}", status_code=303
            )
            response.headers["Cache-Control"] = "no-store"
            return response
    if error is None:
        error = tr(lang, "ساخت گردش‌کار ممکن نشد.", "Workflow could not be created.")
    return HTMLResponse(
        render_workflows_list(
            user,
            list_workflows(conn, user.workspace_id),
            _list_collections(conn, user.workspace_id),
            lang=lang,
            error=error,
        ),
        status_code=400,
        headers={"Cache-Control": "no-store"},
    )


@router.get(
    "/dashboard/workflows/{workflow_id}",
    response_class=HTMLResponse,
    response_model=None,
)
def workflow_editor_page(
    workflow_id: str,
    request: Request,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> HTMLResponse | RedirectResponse:
    lang = resolve_lang(request)
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse(
            f"/login?next=/dashboard/workflows/{workflow_id}", status_code=303
        )
    if not _can_view(user):
        return forbidden_page(lang, f"/dashboard/workflows/{workflow_id}")
    try:
        wid = uuid.UUID(workflow_id)
    except ValueError:
        return _not_found_page(lang)
    workflow = get_workflow(conn, wid, user.workspace_id)
    if workflow is None:
        return _not_found_page(lang)
    draft = get_workflow_draft(conn, wid, user.workspace_id)
    definition = draft if draft is not None else workflow["definition"]
    if not isinstance(definition, dict):
        definition = {}
    return HTMLResponse(
        render_workflow_editor_page(
            user,
            workflow,
            definition,
            has_draft=draft is not None,
            lang=lang,
        ),
        headers={"Cache-Control": "no-store"},
    )


@router.post("/dashboard/workflows/validate", response_model=None)
async def validate_workflow_endpoint(
    request: Request,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> JSONResponse:
    lang = resolve_lang(request)
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return _json_error(401, tr(lang, "ابتدا وارد شوید.", "Please sign in first."))
    if not _can_view(user):
        return _json_error(
            403,
            tr(
                lang,
                "دسترسی مشاهدهٔ گردش‌کارها لازم است.",
                "Workflow view permission is required.",
            ),
        )
    try:
        payload = await _read_json(request)
    except (ValueError, UnicodeDecodeError):
        return _json_error(
            400, tr(lang, "بدنهٔ درخواست معتبر نیست.", "Invalid JSON body.")
        )
    definition = _definition_from_payload(payload)
    issues = validate_for_workspace(conn, user.workspace_id, definition)
    localized = localize_issues(issues, lang)
    return JSONResponse(
        {"valid": not issues, "issues": localized},
        headers={"Cache-Control": "no-store"},
    )


@router.post("/dashboard/workflows/{workflow_id}/draft", response_model=None)
async def save_draft_endpoint(
    workflow_id: str,
    request: Request,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> JSONResponse:
    lang = resolve_lang(request)
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return _json_error(401, tr(lang, "ابتدا وارد شوید.", "Please sign in first."))
    if not user.can("manage_workflows"):
        return _json_error(
            403,
            tr(
                lang,
                "دسترسی مدیریت گردش‌کارها لازم است.",
                "Workflow management permission is required.",
            ),
        )
    try:
        wid = uuid.UUID(workflow_id)
    except ValueError:
        return _json_error(404, tr(lang, "گردش‌کار یافت نشد.", "Workflow not found."))
    workflow = get_workflow(conn, wid, user.workspace_id)
    if workflow is None:
        return _json_error(404, tr(lang, "گردش‌کار یافت نشد.", "Workflow not found."))
    try:
        payload = await _read_json(request)
    except (ValueError, UnicodeDecodeError):
        return _json_error(
            400, tr(lang, "بدنهٔ درخواست معتبر نیست.", "Invalid JSON body.")
        )
    definition = _definition_from_payload(payload)
    if not isinstance(definition, dict):
        return _json_error(
            400,
            tr(
                lang,
                "تعریف گردش‌کار باید یک شیء JSON باشد.",
                "Definition must be a JSON object.",
            ),
        )
    with conn.transaction():
        saved = save_workflow_draft(conn, wid, user.workspace_id, definition)
    if saved is None:
        return _json_error(404, tr(lang, "گردش‌کار یافت نشد.", "Workflow not found."))
    issues = validate_for_workspace(
        conn,
        user.workspace_id,
        saved,
        expected_collection_id=uuid.UUID(workflow["collection_id"]),
    )
    return JSONResponse(
        {
            "saved": True,
            "valid": not issues,
            "version": workflow["current_version"],
            "issues": localize_issues(issues, lang),
        },
        headers={"Cache-Control": "no-store"},
    )


@router.post("/dashboard/workflows/{workflow_id}/publish", response_model=None)
async def publish_workflow_endpoint(
    workflow_id: str,
    request: Request,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> JSONResponse:
    lang = resolve_lang(request)
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return _json_error(401, tr(lang, "ابتدا وارد شوید.", "Please sign in first."))
    if not user.can("manage_workflows"):
        return _json_error(
            403,
            tr(
                lang,
                "دسترسی مدیریت گردش‌کارها لازم است.",
                "Workflow management permission is required.",
            ),
        )
    try:
        wid = uuid.UUID(workflow_id)
    except ValueError:
        return _json_error(404, tr(lang, "گردش‌کار یافت نشد.", "Workflow not found."))
    workflow = get_workflow(conn, wid, user.workspace_id)
    if workflow is None:
        return _json_error(404, tr(lang, "گردش‌کار یافت نشد.", "Workflow not found."))
    try:
        payload = await _read_json(request)
    except (ValueError, UnicodeDecodeError):
        return _json_error(
            400, tr(lang, "بدنهٔ درخواست معتبر نیست.", "Invalid JSON body.")
        )
    if isinstance(payload, dict) and "definition" in payload:
        definition = payload["definition"]
    else:
        definition = get_workflow_draft(conn, wid, user.workspace_id)
        if definition is None:
            definition = workflow["definition"]
    if not isinstance(definition, dict):
        return _json_error(
            400,
            tr(
                lang,
                "تعریف گردش‌کار باید یک شیء JSON باشد.",
                "Definition must be a JSON object.",
            ),
        )
    normalized = _normalized_for_version(definition, workflow, user.workspace_id)
    issues = validate_for_workspace(
        conn,
        user.workspace_id,
        normalized,
        expected_collection_id=uuid.UUID(workflow["collection_id"]),
    )
    if issues:
        return JSONResponse(
            {
                "published": False,
                "issues": localize_issues(issues, lang),
            },
            status_code=400,
            headers={"Cache-Control": "no-store"},
        )
    try:
        with conn.transaction():
            updated = update_workflow(
                conn,
                wid,
                user.workspace_id,
                definition,
                created_by=user.id,
            )
    except WorkflowValidationError as exc:
        return JSONResponse(
            {
                "published": False,
                "issues": localize_issues(list(exc.issues), lang),
            },
            status_code=400,
            headers={"Cache-Control": "no-store"},
        )
    except psycopg.errors.UniqueViolation:
        return _json_error(
            400,
            tr(
                lang,
                "گردش‌کاری با این نام از قبل وجود دارد.",
                "A workflow with this name already exists.",
            ),
        )
    if updated is None:
        return _json_error(404, tr(lang, "گردش‌کار یافت نشد.", "Workflow not found."))
    logger.info(
        "workflow published workflow_id=%s workspace_id=%s version=%s",
        wid,
        user.workspace_id,
        updated["current_version"],
    )
    return JSONResponse(
        {
            "published": True,
            "version": updated["current_version"],
            "definition": updated["definition"],
            "issues": [],
        },
        headers={"Cache-Control": "no-store"},
    )


def _render_trace_table(trace: list[dict[str, Any]], lang: str) -> str:
    if not trace:
        return f'<p class="small">{tr(lang, "گامی ثبت نشده است.", "No trace steps recorded.")}</p>'
    rows = []
    for entry in trace:
        status = str(entry.get("status") or "")
        badge = {
            "ok": "badge-done",
            "error": "badge-blocked",
            "skipped": "badge-wait",
        }.get(status, "badge-info")
        error_text = ""
        if entry.get("error_code"):
            error_text = f"{esc(entry.get('error_code'))}: {esc(entry.get('error_message') or '')}"
        rows.append(
            "<tr>"
            f'<td class="ltr">{esc(entry.get("node_id") or "")}</td>'
            f'<td class="ltr">{esc(entry.get("type") or "")}</td>'
            f'<td><span class="badge {badge} ltr">{esc(status)}</span></td>'
            f'<td class="num">{esc(digits(lang, round(float(entry.get("duration_ms") or 0.0), 1)))} ms</td>'
            f'<td class="num">{esc(digits(lang, int(entry.get("output_bytes") or 0)))}</td>'
            f'<td class="ltr">{esc(entry.get("output_summary") or "")}</td>'
            f'<td class="ltr">{error_text}</td>'
            "</tr>"
        )
    return (
        '<div class="table-wrap"><table class="dash"><thead><tr>'
        f"<th>{tr(lang, 'گره', 'Node')}</th>"
        f"<th>{tr(lang, 'نوع', 'Type')}</th>"
        f"<th>{tr(lang, 'وضعیت', 'Status')}</th>"
        f"<th>{tr(lang, 'زمان', 'Duration')}</th>"
        f"<th>{tr(lang, 'بایت خروجی', 'Output bytes')}</th>"
        f"<th>{tr(lang, 'خلاصه', 'Summary')}</th>"
        f"<th>{tr(lang, 'خطا', 'Error')}</th>"
        f"</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"
    )


def _workflow_stats_html(stats: dict[str, Any] | None, lang: str) -> str:
    window_days = int((stats or {}).get("window_days") or 30)
    if not stats or not stats.get("total_runs"):
        return (
            f'<p class="small">'
            f"{tr(lang, f'در {digits(lang, window_days)} روز گذشته اجرایی ثبت نشده است.', f'No runs recorded in the last {window_days} days.')}"
            f"</p>"
        )

    def duration(value: Any) -> str:
        return "—" if value is None else digits(lang, f"{float(value):.1f}")

    rate = stats.get("success_rate")
    if rate is None:
        rate_text = "—"
    elif lang == "fa":
        rate_text = f"{digits(lang, f'{float(rate):.1f}')}٪"
    else:
        rate_text = f"{digits(lang, f'{float(rate):.1f}')}%"
    last_run = stats.get("last_run_at")
    last_run_text = (
        digits(lang, last_run.strftime("%Y-%m-%d %H:%M"))
        if last_run is not None
        else "—"
    )
    summary = f"""<dl>
  <dt>{tr(lang, "اجراها", "Runs")}</dt><dd>{digits(lang, int(stats["total_runs"]))}</dd>
  <dt>{tr(lang, "موفق / ناموفق", "Successful / failed")}</dt><dd>{digits(lang, int(stats.get("ok_runs") or 0))} / {digits(lang, int(stats.get("error_runs") or 0))}</dd>
  <dt>{tr(lang, "نرخ موفقیت", "Success rate")}</dt><dd>{esc(rate_text)}</dd>
  <dt>{tr(lang, "میانگین زمان (ms)", "Average duration (ms)")}</dt><dd>{esc(duration(stats.get("average_ms")))}</dd>
  <dt>{tr(lang, "P95 زمان (ms)", "P95 duration (ms)")}</dt><dd>{esc(duration(stats.get("p95_ms")))}</dd>
  <dt>{tr(lang, "آخرین اجرا", "Last run")}</dt><dd class="ltr">{esc(last_run_text)}</dd>
</dl>"""
    version_rows = []
    for row in stats.get("versions") or []:
        last = row.get("last_run_at")
        version_rows.append(
            "<tr>"
            f'<td class="num">v{digits(lang, int(row["version"]))}</td>'
            f'<td class="num">{digits(lang, int(row["total_runs"]))}</td>'
            f'<td class="num">{digits(lang, int(row["ok_runs"]))}</td>'
            f'<td class="num">{digits(lang, int(row["error_runs"]))}</td>'
            f'<td class="num">{esc(duration(row.get("average_ms")))}</td>'
            f'<td class="ltr">{esc(digits(lang, last.strftime("%Y-%m-%d %H:%M")) if last is not None else "—")}</td>'
            "</tr>"
        )
    versions_table = (
        '<div class="table-wrap"><table class="dash"><thead><tr>'
        f"<th>{tr(lang, 'نسخه', 'Version')}</th>"
        f"<th>{tr(lang, 'اجراها', 'Runs')}</th>"
        f"<th>{tr(lang, 'موفق', 'OK')}</th>"
        f"<th>{tr(lang, 'ناموفق', 'Errors')}</th>"
        f"<th>{tr(lang, 'میانگین (ms)', 'Average (ms)')}</th>"
        f"<th>{tr(lang, 'آخرین اجرا', 'Last run')}</th>"
        f"</tr></thead><tbody>{''.join(version_rows)}</tbody></table></div>"
        if version_rows
        else ""
    )
    return summary + versions_table


def render_workflow_versions_page(
    user: DashboardUser,
    workflow: dict[str, Any],
    versions: list[dict[str, Any]],
    runs: list[dict[str, Any]],
    *,
    lang: str = "fa",
    stats: dict[str, Any] | None = None,
    selected_version: dict[str, Any] | None = None,
    notice: str | None = None,
    error: str | None = None,
) -> str:
    workflow_id = workflow["id"]
    can_manage = user.can("manage_workflows")
    current_version = int(workflow["current_version"])
    stats_html = _workflow_stats_html(stats, lang)
    version_rows = []
    for item in versions:
        version = int(item["version"])
        creator = item.get("created_by_name") or item.get("created_by_email") or "—"
        actions = (
            f'<a class="btn btn-secondary btn-sm" style="margin:0"'
            f' href="/dashboard/workflows/{esc(workflow_id)}/versions?version={version}#version-{version}">'
            f"{tr(lang, 'نمایش', 'View')}</a>"
        )
        if can_manage and version != current_version:
            actions += (
                f'<form method="post" class="inline" style="margin-inline-start:6px"'
                f' action="/dashboard/workflows/{esc(workflow_id)}/versions/{version}/restore">'
                f'<button type="submit" class="btn btn-secondary btn-sm" style="margin:0"'
                f' aria-label="{tr(lang, f"بازیابی نسخهٔ {digits(lang, version)}", f"Restore version {version}")}">'
                f"{tr(lang, 'بازیابی', 'Restore')}</button></form>"
            )
        current_badge = (
            f' <span class="badge badge-info">{tr(lang, "فعلی", "Current")}</span>'
            if version == current_version
            else ""
        )
        version_rows.append(
            "<tr>"
            f'<td class="num"><strong>v{digits(lang, version)}</strong>{current_badge}</td>'
            f'<td class="ltr">{esc(item.get("created_at").strftime("%Y-%m-%d %H:%M"))}</td>'
            f'<td class="ltr">{esc(creator)}</td>'
            f"<td>{esc(item.get('name') or workflow['name'])}</td>"
            f'<td class="num">{digits(lang, int(item.get("node_count") or 0))}</td>'
            f'<td style="white-space:nowrap">{actions}</td>'
            "</tr>"
        )
    versions_html = (
        '<div class="table-wrap"><table class="dash"><thead><tr>'
        f"<th>{tr(lang, 'نسخه', 'Version')}</th>"
        f"<th>{tr(lang, 'زمان انتشار', 'Published')}</th>"
        f"<th>{tr(lang, 'منتشرکننده', 'Published by')}</th>"
        f"<th>{tr(lang, 'نام', 'Name')}</th>"
        f"<th>{tr(lang, 'گره‌ها', 'Nodes')}</th>"
        f"<th>{tr(lang, 'اقدام‌ها', 'Actions')}</th>"
        f"</tr></thead><tbody>{''.join(version_rows)}</tbody></table></div>"
        if version_rows
        else f'<p class="small">{tr(lang, "نسخه‌ای ثبت نشده است.", "No versions recorded yet.")}</p>'
    )
    selected_html = ""
    if selected_version is not None:
        version = int(selected_version["version"])
        definition_json = json.dumps(
            selected_version["definition"], ensure_ascii=False, indent=2
        )
        restore_button = ""
        if can_manage and version != current_version:
            restore_button = (
                f'<form method="post" action="/dashboard/workflows/{esc(workflow_id)}/versions/{version}/restore" style="margin-top:var(--sp-3)">'
                f'<button type="submit" class="btn btn-primary btn-sm" style="margin:0">'
                f"{tr(lang, f'بازیابی نسخهٔ {digits(lang, version)}', f'Restore version {version}')}"
                "</button></form>"
            )
        selected_html = f"""<div class="card section" id="version-{version}">
  <h2>{tr(lang, "جزئیات نسخه", "Version details")} v{digits(lang, version)}</h2>
  <p class="small">{tr(lang, "بازیابی، نسخهٔ انتخاب‌شده را به‌عنوان نسخهٔ جدید منتشر می‌کند و پیش‌نویس را پاک می‌کند.", "Restoring publishes the selected definition as a new version and clears the draft.")}</p>
  <pre class="ltr" style="direction:ltr;text-align:left;max-height:420px;overflow:auto;font-size:12px;white-space:pre-wrap">{esc(definition_json)}</pre>
  {restore_button}
</div>"""

    run_rows = []
    for run in runs:
        status = str(run.get("status") or "")
        badge = "badge-done" if status == "ok" else "badge-blocked"
        error_html = ""
        if run.get("error_code"):
            error_html = (
                f'<div class="error">{esc(run.get("error_code"))}: '
                f"{esc(run.get('error_message') or '')}</div>"
            )
        output_html = ""
        if run.get("output") is not None:
            output_json = json.dumps(
                run["output"], ensure_ascii=False, indent=2, default=str
            )
            output_html = (
                f"<h3>{tr(lang, 'خروجی', 'Output')}</h3>"
                f'<pre class="ltr" style="direction:ltr;text-align:left;max-height:280px;overflow:auto;font-size:12px;white-space:pre-wrap">{esc(output_json)}</pre>'
            )
        run_rows.append(
            "<tr>"
            f'<td class="ltr">{esc(str(run.get("id") or "")[:8])}</td>'
            f'<td class="num">v{digits(lang, int(run.get("workflow_version") or 1))}</td>'
            f'<td><span class="badge {badge} ltr">{esc(status)}</span></td>'
            f'<td class="num">{esc(digits(lang, round(float(run.get("elapsed_ms") or 0.0), 1)))} ms</td>'
            f'<td class="num">{digits(lang, len(run.get("trace") or []))}</td>'
            f'<td class="ltr">{esc(run.get("created_at").strftime("%Y-%m-%d %H:%M"))}</td>'
            f"<td><details><summary>{tr(lang, 'نمایش جزئیات', 'Show details')}</summary>"
            f"{error_html}{_render_trace_table(run.get('trace') or [], lang)}{output_html}"
            "</details></td>"
            "</tr>"
        )
    runs_html = (
        '<div class="table-wrap"><table class="dash"><thead><tr>'
        f"<th>{tr(lang, 'اجرا', 'Run')}</th>"
        f"<th>{tr(lang, 'نسخه', 'Version')}</th>"
        f"<th>{tr(lang, 'وضعیت', 'Status')}</th>"
        f"<th>{tr(lang, 'زمان', 'Duration')}</th>"
        f"<th>{tr(lang, 'گام‌ها', 'Steps')}</th>"
        f"<th>{tr(lang, 'زمان ثبت', 'Recorded')}</th>"
        f"<th>{tr(lang, 'رد اجرا', 'Trace')}</th>"
        f"</tr></thead><tbody>{''.join(run_rows)}</tbody></table></div>"
        if run_rows
        else f'<p class="small">{tr(lang, "هنوز اجرایی ثبت نشده است.", "No runs recorded yet.")}</p>'
    )
    notice_html = (
        f'<div class="success" role="status">{esc(notice)}</div>' if notice else ""
    )
    error_html = f'<div class="error" role="alert">{esc(error)}</div>' if error else ""
    title = tr(lang, "نسخه‌ها و اجراها", "Versions and runs")
    body = f"""<header>
  <div>
    <h1>{esc(title)} · {esc(workflow["name"])}</h1>
    <div class="meta">{esc(user.workspace_name)} · <a href="/dashboard/workflows/{esc(workflow_id)}">{tr(lang, "ویرایشگر گردش‌کار", "Workflow editor")}</a> · <a href="/dashboard/workflows">{tr(lang, "بازگشت به گردش‌کارها", "Back to workflows")}</a></div>
  </div>
  <form method="post" action="/logout">
    <button class="logout" type="submit">{tr(lang, "خروج", "Sign out")}</button>
  </form>
</header>
{notice_html}
{error_html}
<div class="card">
  <h2>{tr(lang, "آمار گردش‌کار", "Workflow statistics")}</h2>
  <p class="small">{tr(lang, "بر اساس اجراهای آزمایشی و عمومی ثبت‌شده در workflow_runs در بازهٔ نگهداری آمار.", "Based on test and public runs recorded in workflow_runs over the analytics window.")}</p>
  {stats_html}
</div>
<div class="card section">
  <h2>{tr(lang, "تاریخچهٔ نسخه‌ها", "Version history")}</h2>
  <p class="small">{tr(lang, "هر انتشار یک نسخهٔ تغییرناپذیر می‌سازد.", "Every publish creates an immutable version.")}</p>
  {versions_html}
</div>
{selected_html}
<div class="card section">
  <h2>{tr(lang, "اجراهای اخیر", "Recent runs")}</h2>
  <p class="small">{tr(lang, "آخرین اجراهای آزمایشی و عمومی این گردش‌کار با رد گام‌به‌گام.", "Latest test and public runs of this workflow with a step-by-step trace.")}</p>
  {runs_html}
</div>"""
    return page_shell(
        title,
        body,
        lang=lang,
        next_path=f"/dashboard/workflows/{workflow_id}/versions",
        user=user,
        active="/dashboard/workflows",
    )


@router.get(
    "/dashboard/workflows/{workflow_id}/versions",
    response_class=HTMLResponse,
    response_model=None,
)
def workflow_versions_page(
    workflow_id: str,
    request: Request,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> HTMLResponse | RedirectResponse:
    lang = resolve_lang(request)
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse(
            f"/login?next=/dashboard/workflows/{workflow_id}/versions",
            status_code=303,
        )
    if not _can_view(user):
        return forbidden_page(lang, f"/dashboard/workflows/{workflow_id}/versions")
    try:
        wid = uuid.UUID(workflow_id)
    except ValueError:
        return _not_found_page(lang)
    workflow = get_workflow(conn, wid, user.workspace_id)
    if workflow is None:
        return _not_found_page(lang)
    versions = list_workflow_versions(conn, wid, user.workspace_id)
    runs = list_workflow_runs(conn, wid, user.workspace_id)
    stats = get_workflow_statistics(conn, wid, user.workspace_id)
    error: str | None = None
    selected_version: dict[str, Any] | None = None
    status_code = 200
    selected_raw = request.query_params.get("version")
    if selected_raw:
        try:
            selected_number = int(selected_raw)
        except ValueError:
            selected_number = None
        selected_version = next(
            (item for item in versions if item["version"] == selected_number),
            None,
        )
        if selected_version is None:
            error = tr(lang, "نسخه یافت نشد.", "Version not found.")
            status_code = 404
    notice: str | None = None
    restored_raw = request.query_params.get("restored")
    from_raw = request.query_params.get("from")
    if restored_raw and from_raw:
        try:
            restored_version = int(restored_raw)
            from_version = int(from_raw)
        except ValueError:
            pass
        else:
            notice = tr(
                lang,
                f"نسخهٔ {digits(lang, restored_version)} از نسخهٔ {digits(lang, from_version)} ساخته شد.",
                f"Version {restored_version} was created from version {from_version}.",
            )
    return HTMLResponse(
        render_workflow_versions_page(
            user,
            workflow,
            versions,
            runs,
            lang=lang,
            stats=stats,
            selected_version=selected_version,
            notice=notice,
            error=error,
        ),
        status_code=status_code,
        headers={"Cache-Control": "no-store"},
    )


@router.post(
    "/dashboard/workflows/{workflow_id}/versions/{version}/restore",
    response_class=HTMLResponse,
    response_model=None,
)
def restore_workflow_version_page(
    workflow_id: str,
    version: int,
    request: Request,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> HTMLResponse | RedirectResponse:
    lang = resolve_lang(request)
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse(
            f"/login?next=/dashboard/workflows/{workflow_id}/versions",
            status_code=303,
        )
    if not user.can("manage_workflows"):
        return forbidden_page(lang, f"/dashboard/workflows/{workflow_id}/versions")
    try:
        wid = uuid.UUID(workflow_id)
    except ValueError:
        return _not_found_page(lang)
    workflow = get_workflow(conn, wid, user.workspace_id)
    if workflow is None:
        return _not_found_page(lang)
    old_version = get_workflow_version(conn, wid, user.workspace_id, version)
    if old_version is None:
        return _not_found_page(
            lang, title=tr(lang, "نسخه یافت نشد", "Version not found")
        )
    try:
        with conn.transaction():
            updated = update_workflow(
                conn,
                wid,
                user.workspace_id,
                old_version["definition"],
                created_by=user.id,
            )
    except WorkflowValidationError as exc:
        error = "; ".join(
            f"{issue.path}: {issue.message}" if issue.path else issue.message
            for issue in localize_issues(list(exc.issues), lang)[:5]
        )
    except psycopg.errors.UniqueViolation:
        error = tr(
            lang,
            "گردش‌کاری با این نام از قبل وجود دارد.",
            "A workflow with this name already exists.",
        )
    else:
        if updated is None:
            return _not_found_page(lang)
        response = RedirectResponse(
            f"/dashboard/workflows/{wid}/versions"
            f"?restored={updated['current_version']}&from={version}",
            status_code=303,
        )
        response.headers["Cache-Control"] = "no-store"
        return response
    return HTMLResponse(
        render_workflow_versions_page(
            user,
            workflow,
            list_workflow_versions(conn, wid, user.workspace_id),
            list_workflow_runs(conn, wid, user.workspace_id),
            lang=lang,
            stats=get_workflow_statistics(conn, wid, user.workspace_id),
            error=error,
        ),
        status_code=400,
        headers={"Cache-Control": "no-store"},
    )


@router.post("/dashboard/workflows/{workflow_id}/test-run", response_model=None)
async def test_run_workflow_endpoint(
    workflow_id: str,
    request: Request,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> JSONResponse:
    lang = resolve_lang(request)
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return _json_error(401, tr(lang, "ابتدا وارد شوید.", "Please sign in first."))
    if not user.can("manage_workflows"):
        return _json_error(
            403,
            tr(
                lang,
                "دسترسی مدیریت گردش‌کارها لازم است.",
                "Workflow management permission is required.",
            ),
        )
    try:
        wid = uuid.UUID(workflow_id)
    except ValueError:
        return _json_error(404, tr(lang, "گردش‌کار یافت نشد.", "Workflow not found."))
    workflow = get_workflow(conn, wid, user.workspace_id)
    if workflow is None:
        return _json_error(404, tr(lang, "گردش‌کار یافت نشد.", "Workflow not found."))
    try:
        payload = await _read_json(request)
    except (ValueError, UnicodeDecodeError):
        return _json_error(
            400, tr(lang, "بدنهٔ درخواست معتبر نیست.", "Invalid JSON body.")
        )
    if not isinstance(payload, dict):
        return _json_error(
            400,
            tr(
                lang,
                "بدنهٔ درخواست باید یک شیء JSON باشد.",
                "Request body must be a JSON object.",
            ),
        )
    if "definition" in payload:
        definition = payload["definition"]
    else:
        draft = get_workflow_draft(conn, wid, user.workspace_id)
        definition = draft if draft is not None else workflow["definition"]
    if not isinstance(definition, dict):
        return _json_error(
            400,
            tr(
                lang,
                "تعریف گردش‌کار باید یک شیء JSON باشد.",
                "Definition must be a JSON object.",
            ),
        )
    trigger = payload.get("trigger")
    if not isinstance(trigger, dict):
        trigger = {
            key: payload[key]
            for key in ("query", "filters", "variables", "conversation_id")
            if key in payload
        }
    query = trigger.get("query")
    if not isinstance(query, str) or not query.strip():
        return _json_error(
            400, tr(lang, "پرس‌وجوی آزمایشی الزامی است.", "A test query is required.")
        )
    if len(query.strip()) > 2000:
        return _json_error(
            400,
            tr(
                lang,
                "پرس‌وجو حداکثر ۲۰۰۰ نویسه است.",
                "Query must be at most 2000 characters.",
            ),
        )
    normalized = copy.deepcopy(definition)
    normalized["id"] = workflow["id"]
    normalized["workspace_id"] = str(user.workspace_id)
    normalized["collection_id"] = workflow["collection_id"]
    normalized["version"] = workflow["current_version"]
    issues = validate_for_workspace(
        conn,
        user.workspace_id,
        normalized,
        expected_collection_id=uuid.UUID(workflow["collection_id"]),
    )
    if issues:
        return JSONResponse(
            {"ran": False, "issues": localize_issues(issues, lang)},
            status_code=400,
            headers={"Cache-Control": "no-store"},
        )
    trigger = dict(trigger)
    trigger["query"] = query.strip()
    result = run_workflow_and_record(
        request,
        conn,
        workspace_id=user.workspace_id,
        collection_id=uuid.UUID(workflow["collection_id"]),
        workflow_id=wid,
        definition=normalized,
        trigger=trigger,
        version=int(workflow["current_version"]),
    )
    return JSONResponse(result, headers={"Cache-Control": "no-store"})
