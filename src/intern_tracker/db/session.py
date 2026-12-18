"""SQLAlchemy 2.0 engine, session factory, and non-destructive schema initialization."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, event, inspect, text
from sqlalchemy.orm import Session, sessionmaker

from intern_tracker.config import DATA_DIR, get_settings
from intern_tracker.db.migrations import apply_phase44_migration, apply_phase5_migration
from intern_tracker.db.models import Base


def create_db_engine(database_url: str | None = None, echo: bool = False) -> Engine:
    """Create a SQLAlchemy engine for PostgreSQL or SQLite."""
    settings = get_settings(database_url)
    url = settings.database_url
    connect_args: dict[str, Any] = {}
    if url.startswith("sqlite"):
        connect_args["check_same_thread"] = False
        connect_args["timeout"] = 15.0
        if url != "sqlite:///:memory:":
            db_file = Path(url.removeprefix("sqlite:///"))
            db_file.parent.mkdir(parents=True, exist_ok=True)

    engine = create_engine(url, echo=echo, future=True, connect_args=connect_args)

    if url.startswith("sqlite"):
        @event.listens_for(engine, "connect")
        def _set_sqlite_pragma(dbapi_connection: Any, _connection_record: Any) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON;")
            cursor.execute("PRAGMA busy_timeout=5000;")
            cursor.close()

    return engine


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Create a bound SQLAlchemy 2.0 sessionmaker."""
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def _execute_sql_file(engine: Engine, sql_path: Path) -> None:
    sql_text = sql_path.read_text(encoding="utf-8")
    with engine.begin() as conn:
        for statement in [s.strip() for s in sql_text.split(";") if s.strip()]:
            conn.execute(text(statement))


def init_database(engine: Engine) -> dict[str, Any]:
    """Initialize schema non-destructively.

    - Never drops, alters, or recreates an existing `companies` table.
    - On PostgreSQL, runs `companies_schema.sql` only if `companies` does not yet exist,
      then applies `enrichment_schema.sql` (`CREATE TABLE IF NOT EXISTS`).
    - On SQLite, creates missing tables via `Base.metadata.create_all(checkfirst=True)`.
    """
    inspector = inspect(engine)
    existing_before = set(inspector.get_table_names())

    if engine.dialect.name == "postgresql":
        if "companies" not in existing_before:
            _execute_sql_file(engine, DATA_DIR / "companies_schema.sql")
        _execute_sql_file(engine, DATA_DIR / "enrichment_schema.sql")
        _execute_sql_file(engine, DATA_DIR / "jobs_schema.sql")
        migration_info = apply_phase44_migration(engine)
        phase5_info = apply_phase5_migration(engine)
    else:
        Base.metadata.create_all(bind=engine, checkfirst=True)
        migration_info = apply_phase44_migration(engine)
        phase5_info = apply_phase5_migration(engine)

    existing_after = set(inspect(engine).get_table_names())
    created = sorted(existing_after - existing_before)
    return {
        "dialect": engine.dialect.name,
        "companies_existed": "companies" in existing_before,
        "tables_created": created,
        "tables_present": sorted(existing_after),
        "phase44_migration": migration_info,
        "phase5_migration": phase5_info,
    }
