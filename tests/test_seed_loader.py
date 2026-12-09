"""Tests for non-destructive DB initialization and idempotent seed loading."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

from sqlalchemy import func, inspect, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from intern_tracker.config import DATA_DIR
from intern_tracker.db import Company, CompanyEnrichment, init_database
from intern_tracker.services.seed_loader import load_companies_from_json


def test_load_all_241_companies_without_uuid_changes(session_factory) -> None:
    raw = json.loads((DATA_DIR / "companies.json").read_text(encoding="utf-8"))
    expected_ids = {uuid.UUID(r["company_id"]): r for r in raw}
    assert len(expected_ids) == 241

    with session_factory() as session:
        summary = load_companies_from_json(session, mode="insert-only")
        assert summary["inserted"] == 241
        assert summary["skipped"] == 0

        loaded = session.scalars(select(Company)).all()
        assert len(loaded) == 241
        for row in loaded:
            orig = expected_ids[row.company_id]
            assert row.company_name == orig["company_name"]
            assert row.description == orig["description"]
            assert row.original_category == orig["original_category"]
            assert row.original_location_text == orig["original_location_text"]
            assert row.data_source == orig["data_source"]


def test_seed_loader_is_idempotent_and_preserves_verified_data(session_factory) -> None:
    with session_factory() as session:
        first = load_companies_from_json(session, mode="insert-only")
        assert first["inserted"] == 241

        # Simulate verified enrichment on one record
        razorpay = session.scalar(select(Company).where(Company.company_name == "Razorpay"))
        assert razorpay is not None
        razorpay.careers_url = "https://razorpay.com/jobs/"
        razorpay.ats_provider = "Greenhouse"
        razorpay.ats_identifier = "razorpaysoftware"
        razorpay.internship_eligible = "Yes"
        session.commit()

        second = load_companies_from_json(session, mode="insert-only")
        assert second["inserted"] == 0
        assert second["skipped"] == 241

        third = load_companies_from_json(session, mode="safe-upsert")
        assert third["inserted"] == 0
        assert third["updated"] == 0

        count = session.scalar(select(func.count()).select_from(Company))
        enr_count = session.scalar(select(func.count()).select_from(CompanyEnrichment))
        assert count == 241
        assert enr_count == 241

        razorpay_after = session.scalar(select(Company).where(Company.company_name == "Razorpay"))
        assert razorpay_after is not None
        assert razorpay_after.careers_url == "https://razorpay.com/jobs/"
        assert razorpay_after.ats_provider == "Greenhouse"
        assert razorpay_after.internship_eligible == "Yes"


def test_init_database_is_non_destructive_and_postgres_ddl_valid(sqlite_engine) -> None:
    res = init_database(sqlite_engine)
    assert res["companies_existed"] is True
    assert set(res["tables_present"]) >= {
        "companies",
        "company_enrichments",
        "enrichment_field_evidence",
        "enrichment_audit_logs",
    }

    # Verify PostgreSQL DDL SQL files and SQLAlchemy PG compilation
    enrichment_sql = (DATA_DIR / "enrichment_schema.sql").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS company_enrichments" in enrichment_sql
    assert "CREATE TABLE IF NOT EXISTS enrichment_field_evidence" in enrichment_sql
    assert "CREATE TABLE IF NOT EXISTS enrichment_audit_logs" in enrichment_sql
    assert "ALTER TABLE companies" not in enrichment_sql.upper()
    assert "DROP TABLE" not in enrichment_sql.upper()

    pg_ddl = str(CreateTable(CompanyEnrichment.__table__).compile(dialect=postgresql.dialect()))
    assert "UUID" in pg_ddl
    assert "TIMESTAMPTZ" in pg_ddl or "TIMESTAMP WITH TIME ZONE" in pg_ddl
    assert "companies" in inspect(sqlite_engine).get_table_names()
