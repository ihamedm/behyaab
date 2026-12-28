"""Workflow dashboard pages, visual editor shell and validation API (P9.5).

The React Flow editor bundle is served from ``static/workflows/`` and talks to
the JSON endpoints here using the dashboard session cookie. Validation uses
the same ``collect_validation_issues`` function as create/publish/run. Drafts
are stored separately in ``workflows.draft_json`` and may be invalid; only a
valid publish increments ``current_version`` and writes an immutable version.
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
from behyaab.workflows import (
    DEFAULT_MAX_RESULTS,
    DEFAULT_WORKFLOW_TIMEOUT_MS,
    WorkflowIssue,
    WorkflowValidationError,
    collect_validation_issues,
    create_workflow,
    get_workflow,
    get_workflow_draft,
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


def _not_found_page(lang: str) -> HTMLResponse:
    title = tr(lang, "گردش‌کار یافت نشد", "Workflow not found")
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
{new_card}"""
    return page_shell(title, body, lang=lang, next_path="/dashboard/workflows")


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
        },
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
        title, body, lang=lang, next_path=f"/dashboard/workflows/{workflow['id']}"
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
