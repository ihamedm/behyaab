"""Database connection and SQL migration runner.

Migrations live in ``migrations/*.sql`` at the repository root and are
applied in filename order, each once, recorded in ``schema_migrations``.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import psycopg

from behyaab.config import settings

DEFAULT_MIGRATIONS_DIR = Path(__file__).resolve().parent.parent.parent / "migrations"
_MIGRATION_LOCK_ID = 0x62687962  # "bhyb"


def _migrations_dir() -> Path:
    cwd_migrations = Path.cwd() / "migrations"
    if cwd_migrations.is_dir():
        return cwd_migrations
    return DEFAULT_MIGRATIONS_DIR


def apply_migrations(conn: psycopg.Connection) -> list[str]:
    """Apply pending SQL migrations in order and return applied versions."""
    applied: list[str] = []
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (_MIGRATION_LOCK_ID,))
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            " version text PRIMARY KEY,"
            " applied_at timestamptz NOT NULL DEFAULT now()"
            ")"
        )
        done = {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}
        for path in sorted(_migrations_dir().glob("*.sql")):
            version = path.name
            if version in done:
                continue
            conn.execute(path.read_text(encoding="utf-8"))
            conn.execute(
                "INSERT INTO schema_migrations (version) VALUES (%s)", (version,)
            )
            applied.append(version)
    return applied


def migrate(database_url: str | None = None) -> list[str]:
    """Connect to the database and apply pending migrations."""
    url = database_url or settings.database_url
    if not url:
        raise RuntimeError("BEHYAAB_DATABASE_URL is not set")
    with psycopg.connect(url) as conn:
        return apply_migrations(conn)


def get_db() -> Iterator[psycopg.Connection]:
    """Yield an autocommit connection for a request."""
    if not settings.database_url:
        raise RuntimeError("BEHYAAB_DATABASE_URL is not set")
    with psycopg.connect(settings.database_url, autocommit=True) as conn:
        yield conn


if __name__ == "__main__":
    applied = migrate()
    print(f"applied {len(applied)} migration(s): {', '.join(applied) or 'none'}")
