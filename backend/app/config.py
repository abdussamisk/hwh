"""Application configuration loaded from environment variables / .env files."""

from __future__ import annotations

from functools import lru_cache
import os
from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SLAPP_",
        env_file=(str(PROJECT_ROOT / ".env"), str(BACKEND_ROOT / ".env")),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Storage
    db_path: str = "backend/data/slapp.db"

    # Auth (empty value disables that mechanism for local development)
    api_key: str = ""
    webhook_secret: str = ""

    # Ingestion pipeline
    queue_maxsize: int = 20000
    queue_backpressure_threshold: float = 0.8
    batch_max_events: int = 100
    batch_max_latency_ms: int = 100
    dedup_cache_size: int = 50000

    # Workers
    deterministic_workers: int = 4
    ai_workers: int = 2
    job_max_attempts: int = 3
    job_poll_interval_ms: int = 25
    job_backoff_base_ms: int = 250

    # Detection & correlation
    incident_lookback_minutes: int = 60
    topology_max_hops: int = 3
    ewma_alpha: float = 0.3
    ewma_min_samples: int = 5
    zscore_threshold: float = 3.0
    cold_hist_rate: float = 0.2

    # AI Triage Gate
    ai_risk_threshold: float = 70.0
    ai_cache_ttl_seconds: int = 900
    ai_max_calls_per_min: int = 10
    ai_timeout_seconds: float = 30.0
    ai_breaker_failure_threshold: int = 5
    ai_breaker_open_seconds: float = 60.0

    # LLM provider (OpenAI-compatible; existing free OpenCode model configuration).
    # When no API key is configured the investigator degrades to deterministic fallback.
    llm_base_url: str = "https://opencode.ai/zen/v1"
    llm_model: str = "deepseek-v4.1-flash-free"
    llm_api_key: str = ""
    llm_temperature: float = 0.1
    llm_max_tokens: int = 1200

    # Presentation
    cors_origins: str = "*"
    sse_heartbeat_seconds: float = 15.0
    sse_queue_size: int = 200
    log_level: str = "INFO"

    # Hindsight long-term memory (accepts HINDSIGHT_* or SLAPP_HINDSIGHT_*)
    hindsight_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "hindsight_enabled", "HINDSIGHT_ENABLED", "SLAPP_HINDSIGHT_ENABLED"
        ),
    )
    hindsight_base_url: str = Field(
        default="",
        validation_alias=AliasChoices(
            "hindsight_base_url", "HINDSIGHT_BASE_URL", "SLAPP_HINDSIGHT_BASE_URL"
        ),
    )
    hindsight_api_key: str = Field(
        default="",
        validation_alias=AliasChoices(
            "hindsight_api_key", "HINDSIGHT_API_KEY", "SLAPP_HINDSIGHT_API_KEY"
        ),
    )
    hindsight_bank_id: str = Field(
        default="slapp-ops",
        validation_alias=AliasChoices(
            "hindsight_bank_id", "HINDSIGHT_BANK_ID", "SLAPP_HINDSIGHT_BANK_ID"
        ),
    )
    hindsight_project_scope: str = Field(
        default="slapp",
        validation_alias=AliasChoices(
            "hindsight_project_scope",
            "HINDSIGHT_PROJECT_SCOPE",
            "SLAPP_HINDSIGHT_PROJECT_SCOPE",
        ),
    )
    hindsight_timeout_seconds: float = Field(
        default=5.0,
        validation_alias=AliasChoices(
            "hindsight_timeout_seconds",
            "HINDSIGHT_TIMEOUT_SECONDS",
            "SLAPP_HINDSIGHT_TIMEOUT_SECONDS",
        ),
    )
    hindsight_recall_max_tokens: int = Field(
        default=1500,
        validation_alias=AliasChoices(
            "hindsight_recall_max_tokens",
            "HINDSIGHT_RECALL_MAX_TOKENS",
            "SLAPP_HINDSIGHT_RECALL_MAX_TOKENS",
        ),
    )
    hindsight_recall_budget: str = Field(
        default="mid",
        validation_alias=AliasChoices(
            "hindsight_recall_budget",
            "HINDSIGHT_RECALL_BUDGET",
            "SLAPP_HINDSIGHT_RECALL_BUDGET",
        ),
    )
    hindsight_reflect_budget: str = Field(
        default="low",
        validation_alias=AliasChoices(
            "hindsight_reflect_budget",
            "HINDSIGHT_REFLECT_BUDGET",
            "SLAPP_HINDSIGHT_REFLECT_BUDGET",
        ),
    )
    hindsight_reflect_timeout_seconds: float = Field(
        default=15.0,
        validation_alias=AliasChoices(
            "hindsight_reflect_timeout_seconds",
            "HINDSIGHT_REFLECT_TIMEOUT_SECONDS",
            "SLAPP_HINDSIGHT_REFLECT_TIMEOUT_SECONDS",
        ),
    )
    hindsight_breaker_failure_threshold: int = Field(
        default=3,
        validation_alias=AliasChoices(
            "hindsight_breaker_failure_threshold",
            "HINDSIGHT_BREAKER_FAILURE_THRESHOLD",
            "SLAPP_HINDSIGHT_BREAKER_FAILURE_THRESHOLD",
        ),
    )
    hindsight_breaker_open_seconds: float = Field(
        default=60.0,
        validation_alias=AliasChoices(
            "hindsight_breaker_open_seconds",
            "HINDSIGHT_BREAKER_OPEN_SECONDS",
            "SLAPP_HINDSIGHT_BREAKER_OPEN_SECONDS",
        ),
    )
    hindsight_retain_workers: int = Field(
        default=1,
        validation_alias=AliasChoices(
            "hindsight_retain_workers",
            "HINDSIGHT_RETAIN_WORKERS",
            "SLAPP_HINDSIGHT_RETAIN_WORKERS",
        ),
    )
    hindsight_retain_max_attempts: int = Field(
        default=3,
        validation_alias=AliasChoices(
            "hindsight_retain_max_attempts",
            "HINDSIGHT_RETAIN_MAX_ATTEMPTS",
            "SLAPP_HINDSIGHT_RETAIN_MAX_ATTEMPTS",
        ),
    )

    @property
    def resolved_db_path(self) -> Path:
        if self.db_path == "backend/data/slapp.db" and os.environ.get("VERCEL"):
            return Path("/tmp/slapp.db")
        path = Path(self.db_path)
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        return path

    @property
    def cors_origin_list(self) -> list[str]:
        raw = self.cors_origins.strip()
        if not raw or raw == "*":
            return ["*"]
        return [item.strip() for item in raw.split(",") if item.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
