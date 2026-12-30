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
from behyaab.ui import LOGO_SVG, icon, page_head, shell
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
        "manage_workflows",
        "view_collections",
        "view_workflows",
        "view_usage",
        "view_dashboard",
    ),
    "admin": (
        "manage_collections",
        "manage_providers",
        "manage_workflows",
        "view_collections",
        "view_workflows",
        "view_usage",
        "view_dashboard",
    ),
    "viewer": (
        "view_collections",
        "view_workflows",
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
    "manage_workflows": "مدیریت گردش‌کارها",
    "view_collections": "مشاهده کالکشن‌ها",
    "view_workflows": "مشاهده گردش‌کارها",
    "view_usage": "مشاهده مصرف و هزینه",
    "view_dashboard": "مشاهده داشبورد",
}
PERMISSION_LABELS_EN = {
    "manage_workspace": "Manage workspace",
    "manage_users": "Manage users",
    "manage_collections": "Manage collections and data",
    "manage_providers": "Manage language models",
    "manage_workflows": "Manage workflows",
    "view_collections": "View collections",
    "view_workflows": "View workflows",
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
    user=None,
    active: str | None = None,
) -> str:
    return shell(title, body, lang=lang, user=user, active=active, next_path=next_path)


def render_login_page(
    *,
    next_path: str = "/dashboard",
    email: str = "",
    error: str | None = None,
    lang: str = "fa",
) -> str:
    error_html = (
        f'<div class="k-alert k-alert--error k-alert--sm" role="alert">'
        f'<span class="k-alert__icon">{icon("warning")}</span>'
        f'<div class="k-alert__content">{esc(error)}</div></div>'
        if error
        else ""
    )
    title = tr(lang, "ورود به داشبورد بهیاب", "Sign in to Behyaab")
    body = f"""<div class="kx-auth">
<article class="k-card kx-auth-card">
<div class="kx-auth-logo">{LOGO_SVG}<span>بهیاب · Behyaab</span></div>
<h1 class="k-card__title" style="text-align:center">{esc(title)}</h1>
<p class="k-card__description" style="text-align:center;margin-bottom:var(--k-space-5)">{tr(lang, "برای مدیریت داده‌ها، مدل‌ها و مصرف وارد شوید.", "Sign in to manage data, models and usage.")}</p>
{error_html}
<form method="post" action="/login">
<input type="hidden" name="next" value="{esc(_safe_next(next_path))}">
<div class="k-field">
  <label class="k-label" for="email">{tr(lang, "ایمیل", "Email")}</label>
  <div class="k-input"><input class="k-input__control" id="email" name="email"
    type="email" autocomplete="username" required value="{esc(email)}"></div>
</div>
<div class="k-field">
  <label class="k-label" for="password">{tr(lang, "گذرواژه", "Password")}</label>
  <div class="k-input"><input class="k-input__control" id="password" name="password"
    type="password" autocomplete="current-password" required></div>
</div>
<button type="submit" class="k-btn k-btn--primary k-btn--block" style="margin-block-start:var(--k-space-4)">{tr(lang, "ورود", "Sign in")}</button>
</form>
</article>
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
        f'<span class="k-badge k-badge--brand k-badge--sm">{esc(_label(lang, PERMISSION_LABELS_FA, PERMISSION_LABELS_EN, name))}</span>'
        for name in sorted(user.permissions)
    )
    role_label = _label(lang, ROLE_LABELS_FA, ROLE_LABELS_EN, user.role)

    def link_card(
        href: str | None, title: str, desc: str, icon_name: str, soon: str = ""
    ) -> str:
        soon_html = (
            f'<span class="k-badge k-badge--warning k-badge--sm">{esc(soon)}</span>'
            if soon
            else ""
        )
        heading = (
            f'<a class="k-card__title" href="{href}">{esc(title)}</a>'
            if href
            else f'<h3 class="k-card__title">{esc(title)}</h3>'
        )
        card_cls = "k-card k-card--interactive" if href else "k-card"
        tag = "a" if href else "div"
        attrs = f' href="{href}"' if href else ""
        return (
            f'<{tag} class="{card_cls}"{attrs}><div class="k-card__header">'
            f'<span class="kx-card-icon">{icon(icon_name)}</span>'
            f"<div>{heading}"
            f'<p class="k-card__description">{esc(desc)}</p></div></div>'
            f"{soon_html}</{tag}>"
        )

    users_card = (
        link_card(
            "/dashboard/users",
            tr(lang, "کاربران", "Users"),
            tr(
                lang,
                "کاربران و نقش‌های این فضای کاری.",
                "Users and roles in this workspace.",
            ),
            "users",
        )
        if user.can("manage_users")
        else ""
    )
    collections_card = (
        link_card(
            "/dashboard/collections",
            tr(lang, "کالکشن‌ها و داده‌ها", "Collections & data"),
            tr(
                lang,
                "نگاشت فیلدها، ورود داده و وضعیت نمایه‌سازی.",
                "Field mapping, data import and indexing status.",
            ),
            "database",
        )
        if user.can("view_collections")
        else ""
    )
    providers_title = tr(lang, "مدل‌های زبانی", "Language models")
    providers_text = tr(
        lang,
        "کلیدهای ابری، مدل محلی و ترتیب جایگزینی.",
        "Cloud keys, local model and fallback order.",
    )
    providers_card = (
        link_card(
            "/dashboard/providers", providers_title, providers_text, "key"
        )
        if user.can("manage_providers")
        else link_card(
            None,
            providers_title,
            providers_text,
            "key",
            tr(
                lang,
                "نیازمند دسترسی مدیریت مدل‌ها",
                "Requires model management permission",
            ),
        )
    )
    analytics_card = (
        link_card(
            "/dashboard/analytics",
            tr(lang, "آمار و تحلیل", "Analytics"),
            tr(
                lang,
                "پرس‌وجوهای پرتکرار، جست‌وجوهای بدون نتیجه، کلیک‌ها و امتیازها.",
                "Top queries, zero-result searches, clicks and ratings.",
            ),
            "chart-bar",
        )
        if user.can("view_usage")
        else ""
    )
    playground_title = tr(lang, "جست‌وجو و پرسش", "Search & ask")
    playground_text = tr(
        lang,
        "آزمایش جست‌وجو و پاسخ استناددار روی داده‌ها.",
        "Test search and cited answers on your data.",
    )
    playground_card = (
        link_card(
            "/dashboard/playground",
            playground_title,
            playground_text,
            "search",
        )
        if user.can("view_collections")
        else link_card(
            None,
            playground_title,
            playground_text,
            "search",
            tr(
                lang,
                "نیازمند دسترسی مشاهده کالکشن‌ها",
                "Requires collection view permission",
            ),
        )
    )
    workflows_card = ""
    if user.can("view_workflows") or user.can("manage_workflows"):
        workflows_card = link_card(
            "/dashboard/workflows",
            tr(lang, "گردش‌کارها", "Workflows"),
            tr(
                lang,
                "ساخت و ویرایش گرافیکی گردش‌کارهای جست‌وجو و پاسخ.",
                "Build and edit search and answer workflows visually.",
            ),
            "workflow",
        )
    retention_card = ""
    if user.can("manage_workspace"):
        retention_card = f"""<article class="k-card">
  <div class="k-card__header">
    <h3 class="k-card__title">{tr(lang, "نگهداری آمار", "Analytics retention")}</h3>
    <p class="k-card__description">{tr(lang, "رویدادهای قدیمی‌تر از این بازه توسط worker حذف می‌شوند. پیش از ذخیره، اطلاعات شخصی مانند ایمیل و شماره تلفن در payload رویدادها پوشانده می‌شود.", "Events older than this window are deleted by the worker. Personal data such as emails and phone numbers are masked in event payloads before saving.")}</p>
  </div>
  <form method="post" action="/dashboard/retention" class="kx-inline-form">
    <div class="k-field" style="flex:1;min-width:170px">
      <label class="k-label" for="event_retention_days">{tr(lang, "نگهداری رویدادهای آماری (روز)", "Keep analytics events for (days)")}</label>
      <div class="k-input"><input class="k-input__control" id="event_retention_days"
        name="event_retention_days" type="number" min="{MIN_RETENTION_DAYS}"
        max="{MAX_RETENTION_DAYS}" value="{retention_days}" required></div>
    </div>
    <button type="submit" class="k-btn k-btn--primary">{tr(lang, "ذخیره", "Save")}</button>
  </form>
