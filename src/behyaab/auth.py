"""Dashboard login, sessions and workspace roles (P6.1).

Passwords are hashed with scrypt and session tokens are stored as SHA-256
hashes only. A session cookie identifies a dashboard user; each user belongs
to one workspace and holds one workspace role from the ``roles`` table.
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import hmac
import html
import logging
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated
from urllib.parse import parse_qs
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from behyaab.config import settings
from behyaab.db import get_db
from behyaab.events import (
    DEFAULT_RETENTION_DAYS,
    MAX_RETENTION_DAYS,
    MIN_RETENTION_DAYS,
    get_event_retention_days,
    set_event_retention_days,
)
from behyaab.http_tools import (
    HttpSecret,
    delete_http_secret,
    get_http_allowlist,
    list_http_secrets,
    set_http_allowlist,
    set_http_secret,
)
from behyaab.i18n import (
    LANG_COOKIE,
    SUPPORTED_LANGS,
    digits,
    html_dir,
    html_lang,
    lang_switch_html,
    resolve_lang,
    tr,
)
from behyaab.provider_config import ProviderConfigError
from behyaab.widget import get_allowed_domains, set_allowed_domains

logger = logging.getLogger("behyaab.auth")

router = APIRouter(tags=["dashboard auth"])

COOKIE_NAME = "behyaab_session"
SESSION_TTL = timedelta(days=7)
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+$")
_SCRYPT_N = 2**14
_SCRYPT_R = 8
_SCRYPT_P = 1

DEFAULT_ROLES: dict[str, tuple[str, ...]] = {
    "owner": (
        "manage_workspace",
        "manage_users",
        "manage_collections",
        "manage_providers",
        "view_collections",
        "view_usage",
        "view_dashboard",
    ),
    "admin": (
        "manage_collections",
        "manage_providers",
        "view_collections",
        "view_usage",
        "view_dashboard",
    ),
    "viewer": (
        "view_collections",
        "view_usage",
        "view_dashboard",
    ),
}

ROLE_LABELS_FA = {
    "owner": "مالک",
    "admin": "مدیر",
    "viewer": "بیننده",
}
ROLE_LABELS_EN = {
    "owner": "Owner",
    "admin": "Admin",
    "viewer": "Viewer",
}

PERMISSION_LABELS_FA = {
    "manage_workspace": "مدیریت فضای کاری",
    "manage_users": "مدیریت کاربران",
    "manage_collections": "مدیریت کالکشن‌ها و داده‌ها",
    "manage_providers": "مدیریت مدل‌های زبانی",
    "view_collections": "مشاهده کالکشن‌ها",
    "view_usage": "مشاهده مصرف و هزینه",
    "view_dashboard": "مشاهده داشبورد",
}
PERMISSION_LABELS_EN = {
    "manage_workspace": "Manage workspace",
    "manage_users": "Manage users",
    "manage_collections": "Manage collections and data",
    "manage_providers": "Manage language models",
    "view_collections": "View collections",
    "view_usage": "View usage and cost",
    "view_dashboard": "View dashboard",
}


def _label(lang: str, fa: dict[str, str], en: dict[str, str], key: str) -> str:
    return tr(lang, fa.get(key, key), en.get(key, key))


@dataclass(frozen=True)
class DashboardUser:
    id: UUID
    workspace_id: UUID
    workspace_name: str
    email: str
    name: str
    role: str
    permissions: frozenset[str]

    @property
    def display_name(self) -> str:
        return self.name or self.email

    def can(self, permission: str) -> bool:
        return permission in self.permissions


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=32,
    )
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt.hex()}${digest.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    if len(password) > 1024:
        return False
    try:
        scheme, n, r, p, salt_hex, digest_hex = encoded.split("$")
        if scheme != "scrypt":
            return False
        digest = hashlib.scrypt(
            password.encode("utf-8"),
            salt=bytes.fromhex(salt_hex),
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(bytes.fromhex(digest_hex)),
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(digest.hex(), digest_hex)


_DUMMY_PASSWORD_HASH = hash_password(secrets.token_urlsafe(16))


def normalize_email(email: str) -> str:
    return email.strip().lower()


def _validate_email(email: str) -> str:
    normalized = normalize_email(email)
    if not _EMAIL_RE.match(normalized) or len(normalized) > 320:
        raise ValueError("invalid email address")
    return normalized


def _validate_password(password: str) -> str:
    if len(password) < 8:
        raise ValueError("password must be at least 8 characters")
    if len(password) > 1024:
        raise ValueError("password is too long")
    return password


def ensure_role(conn: psycopg.Connection, workspace_id: UUID, role: str) -> UUID:
    """Create the workspace role with default permissions if missing."""
    permissions = DEFAULT_ROLES.get(role)
    if permissions is None:
        raise ValueError(f"unknown role: {role}")
    conn.execute(
        "INSERT INTO roles (workspace_id, name, permissions)"
        " VALUES (%s, %s, %s::text[])"
        " ON CONFLICT (workspace_id, name) DO NOTHING",
        (workspace_id, role, list(permissions)),
    )
    row = conn.execute(
        "SELECT id FROM roles WHERE workspace_id = %s AND name = %s",
        (workspace_id, role),
    ).fetchone()
    assert row is not None
    return row[0]


def _load_user(conn: psycopg.Connection, user_id: UUID) -> DashboardUser:
    row = conn.execute(
        "SELECT u.id, u.workspace_id, w.name, u.email, u.name, r.name,"
        " r.permissions"
        " FROM dashboard_users u"
        " JOIN workspaces w ON w.id = u.workspace_id"
        " JOIN roles r ON r.id = u.role_id"
        " WHERE u.id = %s",
        (user_id,),
    ).fetchone()
    assert row is not None
    return DashboardUser(
        id=row[0],
        workspace_id=row[1],
        workspace_name=row[2],
        email=row[3],
        name=row[4],
        role=row[5],
        permissions=frozenset(row[6]),
    )


def list_users(
    conn: psycopg.Connection,
    workspace_id: UUID,
) -> list[DashboardUser]:
    rows = conn.execute(
        "SELECT u.id, u.workspace_id, w.name, u.email, u.name, r.name,"
        " r.permissions"
        " FROM dashboard_users u"
        " JOIN workspaces w ON w.id = u.workspace_id"
        " JOIN roles r ON r.id = u.role_id"
        " WHERE u.workspace_id = %s AND u.active"
        " ORDER BY u.created_at, u.email",
        (workspace_id,),
    ).fetchall()
    return [
        DashboardUser(
            id=row[0],
            workspace_id=row[1],
            workspace_name=row[2],
            email=row[3],
            name=row[4],
            role=row[5],
            permissions=frozenset(row[6]),
        )
        for row in rows
    ]


def create_user(
    conn: psycopg.Connection,
    workspace_id: UUID,
    email: str,
    password: str,
    *,
    role: str = "owner",
    name: str = "",
) -> DashboardUser:
    """Create a dashboard user in a workspace with a default role."""
    if (
        conn.execute(
            "SELECT 1 FROM workspaces WHERE id = %s", (workspace_id,)
        ).fetchone()
        is None
    ):
        raise LookupError(f"workspace not found: {workspace_id}")
    normalized = _validate_email(email)
    _validate_password(password)
    role_id = ensure_role(conn, workspace_id, role)
    try:
        row = conn.execute(
            "INSERT INTO dashboard_users"
            " (workspace_id, email, name, password_hash, role_id)"
            " VALUES (%s, %s, %s, %s, %s)"
            " RETURNING id",
            (
                workspace_id,
                normalized,
                name.strip(),
                hash_password(password),
                role_id,
            ),
        ).fetchone()
    except psycopg.errors.UniqueViolation as exc:
        raise ValueError("email already registered") from exc
    assert row is not None
    return _load_user(conn, row[0])


def authenticate(
    conn: psycopg.Connection,
    email: str,
    password: str,
) -> DashboardUser | None:
    normalized = normalize_email(email)
    row = conn.execute(
        "SELECT id, password_hash, active FROM dashboard_users WHERE lower(email) = %s",
        (normalized,),
    ).fetchone()
    if row is None:
        verify_password(password, _DUMMY_PASSWORD_HASH)
        return None
    if not verify_password(password, row[1]) or not row[2]:
        return None
    return _load_user(conn, row[0])


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_session(
    conn: psycopg.Connection,
    user_id: UUID,
    *,
    now: datetime | None = None,
) -> str:
    token = f"bhs_{secrets.token_urlsafe(32)}"
    current = now or datetime.now(UTC)
    expires = current + SESSION_TTL
    conn.execute(
        "DELETE FROM dashboard_sessions WHERE user_id = %s AND expires_at <= %s",
        (user_id, current),
    )
    conn.execute(
        "INSERT INTO dashboard_sessions (user_id, token_hash, expires_at)"
        " VALUES (%s, %s, %s)",
        (user_id, _hash_token(token), expires),
    )
    return token


def resolve_session(
    conn: psycopg.Connection,
    token: str | None,
) -> DashboardUser | None:
    if not token or not token.startswith("bhs_"):
        return None
    row = conn.execute(
        "SELECT u.id, u.workspace_id, w.name, u.email, u.name, r.name,"
        " r.permissions"
        " FROM dashboard_sessions s"
        " JOIN dashboard_users u ON u.id = s.user_id"
        " JOIN roles r ON r.id = u.role_id"
        " JOIN workspaces w ON w.id = u.workspace_id"
        " WHERE s.token_hash = %s AND s.expires_at > now() AND u.active",
        (_hash_token(token),),
    ).fetchone()
    if row is None:
        return None
    return DashboardUser(
        id=row[0],
        workspace_id=row[1],
        workspace_name=row[2],
        email=row[3],
        name=row[4],
        role=row[5],
        permissions=frozenset(row[6]),
    )


def revoke_session(conn: psycopg.Connection, token: str | None) -> None:
    if not token:
        return
    conn.execute(
        "DELETE FROM dashboard_sessions WHERE token_hash = %s",
        (_hash_token(token),),
    )


def _safe_next(value: str | None) -> str:
    if (
        not value
        or not value.startswith("/")
        or value.startswith("//")
        or "\\" in value
        or any(char in value for char in "\r\n")
    ):
        return "/dashboard"
    return value


def esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def page_shell(
    title: str,
    body: str,
    *,
    lang: str = "fa",
    next_path: str = "/dashboard",
) -> str:
    return f"""<!doctype html>
