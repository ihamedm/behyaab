"""Workspace model providers with encrypted API keys and fallback order (P6.3)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from urllib.parse import urlparse
from uuid import UUID

import psycopg
from cryptography.fernet import Fernet, InvalidToken

from behyaab.config import settings
from behyaab.fallback import FallbackGenerator, create_fallback_generator
from behyaab.generation import (
    Generator,
    LocalGenerator,
    OpenAICompatibleGenerator,
)
from behyaab.i18n import tr

logger = logging.getLogger("behyaab.providers")

PROVIDER_KINDS = ("cloud", "local")
DEFAULT_ORDER = ("cloud", "local")
DEFAULT_BASE_URLS = {"cloud": "", "local": "http://localhost:11434/v1"}
DEFAULT_TIMEOUTS = {"cloud": 30.0, "local": 120.0}
MAX_URL_CHARS = 500
MAX_MODEL_CHARS = 200


class ProviderConfigError(ValueError):
    """Provider settings are invalid or the encryption key is unavailable."""


@dataclass(frozen=True)
class ProviderSettings:
    kind: str
    enabled: bool
    base_url: str
    model: str
    api_key_encrypted: str
    timeout_seconds: float
    priority: int

    @property
    def has_api_key(self) -> bool:
        return bool(self.api_key_encrypted)


@dataclass(frozen=True)
class ProviderInput:
    enabled: bool
    base_url: str
    model: str
    timeout_seconds: float
    # None keeps the stored key, "" clears it, any other string replaces it.
    api_key: str | None = None


def _fernet(lang: str = "fa") -> Fernet:
    key = (settings.provider_encryption_key or "").strip()
    if not key:
        raise ProviderConfigError(
            tr(
                lang,
                "کلید رمزنگاری تنظیم نشده است؛ متغیر محیطی "
                "BEHYAAB_PROVIDER_ENCRYPTION_KEY را تنظیم کنید.",
                "Encryption key is not configured; set the "
                "BEHYAAB_PROVIDER_ENCRYPTION_KEY environment variable.",
            )
        )
    try:
        return Fernet(key.encode("ascii"))
    except (TypeError, ValueError) as exc:
        raise ProviderConfigError(
            tr(
                lang,
                "مقدار BEHYAAB_PROVIDER_ENCRYPTION_KEY نامعتبر است.",
                "BEHYAAB_PROVIDER_ENCRYPTION_KEY is invalid.",
            )
        ) from exc


def encryption_key_configured() -> bool:
    try:
        _fernet()
    except ProviderConfigError:
        return False
    return True


def encrypt_key(api_key: str, lang: str = "fa") -> str:
    if not api_key:
        return ""
    return _fernet(lang).encrypt(api_key.encode("utf-8")).decode("ascii")


def decrypt_key(token: str, lang: str = "fa") -> str:
    if not token:
        return ""
    fernet = _fernet(lang)
    try:
        return fernet.decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, TypeError) as exc:
        raise ProviderConfigError(
            tr(
                lang,
                "کلید ذخیره‌شده با کلید رمزنگاری فعلی خوانده نشد.",
                "The stored key could not be decrypted with the current encryption key.",
            )
        ) from exc


def load_provider_settings(
    conn: psycopg.Connection, workspace_id: UUID
) -> list[ProviderSettings]:
    rows = conn.execute(
        "SELECT kind, enabled, base_url, model, api_key_encrypted,"
        " timeout_seconds, priority"
        " FROM workspace_providers WHERE workspace_id = %s"
        " ORDER BY priority, kind",
        (workspace_id,),
    ).fetchall()
    return [
        ProviderSettings(
            kind=row[0],
            enabled=row[1],
            base_url=row[2],
            model=row[3],
            api_key_encrypted=row[4],
            timeout_seconds=row[5],
            priority=row[6],
        )
        for row in rows
    ]


def _validate(
    kind: str, item: ProviderInput, lang: str = "fa"
) -> tuple[bool, str, str, float]:
    base_url = item.base_url.strip()
    model = item.model.strip()
    if len(base_url) > MAX_URL_CHARS:
        raise ProviderConfigError(
            tr(
                lang,
                "نشانی سرویس بیش از حد طولانی است.",
                "Service URL is too long.",
            )
        )
    if len(model) > MAX_MODEL_CHARS:
        raise ProviderConfigError(
            tr(lang, "نام مدل بیش از حد طولانی است.", "Model name is too long.")
        )
    if not item.timeout_seconds > 0:
        raise ProviderConfigError(
            tr(
                lang,
                "مهلت درخواست مدل باید مثبت باشد.",
                "Model request timeout must be positive.",
            )
        )
    if item.enabled:
        if not base_url:
            raise ProviderConfigError(
                tr(
                    lang,
                    f"برای مدل {kind} فعال، نشانی سرویس لازم است.",
                    f"A service URL is required for an enabled {kind} model.",
                )
            )
        if not model:
            raise ProviderConfigError(
                tr(
                    lang,
                    f"برای مدل {kind} فعال، نام مدل لازم است.",
                    f"A model name is required for an enabled {kind} model.",
                )
            )
    if base_url:
        parsed = urlparse(base_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ProviderConfigError(
                tr(
                    lang,
                    "نشانی سرویس باید یک URL معتبر http یا https باشد.",
                    "Service URL must be a valid http or https URL.",
                )
            )
    return item.enabled, base_url, model, float(item.timeout_seconds)


def save_provider_settings(
    conn: psycopg.Connection,
    workspace_id: UUID,
    inputs: dict[str, ProviderInput],
    order: tuple[str, str],
    lang: str = "fa",
) -> None:
    if len(order) != 2 or set(order) != set(PROVIDER_KINDS):
        raise ProviderConfigError(
            tr(lang, "ترتیب جایگزینی نامعتبر است.", "Fallback order is invalid.")
        )
    existing = {
        row[0]: row[1]
        for row in conn.execute(
            "SELECT kind, api_key_encrypted FROM workspace_providers"
            " WHERE workspace_id = %s",
            (workspace_id,),
        ).fetchall()
    }
    prepared: dict[str, tuple[bool, str, str, str, float]] = {}
    for kind in PROVIDER_KINDS:
        item = inputs.get(kind)
        if item is None:
            raise ProviderConfigError(
                tr(
                    lang,
                    f"تنظیمات مدل {kind} کامل نیست.",
                    f"Settings for the {kind} model are incomplete.",
                )
            )
        enabled, base_url, model, timeout = _validate(kind, item, lang)
        if item.api_key is None:
            encrypted = existing.get(kind, "")
        else:
            cleaned_key = item.api_key.strip()
            encrypted = encrypt_key(cleaned_key, lang)
        prepared[kind] = (enabled, base_url, model, encrypted, timeout)
    with conn.transaction():
        for priority, kind in enumerate(order, start=1):
            enabled, base_url, model, encrypted, timeout = prepared[kind]
            conn.execute(
                "INSERT INTO workspace_providers"
                " (workspace_id, kind, enabled, base_url, model,"
                "  api_key_encrypted, timeout_seconds, priority)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"
                " ON CONFLICT (workspace_id, kind) DO UPDATE SET"
                " enabled = EXCLUDED.enabled, base_url = EXCLUDED.base_url,"
                " model = EXCLUDED.model,"
                " api_key_encrypted = EXCLUDED.api_key_encrypted,"
                " timeout_seconds = EXCLUDED.timeout_seconds,"
                " priority = EXCLUDED.priority, updated_at = now()",
                (
                    workspace_id,
                    kind,
                    enabled,
                    base_url,
                    model,
                    encrypted,
                    timeout,
                    priority,
                ),
            )


def create_workspace_fallback_generator(
    conn: psycopg.Connection, workspace_id: UUID
) -> FallbackGenerator:
    """Build the fallback chain from workspace settings, or env settings if unset."""
    rows = load_provider_settings(conn, workspace_id)
    if not rows:
        return create_fallback_generator()
    order = tuple(row.kind for row in rows)
    if set(order) != set(PROVIDER_KINDS):
        order = tuple(
            dict.fromkeys(
                order + tuple(kind for kind in DEFAULT_ORDER if kind not in order)
            )
        )
    generators: dict[str, Generator] = {}
    for row in rows:
        if not row.enabled:
            continue
        try:
            api_key = decrypt_key(row.api_key_encrypted)
        except ProviderConfigError as exc:
            logger.warning(
                "skipping provider kind=%s workspace_id=%s: stored API key"
                " cannot be decrypted (%s)",
                row.kind,
                workspace_id,
                exc,
            )
            continue
        try:
            if row.kind == "cloud":
                generators[row.kind] = OpenAICompatibleGenerator(
                    base_url=row.base_url,
                    model=row.model,
                    api_key=api_key,
                    timeout_seconds=row.timeout_seconds,
                )
            else:
                generators[row.kind] = LocalGenerator(
                    base_url=row.base_url,
                    model=row.model,
                    api_key=api_key,
                    timeout_seconds=row.timeout_seconds,
                )
        except ValueError as exc:
            logger.warning(
                "skipping invalid provider kind=%s workspace_id=%s: %s",
                row.kind,
                workspace_id,
                exc,
            )
    return FallbackGenerator(
        cloud=generators.get("cloud"),
        local=generators.get("local"),
        order=order,
    )
