"""Shared pytest fixtures for Phase 2 tests."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from intern_tracker.config import Settings
from intern_tracker.db import create_db_engine, create_session_factory, init_database


@pytest.fixture()
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture()
def sqlite_engine(tmp_path: Path) -> Engine:
    db_file = tmp_path / "test_intern_tracker.db"
    engine = create_db_engine(f"sqlite:///{db_file.as_posix()}")
    init_database(engine)
    return engine


@pytest.fixture()
def session_factory(sqlite_engine: Engine) -> sessionmaker[Session]:
    return create_session_factory(sqlite_engine)


@pytest.fixture()
def fast_settings(tmp_path: Path) -> Settings:
    db_file = tmp_path / "test_intern_tracker.db"
    return Settings(
        database_url=f"sqlite:///{db_file.as_posix()}",
        http_timeout_seconds=5.0,
        http_max_retries=1,
        http_backoff_base_seconds=0.01,
        http_backoff_max_seconds=0.05,
        per_domain_concurrency=2,
        per_domain_min_delay_seconds=0.0,
        global_concurrency=4,
        user_agent="InternTrackerTest/0.2",
        enable_browser_fallback=True,
        browser_timeout_ms=5000,
        log_level="WARNING",
    )
