"""Shared Kashi-based page shell for server-rendered pages (P11.1).

All dashboard and public pages are assembled here so navigation, branding and
layout stay identical everywhere. Markup uses Kashi design-system classes
(``k-*``); the small ``kx-*`` classes are Behyaab layout glue defined in
``static/brand.css``.
"""

from __future__ import annotations

import html
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from behyaab.i18n import html_dir, html_lang, lang_switch_html, tr

_ICON_DIR = Path(__file__).parent / "static" / "icons"

LOGO_SVG = (
    '<svg width="22" height="22" viewBox="0 0 24 24" fill="none"'
    ' stroke="currentColor" stroke-width="2" stroke-linecap="round"'
    ' stroke-linejoin="round" aria-hidden="true">'
    '<path d="M 12 2 L 2 7 L 12 12 L 22 7 Z M 2 17 L 12 22 L 22 17'
    ' M 2 12 L 12 17 L 22 12"/></svg>'
)


def esc(value: object) -> str:
    return html.escape(str(value), quote=True)


@lru_cache(maxsize=None)
def _icon_svg(name: str) -> str:
    path = _ICON_DIR / f"{name}.svg"
    if not path.is_file():
        return ""
    return path.read_text(encoding="utf-8")


def icon(name: str, *, size: int | None = None) -> str:
    """Inline a bundled SVG icon (inherits currentColor)."""
    svg = _icon_svg(name)
    if not svg or size is None:
        return svg
    return svg.replace('width="20"', f'width="{size}"', 1).replace(
        'height="20"', f'height="{size}"', 1
    )


@dataclass(frozen=True)
class NavItem:
    href: str
    label_fa: str
    label_en: str
    icon_name: str
    permission: str | None = None
    any_of: tuple[str, ...] = ()


@dataclass(frozen=True)
class NavGroup:
    label_fa: str
    label_en: str
    items: tuple[NavItem, ...]


NAV_GROUPS: tuple[NavGroup, ...] = (
    NavGroup(
        "نمای کلی",
        "Overview",
        (NavItem("/dashboard", "خانه", "Home", "layers", "view_dashboard"),),
    ),
    NavGroup(
        "داده‌ها",
        "Data",
        (
            NavItem(
                "/dashboard/collections",
                "کالکشن‌ها",
                "Collections",
                "database",
                "view_collections",
            ),
            NavItem(
                "/dashboard/jobs", "کارها", "Jobs", "clock", "view_collections"
            ),
            NavItem(
                "/dashboard/crawler",
                "خزنده وب",
                "Crawler",
                "external",
                "view_collections",
            ),
        ),
    ),
    NavGroup(
        "هوش مصنوعی",
        "AI",
        (
            NavItem(
                "/dashboard/playground",
                "آزمایشگاه",
                "Playground",
                "search",
                "view_collections",
            ),
            NavItem(
                "/dashboard/workflows",
                "گردش‌کارها",
                "Workflows",
                "workflow",
                None,
                ("view_workflows", "manage_workflows"),
            ),
            NavItem(
                "/dashboard/providers",
                "مدل‌های زبانی",
                "Models",
                "key",
                "manage_providers",
            ),
        ),
    ),
    NavGroup(
        "بینش",
        "Insights",
        (
            NavItem(
                "/dashboard/analytics",
                "آمار و تحلیل",
                "Analytics",
                "chart-bar",
                "view_usage",
            ),
        ),
    ),
    NavGroup(
        "فضای کاری",
        "Workspace",
        (
            NavItem(
                "/dashboard/users", "کاربران", "Users", "users", "manage_users"
            ),
        ),
    ),
)


def _visible(user, item: NavItem) -> bool:
    if item.any_of:
        return any(user.can(name) for name in item.any_of)
    return item.permission is None or user.can(item.permission)


def _is_active(href: str, active: str) -> bool:
    if active == href:
        return True
    return href != "/dashboard" and active.startswith(href)


def _side_item(item: NavItem, lang: str, active: str) -> str:
    current = ' aria-current="page"' if _is_active(item.href, active) else ""
    label = esc(tr(lang, item.label_fa, item.label_en))
    return (
        f'<a class="k-sidenav__item" href="{item.href}"{current}>'
        f"{icon(item.icon_name)}"
        f'<span class="k-sidenav__text">{label}</span></a>'
    )


