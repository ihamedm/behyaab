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
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from behyaab.config import settings
from behyaab.db import get_db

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

PERMISSION_LABELS_FA = {
    "manage_workspace": "مدیریت فضای کاری",
    "manage_users": "مدیریت کاربران",
    "manage_collections": "مدیریت کالکشن‌ها و داده‌ها",
    "manage_providers": "مدیریت مدل‌های زبانی",
    "view_collections": "مشاهده کالکشن‌ها",
    "view_usage": "مشاهده مصرف و هزینه",
    "view_dashboard": "مشاهده داشبورد",
}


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


def page_shell(title: str, body: str) -> str:
    return f"""<!doctype html>
<html lang="fa" dir="rtl">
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
td {{ text-align: right; padding: 8px; border-bottom: 1px solid var(--line); }}
tbody tr:last-child td {{ border-bottom: 0; }}
.success {{ background: #f0fdf4; color: #166534; border: 1px solid #bbf7d0;
  border-radius: 9px; padding: 8px 12px; font-size: 13px; margin-bottom: 12px; }}
select {{ border: 1px solid var(--line); border-radius: 9px; padding: 8px 10px;
  font: inherit; background: #fff; width: 100%; }}
table.dash {{ width: 100%; border-collapse: collapse; font-size: 14px; }}
table.dash th {{ color: #475569; font-size: 12px; background: #f8fafc;
  padding: 8px; border-bottom: 1px solid var(--line); text-align: right;
  white-space: nowrap; }}
table.dash td {{ padding: 8px; border-bottom: 1px solid var(--line);
  text-align: right; vertical-align: top; }}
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
{body}
</div>
</body>
</html>"""


def render_login_page(
    *,
    next_path: str = "/dashboard",
    email: str = "",
    error: str | None = None,
) -> str:
    error_html = f'<div class="error" role="alert">{esc(error)}</div>' if error else ""
    body = f"""<div class="card login">
<h1>ورود به داشبورد بهیاب</h1>
<p class="sub">برای مدیریت داده‌ها، مدل‌ها و مصرف وارد شوید.</p>
{error_html}
<form method="post" action="/login">
<input type="hidden" name="next" value="{esc(_safe_next(next_path))}">
<label for="email">ایمیل</label>
<input id="email" name="email" type="email" autocomplete="username"
  required value="{esc(email)}">
<label for="password">گذرواژه</label>
<input id="password" name="password" type="password"
  autocomplete="current-password" required>
<button type="submit">ورود</button>
</form>
</div>"""
    return page_shell("ورود به داشبورد بهیاب", body)


def render_dashboard(user: DashboardUser) -> str:
    permissions = "".join(
        f'<span class="badge">{esc(PERMISSION_LABELS_FA.get(name, name))}</span>'
        for name in sorted(user.permissions)
    )
    role_label = ROLE_LABELS_FA.get(user.role, user.role)
    users_card = ""
    if user.can("manage_users"):
        users_card = """<div class="card">
    <h2><a href="/dashboard/users">کاربران</a></h2>
    <p>کاربران و نقش‌های این فضای کاری.</p>
  </div>"""
    collections_card = ""
    if user.can("view_collections"):
        collections_card = """<div class="card">
    <h2><a href="/dashboard/collections">کالکشن‌ها و داده‌ها</a></h2>
    <p>نگاشت فیلدها، ورود داده و وضعیت نمایه‌سازی.</p>
  </div>"""
    if user.can("manage_providers"):
        providers_card = """<div class="card">
    <h2><a href="/dashboard/providers">مدل‌های زبانی</a></h2>
    <p>کلیدهای ابری، مدل محلی و ترتیب جایگزینی.</p>
  </div>"""
    else:
        providers_card = """<div class="card">
    <h2>مدل‌های زبانی</h2>
    <p>کلیدهای ابری، مدل محلی و ترتیب جایگزینی.</p>
    <span class="soon">نیازمند دسترسی مدیریت مدل‌ها</span>
  </div>"""
    if user.can("view_collections"):
        playground_card = """<div class="card">
    <h2><a href="/dashboard/playground">جست‌وجو و پرسش</a></h2>
    <p>آزمایش جست‌وجو و پاسخ استناددار روی داده‌ها.</p>
  </div>"""
    else:
        playground_card = """<div class="card">
    <h2>جست‌وجو و پرسش</h2>
    <p>آزمایش جست‌وجو و پاسخ استناددار روی داده‌ها.</p>
    <span class="soon">نیازمند دسترسی مشاهده کالکشن‌ها</span>
  </div>"""
    body = f"""<header>
  <div>
    <h1>داشبورد بهیاب</h1>
    <div class="meta">فضای کاری: {esc(user.workspace_name)}</div>
  </div>
  <form method="post" action="/logout">
    <button class="logout" type="submit">خروج</button>
  </form>
</header>
<div class="card">
  <h2>حساب کاربری</h2>
  <dl>
    <dt>کاربر</dt><dd>{esc(user.display_name)}</dd>
    <dt>ایمیل</dt><dd dir="ltr">{esc(user.email)}</dd>
    <dt>نقش</dt><dd>{esc(role_label)}</dd>
    <dt>دسترسی‌ها</dt><dd>{permissions}</dd>
  </dl>
</div>
<div class="grid">
  {collections_card}
  {providers_card}
  {playground_card}
  {users_card}
</div>"""
    return page_shell("داشبورد بهیاب", body)


