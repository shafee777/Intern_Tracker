"""Checkpoint 1 tests: Phase 3 additive schema, SQLAlchemy models, constraints, and migration idempotency."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine, func, inspect, select, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.schema import CreateTable

from intern_tracker.config import DATA_DIR
from intern_tracker.db import (
    Company,
    CompanyEnrichment,
    Job,
    JobDiscoveryRun,
    JobStatusHistory,
    create_session_factory,
    init_database,
)
from intern_tracker.services.seed_loader import load_companies_from_json


def test_additive_migration_preserves_phase1_and_phase2_data(sqlite_engine, session_factory) -> None:
    with session_factory() as session:
        load_companies_from_json(session, mode="insert-only")
        atlassian = session.scalar(select(Company).where(Company.company_name == "Atlassian"))
        assert atlassian is not None
        atlassian.ats_provider = "iCIMS"
        atlassian.ats_identifier = "careers-apac-atlassian"
        enr = session.scalar(
            select(CompanyEnrichment).where(CompanyEnrichment.company_id == atlassian.company_id)
        )
        assert enr is not None
        enr.enrichment_status = "VERIFIED"
        session.commit()
        saved_uuid = atlassian.company_id

    # Running init_database again must be idempotent and non-destructive
    res = init_database(sqlite_engine)
    assert res["companies_existed"] is True
    assert set(res["tables_present"]) >= {
        "companies",
        "company_enrichments",
        "enrichment_field_evidence",
        "enrichment_audit_logs",
        "job_discovery_runs",
        "jobs",
        "job_status_history",
    }

    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(Company)) == 241
        atl_after = session.get(Company, saved_uuid)
        assert atl_after is not None
        assert atl_after.ats_provider == "iCIMS"
        assert atl_after.ats_identifier == "careers-apac-atlassian"


def test_postgres_jobs_ddl_and_sqlalchemy_compilation() -> None:
    sql_text = (DATA_DIR / "jobs_schema.sql").read_text(encoding="utf-8")
    upper = sql_text.upper()
    assert "CREATE TABLE IF NOT EXISTS JOB_DISCOVERY_RUNS" in upper
    assert "CREATE TABLE IF NOT EXISTS JOBS" in upper
    assert "CREATE TABLE IF NOT EXISTS JOB_STATUS_HISTORY" in upper
    assert "ALTER TABLE COMPANIES" not in upper
    assert "DROP TABLE" not in upper

    for model in (JobDiscoveryRun, Job, JobStatusHistory):
        pg_ddl = str(CreateTable(model.__table__).compile(dialect=postgresql.dialect()))
        assert "UUID" in pg_ddl
        assert "TIMESTAMP WITH TIME ZONE" in pg_ddl or "TIMESTAMPTZ" in pg_ddl


def test_job_discovery_run_completeness_and_job_provenance_roundtrip(session_factory) -> None:
    with session_factory() as session:
        load_companies_from_json(session, mode="insert-only")
        company = session.scalar(select(Company).where(Company.company_name == "Atomicwork"))
        assert company is not None

        now = datetime.now(timezone.utc)
        run = JobDiscoveryRun(
            run_id=uuid.uuid4(),
            batch_run_id=uuid.uuid4(),
            company_id=company.company_id,
            source_provider="Polymer",
            connector_name="polymer_webflow_html",
            source_scope="atomicwork.com/company/careers",
            source_endpoint="https://www.atomicwork.com/company/careers",
            discovery_status="SUCCESS",
            is_full_sync=True,
            pagination_complete=True,
            source_coverage="FULL",
            sync_started_at=now,
            sync_completed_at=now,
            raw_count=1,
            normalized_count=1,
            new_count=1,
        )
        session.add(run)
        session.flush()

        job = Job(
            id=uuid.uuid4(),
            company_id=company.company_id,
            external_job_id="krikcyeifwby",
            source_provider="Polymer",
            connector_name="polymer_webflow_html",
            source_board_identifier="atomicwork",
            source_scope="atomicwork.com/company/careers",
            last_seen_run_id=run.run_id,
            title="Software Engineer Intern",
            original_job_title="Software Engineer Intern",
            canonical_role="Software Engineering Intern",
            role_family="Software Engineering",
            role_specialization=["Backend Engineering"],
            role_classification_confidence="High",
            role_classification_method="rule_title_and_description",
            employment_type="INTERNSHIP",
            experience_level="INTERNSHIP",
            graduation_year_eligibility="UNCLEAR",
            location="Bengaluru",
            normalized_location="Bengaluru",
            country="India",
            workplace_type="REMOTE",
            remote_eligibility="REMOTE_GLOBAL_UNVERIFIED",
            status="OPEN",
            raw_payload={"title": "Software Engineer Intern", "remote": True},
            extraction_metadata={"method": "html_detail_page"},
            field_provenance={
                "workplace_type": {"value": "REMOTE", "source_type": "EXPLICIT"},
                "remote_eligibility": {"value": "REMOTE_GLOBAL_UNVERIFIED", "source_type": "INFERRED"},
            },
            content_hash="abc123",
            canonical_url="https://www.atomicwork.com/careers/krikcyeifwby",
            deduplication_key="ext:Polymer:krikcyeifwby",
        )
        session.add(job)
        session.flush()

        hist = JobStatusHistory(
            history_id=uuid.uuid4(),
            job_id=job.id,
            run_id=run.run_id,
            previous_status=None,
            new_status="OPEN",
            reason="Initial discovery from verified careers page",
        )
        session.add(hist)
        session.commit()

        loaded = session.get(Job, job.id)
        assert loaded is not None
        assert loaded.source_provider == "Polymer"
        assert loaded.connector_name == "polymer_webflow_html"
        assert loaded.workplace_type == "REMOTE"
        assert loaded.remote_eligibility == "REMOTE_GLOBAL_UNVERIFIED"
        assert loaded.field_provenance["workplace_type"]["source_type"] == "EXPLICIT"
        assert len(loaded.status_history) == 1


def test_dedup_constraints_and_nullable_external_id_behavior(session_factory) -> None:
    with session_factory() as session:
        load_companies_from_json(session, mode="insert-only")
        company = session.scalar(select(Company).where(Company.company_name == "Appsmith"))
        assert company is not None

        # Two jobs with external_job_id=None and identical title/location must be allowed if dedup keys differ
        j1 = Job(
            company_id=company.company_id,
            external_job_id=None,
            source_provider="Unknown",
            connector_name="generic_html",
            title="Software Engineer",
            original_job_title="Software Engineer",
            location="Bengaluru",
            content_hash="h1",
            deduplication_key="url:hash1",
        )
        j2 = Job(
            company_id=company.company_id,
            external_job_id=None,
            source_provider="Unknown",
            connector_name="generic_html",
            title="Software Engineer",
            original_job_title="Software Engineer",
            location="Bengaluru",
            content_hash="h2",
            deduplication_key="url:hash2",
        )
        session.add_all([j1, j2])
        session.commit()

        # Duplicate deduplication_key for same company must fail
        j_dup = Job(
            company_id=company.company_id,
            external_job_id=None,
            source_provider="Unknown",
            connector_name="generic_html",
            title="Software Engineer",
            original_job_title="Software Engineer",
            content_hash="h3",
            deduplication_key="url:hash1",
        )
        session.add(j_dup)
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

        # Duplicate (company_id, source_provider, external_job_id) when non-null must fail
        j_ext1 = Job(
            company_id=company.company_id,
            external_job_id="EXT-1",
            source_provider="Greenhouse",
            connector_name="greenhouse_api",
            title="Backend Intern",
            original_job_title="Backend Intern",
            content_hash="h4",
            deduplication_key="ext:Greenhouse:EXT-1",
        )
        j_ext2 = Job(
            company_id=company.company_id,
            external_job_id="EXT-1",
            source_provider="Greenhouse",
            connector_name="greenhouse_api",
            title="Backend Intern",
            original_job_title="Backend Intern",
            content_hash="h5",
            deduplication_key="other_key",
        )
        session.add(j_ext1)
        session.commit()
        session.add(j_ext2)
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()


def test_check_constraints_reject_invalid_enums(session_factory) -> None:
    with session_factory() as session:
        load_companies_from_json(session, mode="insert-only")
        company = session.scalar(select(Company).where(Company.company_name == "Atlassian"))
        assert company is not None

        bad_job = Job(
            company_id=company.company_id,
            source_provider="iCIMS",
            connector_name="icims_html",
            title="Intern",
            original_job_title="Intern",
            remote_eligibility="REMOTE_ASSUMED",  # invalid enum
            content_hash="bad",
            deduplication_key="k1",
        )
        session.add(bad_job)
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

        bad_run = JobDiscoveryRun(
            batch_run_id=uuid.uuid4(),
            company_id=company.company_id,
            connector_name="icims_html",
            discovery_status="INVALID_STATUS",
        )
        session.add(bad_run)
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()