</article>"""
    domains_card = ""
    if user.can("manage_workspace"):
        domains_value = ", ".join(allowed_domains)
        domains_card = f"""<article class="k-card">
  <div class="k-card__header">
    <h3 class="k-card__title">{tr(lang, "دامنه‌های مجاز ویجت", "Widget allowed domains")}</h3>
    <p class="k-card__description">{tr(lang, "فقط این دامنه‌ها می‌توانند ویجت را در iframe نمایش دهند (با هدر Content-Security-Policy). فهرست خالی یعنی هر دامنه‌ای مجاز است. نمونه: https://example.com, *.example.com", "Only these domains may frame the widget (via the Content-Security-Policy header). An empty list allows any domain. Example: https://example.com, *.example.com")}</p>
  </div>
  <form method="post" action="/dashboard/widget-domains" class="kx-inline-form">
    <div class="k-field" style="flex:1;min-width:170px">
      <label class="k-label" for="allowed_domains">{tr(lang, "دامنه‌های مجاز (با ویرگول جدا کنید)", "Allowed domains (comma-separated)")}</label>
      <div class="k-input"><input class="k-input__control" id="allowed_domains"
        name="allowed_domains" dir="ltr" value="{esc(domains_value)}"
        placeholder="https://example.com, *.example.com"></div>
    </div>
    <button type="submit" class="k-btn k-btn--primary">{tr(lang, "ذخیره", "Save")}</button>
  </form>