<html lang="{html_lang(lang)}" dir="{html_dir(lang)}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)}</title>
<style>
:root {{ color-scheme: light; --bg:#f3f5f8; --card:#fff; --line:#dde2e8;
  --text:#1b2430; --muted:#687586; --green:#16a34a; --blue:#2563eb; --red:#b91c1c; }}
* {{ box-sizing: border-box; margin: 0; padding: 0; }}
body {{ font-family: "Vazirmatn", "IRANSans", "Segoe UI", Tahoma, sans-serif;
  background: var(--bg); color: var(--text); line-height: 1.8; padding: 28px 16px 48px; }}
a {{ color: var(--blue); text-decoration: none; }}
a:hover {{ text-decoration: underline; }}
.wrap {{ max-width: 1060px; margin: 0 auto; }}
.lang-switch {{ text-align: end; font-size: 12px; margin-bottom: 6px; }}
.card {{ background: var(--card); border: 1px solid var(--line); border-radius: 14px;
  padding: 20px 22px; box-shadow: 0 1px 2px rgba(15,23,42,.04); }}
.login {{ max-width: 420px; margin: 48px auto 0; }}
h1 {{ font-size: 22px; font-weight: 800; margin-bottom: 4px; }}
.sub {{ color: var(--muted); font-size: 13px; margin-bottom: 18px; }}
label {{ display: block; font-size: 13px; color: #475569; margin: 12px 0 4px; }}
input {{ width: 100%; border: 1px solid var(--line); border-radius: 9px;
  padding: 10px 12px; font: inherit; background: #fff; }}
input[type=email], input[type=password] {{ direction: ltr; text-align: left; }}
button {{ border: 0; border-radius: 9px; background: var(--green); color: #fff;
  padding: 10px 22px; font: inherit; font-weight: 700; cursor: pointer; margin-top: 18px; }}
button.logout {{ background: #64748b; margin: 0; padding: 7px 14px; font-size: 13px; }}
.error {{ background: #fef2f2; color: var(--red); border: 1px solid #fecaca;
  border-radius: 9px; padding: 8px 12px; font-size: 13px; margin-bottom: 12px; }}
header {{ display: flex; justify-content: space-between; align-items: center; gap: 12px;
  flex-wrap: wrap; margin-bottom: 18px; }}
.meta {{ color: var(--muted); font-size: 13px; }}
.grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 12px; margin-top: 16px; }}
.card h2 {{ font-size: 15px; margin-bottom: 6px; }}
.card p {{ color: var(--muted); font-size: 13px; }}
.badge {{ display: inline-block; background: #e8eef9; color: #1d4ed8;
  border-radius: 999px; padding: 2px 10px; font-size: 12px; margin: 2px 0 2px 4px; }}
.soon {{ color: var(--muted); font-size: 12px; }}
dl {{ display: grid; grid-template-columns: 110px 1fr; gap: 6px 12px; font-size: 14px; }}
dt {{ color: var(--muted); }}
dd {{ overflow-wrap: anywhere; }}
td {{ text-align: start; padding: 8px; border-bottom: 1px solid var(--line); }}
tbody tr:last-child td {{ border-bottom: 0; }}
.success {{ background: #f0fdf4; color: #166534; border: 1px solid #bbf7d0;
  border-radius: 9px; padding: 8px 12px; font-size: 13px; margin-bottom: 12px; }}
select {{ border: 1px solid var(--line); border-radius: 9px; padding: 8px 10px;
  font: inherit; background: #fff; width: 100%; }}
table.dash {{ width: 100%; border-collapse: collapse; font-size: 14px; }}
table.dash th {{ color: #475569; font-size: 12px; background: #f8fafc;
  padding: 8px; border-bottom: 1px solid var(--line); text-align: start;
  white-space: nowrap; }}
table.dash td {{ padding: 8px; border-bottom: 1px solid var(--line);
  text-align: start; vertical-align: top; }}
table.dash tbody tr:last-child td {{ border-bottom: 0; }}
.section + .section {{ margin-top: 16px; }}
.row {{ display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }}
.row > input {{ flex: 1; min-width: 180px; }}
.row button {{ margin-top: 0; }}
.check {{ display: inline-flex; align-items: center; gap: 4px; font-size: 12px;
  color: #475569; margin: 0; white-space: nowrap; }}
.check input {{ width: auto; }}
.inline {{ display: inline; }}
.small {{ font-size: 12px; color: var(--muted); }}
.mono {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  direction: ltr; unicode-bidi: isolate; font-size: 12px; }}
.ok {{ color: var(--green); }}
.bad {{ color: var(--red); }}
.import-row {{ display: grid; grid-template-columns: 1.2fr 1.4fr 0.9fr;
  gap: 8px; align-items: start; padding: 10px 0; border-bottom: 1px solid var(--line); }}
.import-row .flags {{ grid-column: 1 / -1; display: flex; gap: 12px; flex-wrap: wrap; }}
.import-head {{ display: grid; grid-template-columns: 1.2fr 1.4fr 0.9fr; gap: 8px;
  color: #475569; font-size: 12px; padding-bottom: 4px; }}
@media (max-width: 700px) {{
  .import-head {{ display: none; }}
  .import-row {{ grid-template-columns: 1fr; }}
}}
</style>
</head>
<body>
<div class="wrap">
{lang_switch_html(lang, next_path)}
{body}
</div>
</body>
</html>"""


def render_login_page(
    *,
    next_path: str = "/dashboard",
    email: str = "",
    error: str | None = None,
    lang: str = "fa",
) -> str:
    error_html = f'<div class="error" role="alert">{esc(error)}</div>' if error else ""
    title = tr(lang, "ورود به داشبورد بهیاب", "Sign in to Behyaab")
    body = f"""<div class="card login">
<h1>{esc(title)}</h1>
<p class="sub">{tr(lang, "برای مدیریت داده‌ها، مدل‌ها و مصرف وارد شوید.", "Sign in to manage data, models and usage.")}</p>
{error_html}
<form method="post" action="/login">
<input type="hidden" name="next" value="{esc(_safe_next(next_path))}">
<label for="email">{tr(lang, "ایمیل", "Email")}</label>
<input id="email" name="email" type="email" autocomplete="username"
  required value="{esc(email)}">
<label for="password">{tr(lang, "گذرواژه", "Password")}</label>
<input id="password" name="password" type="password"
  autocomplete="current-password" required>
<button type="submit">{tr(lang, "ورود", "Sign in")}</button>
</form>
</div>"""
    return page_shell(title, body, lang=lang, next_path=_safe_next(next_path))


def render_dashboard(
    user: DashboardUser,
    lang: str = "fa",
    *,
    retention_days: int = DEFAULT_RETENTION_DAYS,
    allowed_domains: list[str] | tuple[str, ...] = (),
    http_allowlist: list[str] | tuple[str, ...] = (),
    http_secrets: list[HttpSecret] | tuple[HttpSecret, ...] = (),
    notice: str | None = None,
    error: str | None = None,
) -> str:
    permissions = "".join(
        f'<span class="badge">{esc(_label(lang, PERMISSION_LABELS_FA, PERMISSION_LABELS_EN, name))}</span>'
        for name in sorted(user.permissions)
    )
    role_label = _label(lang, ROLE_LABELS_FA, ROLE_LABELS_EN, user.role)
    users_card = ""
    if user.can("manage_users"):
        users_card = f"""<div class="card">
    <h2><a href="/dashboard/users">{tr(lang, "کاربران", "Users")}</a></h2>
    <p>{tr(lang, "کاربران و نقش‌های این فضای کاری.", "Users and roles in this workspace.")}</p>
  </div>"""
    collections_card = ""
    if user.can("view_collections"):
        collections_card = f"""<div class="card">
    <h2><a href="/dashboard/collections">{tr(lang, "کالکشن‌ها و داده‌ها", "Collections & data")}</a></h2>
    <p>{tr(lang, "نگاشت فیلدها، ورود داده و وضعیت نمایه‌سازی.", "Field mapping, data import and indexing status.")}</p>
  </div>"""
    providers_title = tr(lang, "مدل‌های زبانی", "Language models")
    providers_text = tr(
        lang,
        "کلیدهای ابری، مدل محلی و ترتیب جایگزینی.",
        "Cloud keys, local model and fallback order.",
    )
    if user.can("manage_providers"):
        providers_card = f"""<div class="card">
    <h2><a href="/dashboard/providers">{esc(providers_title)}</a></h2>
    <p>{esc(providers_text)}</p>
  </div>"""
    else:
        providers_card = f"""<div class="card">
    <h2>{esc(providers_title)}</h2>
    <p>{esc(providers_text)}</p>
    <span class="soon">{tr(lang, "نیازمند دسترسی مدیریت مدل‌ها", "Requires model management permission")}</span>
  </div>"""
    analytics_card = ""
    if user.can("view_usage"):
        analytics_card = f"""<div class="card">
    <h2><a href="/dashboard/analytics">{tr(lang, "آمار و تحلیل", "Analytics")}</a></h2>
    <p>{tr(lang, "پرس‌وجوهای پرتکرار، جست‌وجوهای بدون نتیجه، کلیک‌ها و امتیازها.", "Top queries, zero-result searches, clicks and ratings.")}</p>
  </div>"""
    playground_title = tr(lang, "جست‌وجو و پرسش", "Search & ask")
    playground_text = tr(
        lang,
        "آزمایش جست‌وجو و پاسخ استناددار روی داده‌ها.",
        "Test search and cited answers on your data.",
    )
    if user.can("view_collections"):
        playground_card = f"""<div class="card">
    <h2><a href="/dashboard/playground">{esc(playground_title)}</a></h2>
    <p>{esc(playground_text)}</p>
  </div>"""
    else:
        playground_card = f"""<div class="card">
    <h2>{esc(playground_title)}</h2>
    <p>{esc(playground_text)}</p>
    <span class="soon">{tr(lang, "نیازمند دسترسی مشاهده کالکشن‌ها", "Requires collection view permission")}</span>
  </div>"""
    retention_card = ""
    if user.can("manage_workspace"):
        retention_card = f"""<div class="card section">
  <h2>{tr(lang, "نگهداری آمار", "Analytics retention")}</h2>
  <p class="small">{tr(lang, "رویدادهای قدیمی‌تر از این بازه توسط worker حذف می‌شوند. پیش از ذخیره، اطلاعات شخصی مانند ایمیل و شماره تلفن در payload رویدادها پوشانده می‌شود.", "Events older than this window are deleted by the worker. Personal data such as emails and phone numbers are masked in event payloads before saving.")}</p>
  <form method="post" action="/dashboard/retention" class="row">
    <div style="flex:1;min-width:170px">
      <label for="event_retention_days">{tr(lang, "نگهداری رویدادهای آماری (روز)", "Keep analytics events for (days)")}</label>
      <input id="event_retention_days" name="event_retention_days" type="number"
        min="{MIN_RETENTION_DAYS}" max="{MAX_RETENTION_DAYS}" value="{retention_days}" required>
    </div>
    <button type="submit" style="margin-top:28px">{tr(lang, "ذخیره", "Save")}</button>
  </form>
</div>"""
    domains_card = ""
    if user.can("manage_workspace"):
        domains_value = ", ".join(allowed_domains)
        domains_card = f"""<div class="card section">
  <h2>{tr(lang, "دامنه‌های مجاز ویجت", "Widget allowed domains")}</h2>
  <p class="small">{tr(lang, "فقط این دامنه‌ها می‌توانند ویجت را در iframe نمایش دهند (با هدر Content-Security-Policy). فهرست خالی یعنی هر دامنه‌ای مجاز است. نمونه: https://example.com, *.example.com", "Only these domains may frame the widget (via the Content-Security-Policy header). An empty list allows any domain. Example: https://example.com, *.example.com")}</p>
  <form method="post" action="/dashboard/widget-domains" class="row">
    <div style="flex:1;min-width:170px">
      <label for="allowed_domains">{tr(lang, "دامنه‌های مجاز (با ویرگول جدا کنید)", "Allowed domains (comma-separated)")}</label>
      <input id="allowed_domains" name="allowed_domains" dir="ltr"
        value="{esc(domains_value)}" placeholder="https://example.com, *.example.com">
    </div>
    <button type="submit" style="margin-top:28px">{tr(lang, "ذخیره", "Save")}</button>
  </form>
</div>"""
    http_card = ""
    if user.can("manage_providers"):
        allowlist_value = ", ".join(http_allowlist)
        if http_secrets:
            secret_rows = "".join(
                "<tr>"
                f'<td class="mono">{esc(secret.name)}</td>'
                "<td>"
                '<form method="post" action="/dashboard/workflow-http/secrets/delete" class="inline">'
                f'<input type="hidden" name="secret_name" value="{esc(secret.name)}">'
                f'<button type="submit" style="margin:0;padding:4px 9px;font-size:12px;background:#b91c1c">'
                f"{tr(lang, 'حذف', 'Delete')}</button></form>"
                "</td></tr>"
                for secret in http_secrets
            )
            secrets_html = (
                '<table class="dash"><thead><tr>'
                f"<th>{tr(lang, 'نام راز', 'Secret name')}</th>"
                f"<th>{tr(lang, 'عملیات', 'Actions')}</th>"
                f"</tr></thead><tbody>{secret_rows}</tbody></table>"
            )
        else:
            secrets_html = f'<p class="small">{tr(lang, "هنوز راز HTTP ثبت نشده است.", "No HTTP secrets yet.")}</p>'
        http_card = f"""<div class="card section">
  <h2>{tr(lang, "گره HTTP در جریان‌های کاری", "Workflow HTTP node")}</h2>
  <p class="small">{tr(lang, "فقط میزبان‌های این فهرست (دقیق یا *.example.com، حداکثر ۵۰ مورد) اجازهٔ فراخوانی HTTP دارند؛ فهرست خالی گره HTTP را غیرفعال می‌کند. رازها رمزنگاری‌شده ذخیره می‌شوند و فقط با نام در هدرها یا auth ارجاع می‌یابند.", "Only hosts in this list (exact or *.example.com, maximum 50) may be called by the HTTP node; an empty list disables it. Secrets are stored encrypted and referenced by name in headers or auth.")}</p>
  <form method="post" action="/dashboard/workflow-http/allowlist" class="row">
    <div style="flex:1;min-width:170px">
      <label for="http_allowlist">{tr(lang, "میزبان‌های مجاز (با ویرگول جدا کنید)", "Allowed hosts (comma-separated)")}</label>
      <input id="http_allowlist" name="http_allowlist" dir="ltr"
        value="{esc(allowlist_value)}" placeholder="api.example.com, *.example.com">
    </div>
    <button type="submit" style="margin-top:28px">{tr(lang, "ذخیره", "Save")}</button>
  </form>
  <h2 style="margin-top:18px">{tr(lang, "رازهای HTTP", "HTTP secrets")}</h2>
  {secrets_html}
  <form method="post" action="/dashboard/workflow-http/secrets" class="row">
    <div style="flex:1;min-width:160px">
      <label for="http_secret_name">{tr(lang, "نام راز", "Secret name")}</label>
      <input id="http_secret_name" name="secret_name" dir="ltr" required
        pattern="[A-Za-z_][A-Za-z0-9_]*" placeholder="api_key">
    </div>
    <div style="flex:2;min-width:200px">
      <label for="http_secret_value">{tr(lang, "مقدار راز", "Secret value")}</label>
      <input id="http_secret_value" name="secret_value" type="password"
        dir="ltr" autocomplete="new-password" required>
    </div>
    <button type="submit" style="margin-top:28px">{tr(lang, "ذخیره راز", "Save secret")}</button>
  </form>
</div>"""
    notice_html = (
        f'<div class="success" role="status">{esc(notice)}</div>' if notice else ""
    )
    error_html = f'<div class="error" role="alert">{esc(error)}</div>' if error else ""
    title = tr(lang, "داشبورد بهیاب", "Behyaab dashboard")
    body = f"""<header>
  <div>
    <h1>{esc(title)}</h1>
    <div class="meta">{tr(lang, "فضای کاری", "Workspace")}: {esc(user.workspace_name)}</div>
  </div>
  <form method="post" action="/logout">
    <button class="logout" type="submit">{tr(lang, "خروج", "Sign out")}</button>
  </form>
</header>
{notice_html}{error_html}
<div class="card">
  <h2>{tr(lang, "حساب کاربری", "Account")}</h2>
  <dl>
    <dt>{tr(lang, "کاربر", "User")}</dt><dd>{esc(user.display_name)}</dd>
    <dt>{tr(lang, "ایمیل", "Email")}</dt><dd dir="ltr">{esc(user.email)}</dd>
    <dt>{tr(lang, "نقش", "Role")}</dt><dd>{esc(role_label)}</dd>
    <dt>{tr(lang, "دسترسی‌ها", "Permissions")}</dt><dd>{permissions}</dd>
  </dl>
</div>
{retention_card}
{domains_card}
{http_card}
<div class="grid">
  {collections_card}
  {analytics_card}
  {providers_card}
  {playground_card}
  {users_card}
</div>"""
    return page_shell(title, body, lang=lang, next_path="/dashboard")


def render_users_page(
    user: DashboardUser, users: list[DashboardUser], lang: str = "fa"
) -> str:
    rows = "".join(
        "<tr>"
        f"<td>{esc(item.display_name)}</td>"
        f'<td><span dir="ltr">{esc(item.email)}</span></td>'
        f"<td>{esc(_label(lang, ROLE_LABELS_FA, ROLE_LABELS_EN, item.role))}</td>"
        "</tr>"
        for item in users
    )
    title = tr(lang, "کاربران فضای کاری", "Workspace users")
    body = f"""<header>
  <div>
    <h1>{esc(title)}</h1>
    <div class="meta">{esc(user.workspace_name)} · <a href="/dashboard">{tr(lang, "بازگشت به داشبورد", "Back to dashboard")}</a></div>
  </div>
  <form method="post" action="/logout">
    <button class="logout" type="submit">{tr(lang, "خروج", "Sign out")}</button>
  </form>
</header>
<div class="card">
  <table style="width:100%;border-collapse:collapse;font-size:14px">
    <thead><tr>
      <th style="text-align:start;padding:8px;border-bottom:1px solid var(--line)">{tr(lang, "کاربر", "User")}</th>
      <th style="text-align:start;padding:8px;border-bottom:1px solid var(--line)">{tr(lang, "ایمیل", "Email")}</th>
      <th style="text-align:start;padding:8px;border-bottom:1px solid var(--line)">{tr(lang, "نقش", "Role")}</th>
    </tr></thead>
    <tbody>{rows}</tbody>
  </table>
</div>"""
    return page_shell(title, body, lang=lang, next_path="/dashboard/users")


def forbidden_page(lang: str = "fa", next_path: str = "/dashboard") -> HTMLResponse:
    title = tr(lang, "دسترسی غیرمجاز", "Access denied")
    return HTMLResponse(
        page_shell(title, f"<h1>{esc(title)}</h1>", lang=lang, next_path=next_path),
        status_code=403,
        headers={"Cache-Control": "no-store"},
    )


@router.get("/lang/{lang}", include_in_schema=False)
def set_language(lang: str, next: str = "/dashboard") -> RedirectResponse:
    if lang not in SUPPORTED_LANGS:
        raise HTTPException(status_code=404, detail="unsupported language")
    response = RedirectResponse(_safe_next(next), status_code=303)
    response.set_cookie(
        LANG_COOKIE,
        lang,
        max_age=365 * 24 * 3600,
        samesite="lax",
        secure=settings.session_cookie_secure,
        path="/",
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get(
    "/login",
    response_class=HTMLResponse,
    response_model=None,
    include_in_schema=False,
)
def login_page(
    request: Request,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
    next: str | None = None,
) -> HTMLResponse | RedirectResponse:
    lang = resolve_lang(request)
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is not None:
        response = RedirectResponse(
            _safe_next(next),
            status_code=303,
            headers={"Cache-Control": "no-store"},
        )
        return response
    response = HTMLResponse(
        render_login_page(next_path=_safe_next(next), lang=lang),
        headers={"Cache-Control": "no-store"},
    )
    return response


@router.post("/login", response_model=None, include_in_schema=False)
async def login_submit(
    request: Request,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> HTMLResponse | RedirectResponse:
    raw = (await request.body()).decode("utf-8", errors="replace")
    form = parse_qs(raw)
    email = (form.get("email") or [""])[0]
    password = (form.get("password") or [""])[0]
    next_path = _safe_next((form.get("next") or [None])[0])
    lang = resolve_lang(request)
    user = authenticate(conn, email, password)
    if user is None:
        logger.warning("dashboard login failed email=%s", normalize_email(email))
        return HTMLResponse(
            render_login_page(
                next_path=next_path,
                email=email,
                error=tr(
                    lang, "ایمیل یا گذرواژه نادرست است.", "Incorrect email or password."
                ),
                lang=lang,
            ),
            status_code=401,
            headers={"Cache-Control": "no-store"},
        )
    token = create_session(conn, user.id)
    response = RedirectResponse(next_path, status_code=303)
    response.set_cookie(
        COOKIE_NAME,
        token,
        max_age=int(SESSION_TTL.total_seconds()),
        httponly=True,
        samesite="lax",
        secure=settings.session_cookie_secure,
        path="/",
    )
    response.headers["Cache-Control"] = "no-store"
    logger.info(
        "dashboard login user_id=%s workspace_id=%s", user.id, user.workspace_id
    )
    return response


@router.post("/logout", include_in_schema=False)
def logout(
    request: Request,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> RedirectResponse:
    revoke_session(conn, request.cookies.get(COOKIE_NAME))
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(
        COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="lax",
        secure=settings.session_cookie_secure,
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get(
    "/dashboard",
    response_class=HTMLResponse,
    response_model=None,
    include_in_schema=False,
)
def dashboard(
    request: Request,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> HTMLResponse | RedirectResponse:
    lang = resolve_lang(request)
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse("/login?next=/dashboard", status_code=303)
    if not user.can("view_dashboard"):
        return forbidden_page(lang, "/dashboard")
    retention_days = get_event_retention_days(conn, user.workspace_id)
    notices = []
    if request.query_params.get("retention_saved") == "1":
        notices.append(
            tr(
                lang,
                "تنظیم نگهداری آمار ذخیره شد.",
                "Analytics retention setting saved.",
            )
        )
    if request.query_params.get("domains_saved") == "1":
        notices.append(
            tr(
                lang,
                "دامنه‌های مجاز ویجت ذخیره شد.",
                "Widget allowed domains saved.",
            )
        )
    if request.query_params.get("http_allowlist_saved") == "1":
        notices.append(
            tr(
                lang,
                "فهرست میزبان‌های مجاز HTTP ذخیره شد.",
                "HTTP allowlist saved.",
            )
        )
    if request.query_params.get("http_secret_saved") == "1":
        notices.append(tr(lang, "راز HTTP ذخیره شد.", "HTTP secret saved."))
    if request.query_params.get("http_secret_deleted") == "1":
        notices.append(tr(lang, "راز HTTP حذف شد.", "HTTP secret deleted."))
    return HTMLResponse(
        render_dashboard(
            user,
            lang=lang,
            retention_days=retention_days,
            allowed_domains=get_allowed_domains(conn, user.workspace_id),
            http_allowlist=get_http_allowlist(conn, user.workspace_id),
            http_secrets=list_http_secrets(conn, user.workspace_id),
            notice=" ".join(notices) or None,
        ),
        headers={"Cache-Control": "no-store"},
    )


@router.post(
    "/dashboard/retention",
    response_class=HTMLResponse,
    response_model=None,
    include_in_schema=False,
)
async def update_event_retention(
    request: Request,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> HTMLResponse | RedirectResponse:
    lang = resolve_lang(request)
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse("/login?next=/dashboard", status_code=303)
    if not user.can("manage_workspace"):
        return forbidden_page(lang, "/dashboard")
    raw = (await request.body()).decode("utf-8", errors="replace")
    form = parse_qs(raw)
    value = (form.get("event_retention_days") or [""])[0].strip()
    try:
        days = int(value)
    except ValueError:
        days = 0
    try:
        set_event_retention_days(conn, user.workspace_id, days)
    except ValueError:
        return HTMLResponse(
            render_dashboard(
                user,
                lang=lang,
                retention_days=get_event_retention_days(conn, user.workspace_id),
                error=tr(
                    lang,
                    f"مدت نگهداری باید بین {digits('fa', MIN_RETENTION_DAYS)} تا"
                    f" {digits('fa', MAX_RETENTION_DAYS)} روز باشد.",
                    f"Retention must be between {MIN_RETENTION_DAYS} and {MAX_RETENTION_DAYS} days.",
                ),
            ),
            status_code=400,
            headers={"Cache-Control": "no-store"},
        )
    except LookupError:
        return forbidden_page(lang, "/dashboard")
    response = RedirectResponse("/dashboard?retention_saved=1", status_code=303)
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post(
    "/dashboard/widget-domains",
    response_class=HTMLResponse,
    response_model=None,
    include_in_schema=False,
)
async def update_widget_domains(
    request: Request,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> HTMLResponse | RedirectResponse:
    lang = resolve_lang(request)
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse("/login?next=/dashboard", status_code=303)
    if not user.can("manage_workspace"):
        return forbidden_page(lang, "/dashboard")
    raw = (await request.body()).decode("utf-8", errors="replace")
    form = parse_qs(raw, keep_blank_values=True)
    try:
        set_allowed_domains(
            conn, user.workspace_id, (form.get("allowed_domains") or [""])[0]
        )
    except ValueError:
        return HTMLResponse(
            render_dashboard(
                user,
                lang=lang,
                retention_days=get_event_retention_days(conn, user.workspace_id),
                allowed_domains=get_allowed_domains(conn, user.workspace_id),
                error=tr(
                    lang,
                    "دامنه‌های مجاز نامعتبر است. از میزبان‌هایی مانند https://example.com یا *.example.com استفاده کنید (حداکثر ۵۰ مورد).",
                    "Allowed domains are invalid. Use hosts like https://example.com or *.example.com (maximum 50).",
                ),
            ),
            status_code=400,
            headers={"Cache-Control": "no-store"},
        )
    except LookupError:
        return forbidden_page(lang, "/dashboard")
    response = RedirectResponse("/dashboard?domains_saved=1", status_code=303)
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post(
    "/dashboard/workflow-http/allowlist",
    response_class=HTMLResponse,
    response_model=None,
    include_in_schema=False,
)
async def update_http_allowlist(
    request: Request,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> HTMLResponse | RedirectResponse:
    lang = resolve_lang(request)
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse("/login?next=/dashboard", status_code=303)
    if not user.can("manage_providers"):
        return forbidden_page(lang, "/dashboard")
    raw = (await request.body()).decode("utf-8", errors="replace")
    form = parse_qs(raw, keep_blank_values=True)
    try:
        set_http_allowlist(
            conn,
            user.workspace_id,
            (form.get("http_allowlist") or [""])[0],
        )
    except ValueError:
        return HTMLResponse(
            render_dashboard(
                user,
                lang=lang,
                retention_days=get_event_retention_days(conn, user.workspace_id),
                allowed_domains=get_allowed_domains(conn, user.workspace_id),
                http_allowlist=get_http_allowlist(conn, user.workspace_id),
                http_secrets=list_http_secrets(conn, user.workspace_id),
                error=tr(
                    lang,
                    "میزبان‌های مجاز HTTP نامعتبر است. نام میزبان دقیق یا الگوی *.example.com وارد کنید (حداکثر ۵۰ مورد).",
                    "HTTP allowlist is invalid. Enter exact hostnames or *.example.com patterns (maximum 50).",
                ),
            ),
            status_code=400,
            headers={"Cache-Control": "no-store"},
        )
    except LookupError:
        return forbidden_page(lang, "/dashboard")
    response = RedirectResponse("/dashboard?http_allowlist_saved=1", status_code=303)
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post(
    "/dashboard/workflow-http/secrets",
    response_class=HTMLResponse,
    response_model=None,
    include_in_schema=False,
)
async def save_http_secret(
    request: Request,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> HTMLResponse | RedirectResponse:
    lang = resolve_lang(request)
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse("/login?next=/dashboard", status_code=303)
    if not user.can("manage_providers"):
        return forbidden_page(lang, "/dashboard")
    raw = (await request.body()).decode("utf-8", errors="replace")
    form = parse_qs(raw, keep_blank_values=True)
    try:
        set_http_secret(
            conn,
            user.workspace_id,
            (form.get("secret_name") or [""])[0],
            (form.get("secret_value") or [""])[0],
            lang=lang,
        )
    except (ValueError, ProviderConfigError) as exc:
        message = str(exc)
        if isinstance(exc, ProviderConfigError) or not message:
            message = tr(
                lang,
                "ذخیرهٔ راز HTTP ممکن نشد؛ نام/مقدار یا کلید رمزنگاری را بررسی کنید.",
                "HTTP secret could not be saved; check the name/value or encryption key.",
            )
        return HTMLResponse(
            render_dashboard(
                user,
                lang=lang,
                retention_days=get_event_retention_days(conn, user.workspace_id),
                allowed_domains=get_allowed_domains(conn, user.workspace_id),
                http_allowlist=get_http_allowlist(conn, user.workspace_id),
                http_secrets=list_http_secrets(conn, user.workspace_id),
                error=message,
            ),
            status_code=400,
            headers={"Cache-Control": "no-store"},
        )
    except LookupError:
        return forbidden_page(lang, "/dashboard")
    response = RedirectResponse("/dashboard?http_secret_saved=1", status_code=303)
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post(
    "/dashboard/workflow-http/secrets/delete",
    response_class=HTMLResponse,
    response_model=None,
    include_in_schema=False,
)
async def remove_http_secret(
    request: Request,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> HTMLResponse | RedirectResponse:
    lang = resolve_lang(request)
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse("/login?next=/dashboard", status_code=303)
    if not user.can("manage_providers"):
        return forbidden_page(lang, "/dashboard")
    raw = (await request.body()).decode("utf-8", errors="replace")
    form = parse_qs(raw, keep_blank_values=True)
    delete_http_secret(
        conn,
        user.workspace_id,
        (form.get("secret_name") or [""])[0],
    )
    response = RedirectResponse("/dashboard?http_secret_deleted=1", status_code=303)
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get(
    "/dashboard/users",
    response_class=HTMLResponse,
    response_model=None,
    include_in_schema=False,
)
def dashboard_users(
    request: Request,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> HTMLResponse | RedirectResponse:
    lang = resolve_lang(request)
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse("/login?next=/dashboard/users", status_code=303)
    if not user.can("manage_users"):
        return forbidden_page(lang, "/dashboard/users")
    return HTMLResponse(
        render_users_page(user, list_users(conn, user.workspace_id), lang=lang),
        headers={"Cache-Control": "no-store"},
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m behyaab.auth",
        description="Manage dashboard users.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    create = subparsers.add_parser("create-user", help="create a dashboard user")
    create.add_argument("--workspace-id", required=True, type=UUID)
    create.add_argument("--email", required=True)
    create.add_argument("--password")
    create.add_argument("--name", default="")
    create.add_argument("--role", choices=tuple(DEFAULT_ROLES), default="owner")
    args = parser.parse_args(argv)
    if args.command == "create-user":
        password = args.password
        if password is None:
            password = getpass.getpass("Password: ")
        if not settings.database_url:
            parser.error("BEHYAAB_DATABASE_URL is not set")
        with psycopg.connect(settings.database_url, autocommit=True) as conn:
            try:
                user = create_user(
                    conn,
                    args.workspace_id,
                    args.email,
                    password,
                    role=args.role,
                    name=args.name,
                )
            except (LookupError, ValueError) as exc:
                parser.error(str(exc))
        print(
            f"created dashboard user {user.email} ({user.role})"
            f" in workspace {user.workspace_id}"
        )
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
