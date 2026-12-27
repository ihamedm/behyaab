"""UI language selection and Persian/English helpers (P6.7)."""

from __future__ import annotations

from urllib.parse import quote

from fastapi import Request

LANG_COOKIE = "behyaab_lang"
DEFAULT_LANG = "fa"
SUPPORTED_LANGS = ("fa", "en")


def resolve_lang(request: Request) -> str:
    requested = request.query_params.get("lang")
    if requested in SUPPORTED_LANGS:
        return requested
    cookie = request.cookies.get(LANG_COOKIE)
    return cookie if cookie in SUPPORTED_LANGS else DEFAULT_LANG


def tr(lang: str, fa: str, en: str) -> str:
    return en if lang == "en" else fa


def html_lang(lang: str) -> str:
    return "en" if lang == "en" else "fa"


def html_dir(lang: str) -> str:
    return "ltr" if lang == "en" else "rtl"


def digits(lang: str, value: object) -> str:
    if lang == "en":
        return str(value)
    return str(value).translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))


def lang_switch_url(lang: str, next_path: str) -> str:
    target = "fa" if lang == "en" else "en"
    return f"/lang/{target}?next={quote(next_path, safe='/')}"


def lang_switch_html(lang: str, next_path: str) -> str:
    label = "فارسی" if lang == "en" else "English"
    return (
        f'<div class="lang-switch"><a href="{lang_switch_url(lang, next_path)}">'
        f"{label}</a></div>"
    )