def render_users_page(user: DashboardUser, users: list[DashboardUser]) -> str:
    rows = "".join(
        "<tr>"
        f"<td>{esc(item.display_name)}</td>"
        f'<td><span dir="ltr">{esc(item.email)}</span></td>'
        f"<td>{esc(ROLE_LABELS_FA.get(item.role, item.role))}</td>"
        "</tr>"
        for item in users
    )
    body = f"""<header>
  <div>
    <h1>کاربران فضای کاری</h1>
    <div class="meta">{esc(user.workspace_name)} · <a href="/dashboard">بازگشت به داشبورد</a></div>
  </div>
  <form method="post" action="/logout">
    <button class="logout" type="submit">خروج</button>
  </form>
</header>
<div class="card">
  <table style="width:100%;border-collapse:collapse;font-size:14px">
    <thead><tr>
      <th style="text-align:right;padding:8px;border-bottom:1px solid var(--line)">کاربر</th>
      <th style="text-align:right;padding:8px;border-bottom:1px solid var(--line)">ایمیل</th>
      <th style="text-align:right;padding:8px;border-bottom:1px solid var(--line)">نقش</th>
    </tr></thead>
    <tbody>{rows}</tbody>
  </table>
</div>"""
    return page_shell("کاربران فضای کاری", body)


def forbidden_page() -> HTMLResponse:
    return HTMLResponse(
        page_shell("دسترسی غیرمجاز", "<h1>دسترسی غیرمجاز</h1>"),
        status_code=403,
        headers={"Cache-Control": "no-store"},
    )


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
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is not None:
        response = RedirectResponse(
            _safe_next(next),
            status_code=303,
            headers={"Cache-Control": "no-store"},
        )
        return response
    response = HTMLResponse(
        render_login_page(next_path=_safe_next(next)),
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
    user = authenticate(conn, email, password)
    if user is None:
        logger.warning("dashboard login failed email=%s", normalize_email(email))
        return HTMLResponse(
            render_login_page(
                next_path=next_path,
                email=email,
                error="ایمیل یا گذرواژه نادرست است.",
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
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse("/login?next=/dashboard", status_code=303)
    if not user.can("view_dashboard"):
        return forbidden_page()
    return HTMLResponse(
        render_dashboard(user),
        headers={"Cache-Control": "no-store"},
    )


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
    user = resolve_session(conn, request.cookies.get(COOKIE_NAME))
    if user is None:
        return RedirectResponse("/login?next=/dashboard/users", status_code=303)
    if not user.can("manage_users"):
        return forbidden_page()
    return HTMLResponse(
        render_users_page(user, list_users(conn, user.workspace_id)),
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
