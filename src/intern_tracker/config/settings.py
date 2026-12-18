"""Runtime configuration for Intern Tracker."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent.parent
DATA_DIR = PROJECT_ROOT / "data"
DEFAULT_SQLITE_PATH = DATA_DIR / "intern_tracker.db"

load_dotenv(PROJECT_ROOT / ".env")


@dataclass(frozen=True)
class Settings:
    """Application settings loaded from environment variables."""

    database_url: str
    http_timeout_seconds: float
    http_max_retries: int
    http_backoff_base_seconds: float
    http_backoff_max_seconds: float
    per_domain_concurrency: int
    per_domain_min_delay_seconds: float
    global_concurrency: int
    user_agent: str
    enable_browser_fallback: bool
    browser_timeout_ms: int
    log_level: str
    connector_max_pages: int = 80
    connector_max_jobs_per_company: int = 2000

    @property
    def is_postgres(self) -> bool:
        return self.database_url.startswith("postgresql")

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")


def get_settings(database_url: str | None = None) -> Settings:
    """Load settings with an optional explicit database_url override."""
    env_db = database_url if database_url is not None else os.getenv("DATABASE_URL", "").strip()
    if not env_db:
        env_db = f"sqlite:///{DEFAULT_SQLITE_PATH.as_posix()}"

    return Settings(
        database_url=env_db,
        http_timeout_seconds=float(os.getenv("HTTP_TIMEOUT_SECONDS", "15.0")),
        http_max_retries=int(os.getenv("HTTP_MAX_RETRIES", "3")),
        http_backoff_base_seconds=float(os.getenv("HTTP_BACKOFF_BASE_SECONDS", "1.0")),
        http_backoff_max_seconds=float(os.getenv("HTTP_BACKOFF_MAX_SECONDS", "12.0")),
        per_domain_concurrency=int(os.getenv("PER_DOMAIN_CONCURRENCY", "2")),
        per_domain_min_delay_seconds=float(os.getenv("PER_DOMAIN_MIN_DELAY_SECONDS", "1.0")),
        global_concurrency=int(os.getenv("GLOBAL_CONCURRENCY", "8")),
        user_agent=os.getenv(
            "USER_AGENT",
            "InternTrackerBot/0.2 (+personal-research-tool; respects-robots-and-limits)",
        ),
        enable_browser_fallback=os.getenv("ENABLE_BROWSER_FALLBACK", "true").lower()
        in {"1", "true", "yes"},
        browser_timeout_ms=int(os.getenv("BROWSER_TIMEOUT_MS", "15000")),
        log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
        connector_max_pages=int(os.getenv("CONNECTOR_MAX_PAGES", "80")),
        connector_max_jobs_per_company=int(os.getenv("CONNECTOR_MAX_JOBS_PER_COMPANY", "2000")),
    )
