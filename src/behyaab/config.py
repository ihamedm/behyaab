"""Application configuration loaded from environment variables."""

import os
from dataclasses import dataclass
from pathlib import Path


def _bool(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.lower() in ("1", "true", "yes")


@dataclass(frozen=True)
class Settings:
    app_name: str = "behyaab"
    environment: str = "development"
    log_level: str = "INFO"
    debug: bool = False
    tasks_dir: str = ""
    database_url: str = ""
    embedding_model: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    embedding_cache_dir: str = ""

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            app_name=os.environ.get("BEHYAAB_APP_NAME", "behyaab"),
            environment=os.environ.get("BEHYAAB_ENV", "development"),
            log_level=os.environ.get("BEHYAAB_LOG_LEVEL", "INFO").upper(),
            debug=_bool("BEHYAAB_DEBUG"),
            tasks_dir=os.environ.get("BEHYAAB_TASKS_DIR", ""),
            database_url=os.environ.get("BEHYAAB_DATABASE_URL", ""),
            embedding_model=os.environ.get(
                "BEHYAAB_EMBEDDING_MODEL",
                "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
            ),
            embedding_cache_dir=os.environ.get(
                "BEHYAAB_EMBEDDING_CACHE_DIR",
                str(Path.home() / ".cache" / "behyaab" / "embeddings"),
            ),
        )


settings = Settings.from_env()
