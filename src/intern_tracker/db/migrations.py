"""Idempotent and reversible Phase 4.4 schema migration helpers."""

from __future__ import annotations

from typing import Any

from sqlalchemy import Engine, inspect, text

from intern_tracker.db.models import (
    DiscoveryBatchRun,
    JobApplication,
    JobApplicationHistory,
    JobLifecycleEvent,
    ProviderSchedulerState,
    SchedulerControlState,
)

PHASE44_JOB_COLUMNS: tuple[tuple[str, str], ...] = (
    ("posted_at", "DATETIME"),
    ("source_updated_at", "DATETIME"),
    ("last_checked_at", "DATETIME"),
    ("lifecycle_state", "VARCHAR(20) NOT NULL DEFAULT 'OPEN'"),
    ("lifecycle_changed_at", "DATETIME"),
)

PHASE44_TABLES = (
    DiscoveryBatchRun.__table__,
    JobLifecycleEvent.__table__,
    ProviderSchedulerState.__table__,
    SchedulerControlState.__table__,
)

PHASE5_TABLES = (
    JobApplication.__table__,
    JobApplicationHistory.__table__,
)


def _column_sql_type(engine: Engine, sqlite_type: str) -> str:
    if engine.dialect.name == "postgresql":
        if sqlite_type.startswith("DATETIME"):
            return sqlite_type.replace("DATETIME", "TIMESTAMPTZ", 1)
    return sqlite_type


def apply_phase44_migration(engine: Engine) -> dict[str, Any]:
    """Non-destructively apply Phase 4.4 additive columns, backfill, and new tables."""
    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())

    added_columns: list[str] = []
    if "jobs" in existing_tables:
        existing_cols = {col["name"] for col in inspector.get_columns("jobs")}
        with engine.begin() as conn:
            for col_name, col_def in PHASE44_JOB_COLUMNS:
                if col_name not in existing_cols:
                    ddl_type = _column_sql_type(engine, col_def)
                    conn.execute(text(f"ALTER TABLE jobs ADD COLUMN {col_name} {ddl_type}"))
                    added_columns.append(col_name)

            if "posted_at" in added_columns:
                conn.execute(
                    text(
                        "UPDATE jobs SET posted_at = published_at "
                        "WHERE posted_at IS NULL AND published_at IS NOT NULL"
                    )
                )
            if "last_checked_at" in added_columns:
                conn.execute(
                    text(
                        "UPDATE jobs SET last_checked_at = COALESCE(last_verified_at, last_seen_at) "
                        "WHERE last_checked_at IS NULL"
                    )
                )
            if "lifecycle_state" in added_columns:
                conn.execute(
                    text(
                        "UPDATE jobs SET lifecycle_state = CASE "
                        "WHEN is_active = 0 OR status IN ('CLOSED','EXPIRED') THEN 'CLOSED' "
                        "ELSE 'OPEN' END"
                    )
                )
            if "lifecycle_changed_at" in added_columns:
                conn.execute(
                    text(
                        "UPDATE jobs SET lifecycle_changed_at = COALESCE(status_changed_at, first_seen_at) "
                        "WHERE lifecycle_changed_at IS NULL"
                    )
                )

            existing_indexes = {idx["name"] for idx in inspector.get_indexes("jobs")}
            if "idx_jobs_lifecycle_state" not in existing_indexes:
                conn.execute(
                    text("CREATE INDEX IF NOT EXISTS idx_jobs_lifecycle_state ON jobs (lifecycle_state)")
                )

    before_tables = set(inspect(engine).get_table_names())
    for tbl in PHASE44_TABLES:
        tbl.create(bind=engine, checkfirst=True)
    after_tables = set(inspect(engine).get_table_names())
    created_tables = sorted(after_tables - before_tables)

    return {
        "added_job_columns": added_columns,
        "created_tables": created_tables,
    }


def rollback_phase44_migration(engine: Engine) -> dict[str, Any]:
    """Safely reverse Phase 4.4 additive schema changes without touching existing jobs data."""
    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())
    dropped_tables: list[str] = []
    dropped_columns: list[str] = []

    with engine.begin() as conn:
        for table_name in (
            "scheduler_control_states",
            "provider_scheduler_states",
            "job_lifecycle_events",
            "discovery_batch_runs",
        ):
            if table_name in existing_tables:
                conn.execute(text(f"DROP TABLE IF EXISTS {table_name}"))
                dropped_tables.append(table_name)

        if "jobs" in existing_tables:
            existing_indexes = {idx["name"] for idx in inspector.get_indexes("jobs")}
            if "idx_jobs_lifecycle_state" in existing_indexes:
                conn.execute(text("DROP INDEX IF EXISTS idx_jobs_lifecycle_state"))

            existing_cols = {col["name"] for col in inspector.get_columns("jobs")}
            for col_name, _ in reversed(PHASE44_JOB_COLUMNS):
                if col_name in existing_cols:
                    conn.execute(text(f"ALTER TABLE jobs DROP COLUMN {col_name}"))
                    dropped_columns.append(col_name)

    return {
        "dropped_tables": dropped_tables,
        "dropped_columns": dropped_columns,
    }


def apply_phase5_migration(engine: Engine) -> dict[str, Any]:
    """Non-destructively apply Phase 5 application tracking tables."""
    before_tables = set(inspect(engine).get_table_names())
    for tbl in PHASE5_TABLES:
        tbl.create(bind=engine, checkfirst=True)
    after_tables = set(inspect(engine).get_table_names())
    return {"created_tables": sorted(after_tables - before_tables)}


def rollback_phase5_migration(engine: Engine) -> dict[str, Any]:
    """Safely reverse Phase 5 application tracking tables without touching jobs data."""
    existing_tables = set(inspect(engine).get_table_names())
    dropped_tables: list[str] = []
    with engine.begin() as conn:
        for table_name in ("job_application_history", "job_applications"):
            if table_name in existing_tables:
                conn.execute(text(f"DROP TABLE IF EXISTS {table_name}"))
                dropped_tables.append(table_name)
    return {"dropped_tables": dropped_tables}