</article>"""
    http_card = ""
    if user.can("manage_providers"):
        allowlist_value = ", ".join(http_allowlist)
        if http_secrets:
            secret_rows = "".join(
                "<tr>"
                f'<td class="k-table__primary kx-ltr">{esc(secret.name)}</td>'
                "<td>"
                '<form method="post" action="/dashboard/workflow-http/secrets/delete">'
                f'<input type="hidden" name="secret_name" value="{esc(secret.name)}">'
                f'<button type="submit" class="k-btn k-btn--danger k-btn--sm">{tr(lang, "حذف", "Delete")}</button></form>'
                "</td></tr>"
                for secret in http_secrets
            )
            secrets_html = (
                '<div class="k-table-wrap"><table class="k-table"><thead><tr>'
                f"<th>{tr(lang, 'نام راز', 'Secret name')}</th>"
                f"<th>{tr(lang, 'عملیات', 'Actions')}</th>"
                f"</tr></thead><tbody>{secret_rows}</tbody></table></div>"
            )
        else:
            secrets_html = f'<p class="k-card__description">{tr(lang, "هنوز راز HTTP ثبت نشده است.", "No HTTP secrets yet.")}</p>'
        http_card = f"""<article class="k-card">
  <div class="k-card__header">
    <h3 class="k-card__title">{tr(lang, "گره HTTP در جریان‌های کاری", "Workflow HTTP node")}</h3>
    <p class="k-card__description">{tr(lang, "فقط میزبان‌های این فهرست (دقیق یا *.example.com، حداکثر ۵۰ مورد) اجازهٔ فراخوانی HTTP دارند؛ فهرست خالی گره HTTP را غیرفعال می‌کند. رازها رمزنگاری‌شده ذخیره می‌شوند و فقط با نام در هدرها یا auth ارجاع می‌یابند.", "Only hosts in this list (exact or *.example.com, maximum 50) may be called by the HTTP node; an empty list disables it. Secrets are stored encrypted and referenced by name in headers or auth.")}</p>
  </div>
  <form method="post" action="/dashboard/workflow-http/allowlist" class="kx-inline-form">
    <div class="k-field" style="flex:1;min-width:170px">
      <label class="k-label" for="http_allowlist">{tr(lang, "میزبان‌های مجاز (با ویرگول جدا کنید)", "Allowed hosts (comma-separated)")}</label>
      <div class="k-input"><input class="k-input__control" id="http_allowlist"
        name="http_allowlist" dir="ltr" value="{esc(allowlist_value)}"
        placeholder="api.example.com, *.example.com"></div>
    </div>
    <button type="submit" class="k-btn k-btn--primary">{tr(lang, "ذخیره", "Save")}</button>
  </form>
  <h3 class="kx-card-subtitle">{tr(lang, "رازهای HTTP", "HTTP secrets")}</h3>
  {secrets_html}
  <form method="post" action="/dashboard/workflow-http/secrets" class="kx-inline-form">
    <div class="k-field" style="flex:1;min-width:160px">
      <label class="k-label" for="http_secret_name">{tr(lang, "نام راز", "Secret name")}</label>
      <div class="k-input"><input class="k-input__control" id="http_secret_name"
        name="secret_name" dir="ltr" required pattern="[A-Za-z_][A-Za-z0-9_]*"
        placeholder="api_key"></div>
    </div>
    <div class="k-field" style="flex:2;min-width:200px">
      <label class="k-label" for="http_secret_value">{tr(lang, "مقدار راز", "Secret value")}</label>
      <div class="k-input"><input class="k-input__control" id="http_secret_value"
        name="secret_value" type="password" dir="ltr" autocomplete="new-password"
        required></div>
    </div>
    <button type="submit" class="k-btn k-btn--primary">{tr(lang, "ذخیره راز", "Save secret")}</button>
  </form>