def side_nav_html(user, lang: str, active: str) -> str:
    groups = []
    for group in NAV_GROUPS:
        items = [item for item in group.items if _visible(user, item)]
        if not items:
            continue
        rows = "".join(_side_item(item, lang, active) for item in items)
        groups.append(
            f'<div class="k-sidenav__group">'
            f'<span class="k-sidenav__label">{esc(tr(lang, group.label_fa, group.label_en))}</span>'
            f"{rows}</div>"
        )
    footer = (
        '<div class="k-sidenav__footer">'
        f'<a class="k-sidenav__item" href="/roadmap">{icon("book")}'
        f'<span class="k-sidenav__text">{esc(tr(lang, "نقشه راه", "Roadmap"))}</span></a>'
        "</div>"
    )
    return (
        '<aside class="k-sidenav kx-side" aria-label="'
        f'{esc(tr(lang, "پیمایش اصلی", "Main navigation"))}">'
        f'<a class="kx-brand" href="/dashboard">{LOGO_SVG}'
        f"<span>بهیاب</span></a>"
        f'<nav class="kx-side-nav">{"".join(groups)}</nav>'
        f"{footer}</aside>"
    )


def navbar_html(user, lang: str, next_path: str) -> str:
    theme_label = tr(lang, "پوسته", "Theme")
    sign_out = tr(lang, "خروج", "Sign out")
    display = (
        getattr(user, "display_name", "")
        or getattr(user, "name", "")
        or getattr(user, "email", "")
    )
    initials = display[:1]
    return (
        '<header class="k-navbar k-navbar--sticky kx-topbar"><div class="k-navbar__inner">'
        f'<a class="k-navbar__brand kx-brand-mobile" href="/dashboard">{LOGO_SVG}'
        "<span>بهیاب</span></a>"
        '<div class="k-navbar__actions">'
        f'<span class="kx-workspace" title="{esc(tr(lang, "فضای کاری", "Workspace"))}">{esc(user.workspace_name)}</span>'
        f'<span class="k-avatar k-avatar--sm k-avatar--brand" role="img" aria-label="{esc(display)}">'
        f'<span aria-hidden="true">{esc(initials)}</span></span>'
        f'<button type="button" class="k-btn k-btn--tertiary k-btn--icon k-btn--sm" data-toggle-theme aria-label="{esc(theme_label)}" title="{esc(theme_label)}">'
        f'{icon("moon")}<span class="k-sr-only">{esc(theme_label)}</span></button>'
        f'<span class="kx-lang">{lang_switch_html(lang, next_path)}</span>'
        f'<form method="post" action="/logout" class="kx-signout">'
        f'<button type="submit" class="k-btn k-btn--tertiary k-btn--sm">{esc(sign_out)}</button></form>'
        "</div></div></header>"
    )


def page_head(
    title: str,
    *,
    description: str = "",
    meta_html: str = "",
    actions_html: str = "",
) -> str:
    desc = (
        f'<p class="kx-page-desc">{esc(description)}</p>' if description else ""
    )
    meta = f'<div class="kx-page-meta">{meta_html}</div>' if meta_html else ""
    actions = (
        f'<div class="kx-page-actions">{actions_html}</div>' if actions_html else ""
    )
    return (
        f'<div class="kx-page-head"><div><h1 class="kx-page-title">{esc(title)}</h1>'
        f"{desc}{meta}</div>{actions}</div>"
    )


def shell(
    title: str,
    body: str,
    *,
    lang: str = "fa",
    user=None,
    active: str | None = None,
    next_path: str = "/dashboard",
    extra_head: str = "",
) -> str:
    """Full HTML document with the Kashi shell (sidebar for dashboard users)."""
    if user is not None:
        nav = side_nav_html(user, lang, active or next_path)
        top = navbar_html(user, lang, next_path)
        content = (
            f'<div class="kx-app kx-app--panel">{nav}'
            f'<div class="kx-main">{top}<main class="kx-page" id="k-main">{body}</main></div></div>'
        )
    else:
        theme_label = tr(lang, "پوسته", "Theme")
        content = (
            '<div class="kx-app"><main class="kx-standalone">'
            f'<div class="kx-util">{lang_switch_html(lang, next_path)}'
            f'<button type="button" class="k-btn k-btn--tertiary k-btn--icon k-btn--sm" data-toggle-theme aria-label="{esc(theme_label)}" title="{esc(theme_label)}">'
            f"{icon('moon')}</button></div>"
            f"{body}</main></div>"
        )
    return f"""<!doctype html>
<html lang="{html_lang(lang)}" dir="{html_dir(lang)}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)}</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'%3E%3Ccircle cx='8' cy='8' r='6' fill='%232740ed'/%3E%3C/svg%3E">
<link rel="stylesheet" href="/static/tokens.css">
<link rel="stylesheet" href="/static/kashi/kashi.css">
<link rel="stylesheet" href="/static/brand.css">
<link rel="stylesheet" href="/static/shared.css">
<link rel="stylesheet" href="/static/app.css">
<script src="/static/theme.js"></script>
{extra_head}
</head>
<body>
{content}
</body>
</html>"""
