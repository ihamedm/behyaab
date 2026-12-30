"""Application configuration loaded from environment variables."""

import os
from dataclasses import dataclass
from pathlib import Path


def _bool(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.lower() in ("1", "true", "yes")


def _float(name: str, default: float) -> float:
    value = os.environ.get(name)
    if value is None:
        return default
    return float(value)


@dataclass(frozen=True)
class Settings:
    app_name: str = "behyaab"
    environment: str = "development"
    log_level: str = "INFO"
    debug: bool = False
    tasks_dir: str = ""
    database_url: str = ""
    embedding_model: str = "Xenova/multilingual-e5-small"
    embedding_cache_dir: str = ""
    reranker_model: str = "BAAI/bge-reranker-v2-m3-int8"
    reranker_cache_dir: str = ""
    verifier_model: str = ""
    verifier_cache_dir: str = ""
    query_dictionary_path: str = ""
    cloud_llm_enabled: bool = True
    cloud_llm_base_url: str = ""
    cloud_llm_api_key: str = ""
    cloud_llm_model: str = ""
    cloud_llm_timeout_seconds: float = 30.0
    cloud_llm_input_cost_per_million_usd: float = 0.0
    cloud_llm_output_cost_per_million_usd: float = 0.0
    daily_spend_limit_usd: float = 0.0
    monthly_spend_limit_usd: float = 0.0
    session_cookie_secure: bool = False
    api_rate_limit_per_minute: int = 600
    local_llm_enabled: bool = True
    local_llm_base_url: str = "http://localhost:11434/v1"
    local_llm_api_key: str = ""
    local_llm_model: str = ""
    local_llm_timeout_seconds: float = 120.0
    provider_encryption_key: str = ""
    crawl_timeout_seconds: float = 10.0
    crawl_max_pages: int = 50
    crawl_max_bytes: int = 2_000_000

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
                "Xenova/multilingual-e5-small",
            ),
            embedding_cache_dir=os.environ.get(
                "BEHYAAB_EMBEDDING_CACHE_DIR",
                str(Path.home() / ".cache" / "behyaab" / "embeddings"),
            ),
            reranker_model=os.environ.get(
                "BEHYAAB_RERANKER_MODEL",
                "BAAI/bge-reranker-v2-m3-int8",
            ),
            reranker_cache_dir=os.environ.get(
                "BEHYAAB_RERANKER_CACHE_DIR",
                str(Path.home() / ".cache" / "behyaab" / "rerankers"),
            ),
            verifier_model=os.environ.get("BEHYAAB_VERIFIER_MODEL", ""),
            verifier_cache_dir=os.environ.get(
                "BEHYAAB_VERIFIER_CACHE_DIR",
                str(Path.home() / ".cache" / "behyaab" / "verifier"),
            ),
            query_dictionary_path=os.environ.get("BEHYAAB_QUERY_DICTIONARY", ""),
            cloud_llm_enabled=_bool("BEHYAAB_CLOUD_LLM_ENABLED", True),
            cloud_llm_base_url=os.environ.get("BEHYAAB_CLOUD_LLM_BASE_URL", ""),
            cloud_llm_api_key=os.environ.get("BEHYAAB_CLOUD_LLM_API_KEY", ""),
            cloud_llm_model=os.environ.get("BEHYAAB_CLOUD_LLM_MODEL", ""),
            cloud_llm_timeout_seconds=_float("BEHYAAB_CLOUD_LLM_TIMEOUT_SECONDS", 30.0),
            cloud_llm_input_cost_per_million_usd=_float(
                "BEHYAAB_CLOUD_LLM_INPUT_COST_PER_MILLION_USD", 0.0
            ),
            cloud_llm_output_cost_per_million_usd=_float(
                "BEHYAAB_CLOUD_LLM_OUTPUT_COST_PER_MILLION_USD", 0.0
            ),
            daily_spend_limit_usd=_float("BEHYAAB_DAILY_SPEND_LIMIT_USD", 0.0),
            monthly_spend_limit_usd=_float("BEHYAAB_MONTHLY_SPEND_LIMIT_USD", 0.0),
            session_cookie_secure=_bool("BEHYAAB_SESSION_COOKIE_SECURE", False),
            api_rate_limit_per_minute=max(
                0, int(os.environ.get("BEHYAAB_RATE_LIMIT_PER_MINUTE", "600"))
            ),
            local_llm_enabled=_bool("BEHYAAB_LOCAL_LLM_ENABLED", True),
            local_llm_base_url=os.environ.get(
                "BEHYAAB_LOCAL_LLM_BASE_URL", "http://localhost:11434/v1"
            ),
            local_llm_api_key=os.environ.get("BEHYAAB_LOCAL_LLM_API_KEY", ""),
            local_llm_model=os.environ.get("BEHYAAB_LOCAL_LLM_MODEL", ""),
            local_llm_timeout_seconds=_float(
                "BEHYAAB_LOCAL_LLM_TIMEOUT_SECONDS", 120.0
            ),
            provider_encryption_key=os.environ.get(
                "BEHYAAB_PROVIDER_ENCRYPTION_KEY", ""
            ),
            crawl_timeout_seconds=_float("BEHYAAB_CRAWL_TIMEOUT_SECONDS", 10.0),
            crawl_max_pages=int(os.environ.get("BEHYAAB_CRAWL_MAX_PAGES", "50")),
            crawl_max_bytes=int(os.environ.get("BEHYAAB_CRAWL_MAX_BYTES", "2000000")),
        )


settings = Settings.from_env()