</article>"""
    notice_html = (
        f'<div class="k-alert k-alert--success" role="status">'
        f'<span class="k-alert__icon">{icon("check")}</span>'
        f'<div class="k-alert__content">{esc(notice)}</div></div>'
        if notice
        else ""
    )
    error_html = (
        f'<div class="k-alert k-alert--error" role="alert">'
        f'<span class="k-alert__icon">{icon("warning")}</span>'
        f'<div class="k-alert__content">{esc(error)}</div></div>'
        if error
        else ""
    )
    title = tr(lang, "داشبورد بهیاب", "Behyaab dashboard")
    account_html = f"""<article class="k-card">
  <div class="k-card__header">
    <h3 class="k-card__title">{tr(lang, "حساب کاربری", "Account")}</h3>
  </div>
  <dl class="k-dl__list">
    <div class="k-dl__item"><dt class="k-dl__label">{tr(lang, "کاربر", "User")}</dt><dd class="k-dl__value">{esc(user.display_name)}</dd></div>
    <div class="k-dl__item"><dt class="k-dl__label">{tr(lang, "ایمیل", "Email")}</dt><dd class="k-dl__value kx-ltr">{esc(user.email)}</dd></div>
    <div class="k-dl__item"><dt class="k-dl__label">{tr(lang, "نقش", "Role")}</dt><dd class="k-dl__value">{esc(role_label)}</dd></div>
    <div class="k-dl__item"><dt class="k-dl__label">{tr(lang, "دسترسی‌ها", "Permissions")}</dt><dd class="k-dl__value kx-perms">{permissions}</dd></div>
  </dl>
</article>"""
    body = (
        page_head(
            title,
            meta_html=f'{tr(lang, "فضای کاری", "Workspace")}: {esc(user.workspace_name)}',
        )
        + notice_html
        + error_html
        + account_html
        + retention_card
        + domains_card
        + http_card
        + f'<div class="kx-card-grid">{collections_card}{analytics_card}'
        f"{providers_card}{workflows_card}{playground_card}{users_card}</div>"
    )
    return page_shell(
        title,
        body,
        lang=lang,
        next_path="/dashboard",
        user=user,
        active="/dashboard",
    )


def render_users_page(
    user: DashboardUser, users: list[DashboardUser], lang: str = "fa"
) -> str:
    rows = "".join(
        "<tr>"
        f'<td class="k-table__primary">{esc(item.display_name)}</td>'
        f'<td class="kx-ltr">{esc(item.email)}</td>'
        f"<td>{esc(_label(lang, ROLE_LABELS_FA, ROLE_LABELS_EN, item.role))}</td>"
        "</tr>"
        for item in users
    )
    title = tr(lang, "کاربران فضای کاری", "Workspace users")
    body = (
        page_head(
            title,
            meta_html=esc(user.workspace_name),
            actions_html=(
                f'<a class="k-btn k-btn--tertiary k-btn--sm" href="/dashboard">'
                f"{icon('chevron-right-rtl' if lang == 'fa' else 'chevron-left')}"
                f"{esc(tr(lang, 'بازگشت به داشبورد', 'Back to dashboard'))}</a>"
            ),
        )
        + '<article class="k-card k-card--pad-none">'
        '<div class="k-table-wrap"><table class="k-table"><thead><tr>'
        f"<th>{tr(lang, 'کاربر', 'User')}</th>"
        f"<th>{tr(lang, 'ایمیل', 'Email')}</th>"
        f"<th>{tr(lang, 'نقش', 'Role')}</th>"
        f"</tr></thead><tbody>{rows}</tbody></table></div></article>"
    )
    return page_shell(
        title,
        body,
        lang=lang,
        next_path="/dashboard/users",
        user=user,
        active="/dashboard/users",
    )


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
