"""Comprehensive tests for Phase 5 schema, migrations, application tracking, feed, digests, CLI, and web API."""

from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from sqlalchemy import func, inspect, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from intern_tracker.config import DATA_DIR, get_candidate_profile
from intern_tracker.db import (
    Company,
    CompanyEnrichment,
    Job,
    JobApplication,
    JobApplicationHistory,
    JobLifecycleEvent,
    apply_phase5_migration,
    init_database,
    rollback_phase5_migration,
)
from intern_tracker.services import (
    DigestService,
    FeedFilter,
    FeedTrack,
    JobApplicationService,
    PersonalFeedService,
)
from intern_tracker.web import create_web_server
from scripts.phase5_feed import main as phase5_cli_main


def _seed_sample_jobs(session_factory, *, as_of: datetime) -> dict[str, uuid.UUID]:
    """Create a synthetic set of jobs across freshness, experience, variants, and reopened states."""
    co_id = uuid.uuid4()
    other_co_id = uuid.uuid4()
    job_ids: dict[str, uuid.UUID] = {}

    with session_factory() as session:
        c1 = Company(
            company_id=co_id,
            company_name="AcmeCloud",
            ats_provider="Greenhouse",
            ats_identifier="acmecloud",
            priority="P1",
            data_source="test",
        )
        c2 = Company(
            company_id=other_co_id,
            company_name="NovaAI",
            ats_provider="Lever",
            ats_identifier="novaai",
            priority="P1",
            data_source="test",
        )
        session.add_all(
            [
                c1,
                c2,
                CompanyEnrichment(company_id=co_id, enrichment_status="VERIFIED"),
                CompanyEnrichment(company_id=other_co_id, enrichment_status="VERIFIED"),
            ]
        )
        session.flush()

        def _make_job(
            key: str,
            *,
            company_id: uuid.UUID,
            title: str,
            emp_type: str,
            exp_level: str,
            min_yoe: float | None,
            max_yoe: float | None,
            loc: str,
            published_delta_days: float,
            first_seen_delta_hours: float,
            desc: str = "Python, Backend Development, REST APIs, Databases, Artificial Intelligence, Machine Learning, SQL, Docker.",
            role_family: str = "SOFTWARE_ENGINEERING",
        ) -> Job:
            jid = uuid.uuid4()
            job_ids[key] = jid
            return Job(
                id=jid,
                company_id=company_id,
                external_job_id=f"ext-{key}",
                source_provider="Greenhouse",
                connector_name="greenhouse_api",
                title=title,
                original_job_title=title,
                description_text=desc,
                canonical_role=title,
                role_family=role_family,
                role_classification_confidence="High",
                role_classification_method="taxonomy",
                employment_type=emp_type,
                experience_level=exp_level,
                min_experience_years=min_yoe,
                max_experience_years=max_yoe,
                country="India",
                location=loc,
                normalized_location=loc,
                workplace_type="ON_SITE",
                remote_eligibility="NOT_REMOTE",
                application_url=f"https://boards.greenhouse.io/acme/jobs/{key}",
                job_url=f"https://boards.greenhouse.io/acme/jobs/{key}",
                published_at=as_of - timedelta(days=published_delta_days),
                posted_at=as_of - timedelta(days=published_delta_days),
                first_seen_at=as_of - timedelta(hours=first_seen_delta_hours),
                last_seen_at=as_of,
                status="OPEN",
                lifecycle_state="OPEN",
                is_active=True,
                content_hash=f"hash-{key}",
                deduplication_key=f"dedup-{key}",
            )

        jobs = [
            # Multi-city FRESH internship variants
            _make_job(
                "intern_fresh_blr",
                company_id=co_id,
                title="Software Engineer Intern - Bengaluru",
                emp_type="INTERNSHIP",
                exp_level="INTERNSHIP",
                min_yoe=0.0,
                max_yoe=0.0,
                loc="Bengaluru, Karnataka, India",
                published_delta_days=1,
                first_seen_delta_hours=4,
            ),
            _make_job(
                "intern_fresh_hyd",
                company_id=co_id,
                title="Software Engineer Intern - Hyderabad",
                emp_type="INTERNSHIP",
                exp_level="INTERNSHIP",
                min_yoe=0.0,
                max_yoe=0.0,
                loc="Hyderabad, Telangana, India",
                published_delta_days=2,
                first_seen_delta_hours=4,
            ),
            # Older RECENT New Grad full-time with very high skill match (should sort AFTER FRESH!)
            _make_job(
                "newgrad_recent",
                company_id=other_co_id,
                title="Software Engineer, New Grad",
                emp_type="FULL_TIME",
                exp_level="GRADUATE",
                min_yoe=0.0,
                max_yoe=1.0,
                loc="Bengaluru, Karnataka, India",
                published_delta_days=14,
                first_seen_delta_hours=72,
                desc="C++, Java, JavaScript, TypeScript, Python, SQL, Full Stack Development, Backend Development, REST APIs, Databases, Artificial Intelligence, Machine Learning, Generative AI, LLMs, RAG, Docker.",
                role_family="AI_ML",
            ),
            # Fresher entry-level full-time (RECENT, discovered within 24h)
            _make_job(
                "fresher_recent",
                company_id=other_co_id,
                title="Backend Engineer I",
                emp_type="FULL_TIME",
                exp_level="ENTRY_LEVEL",
                min_yoe=0.0,
                max_yoe=2.0,
                loc="Pune, Maharashtra, India",
                published_delta_days=10,
                first_seen_delta_hours=6,
            ),
            # STALE early-career job (>60d)
            _make_job(
                "intern_stale",
                company_id=co_id,
                title="Data Engineering Intern",
                emp_type="INTERNSHIP",
                exp_level="INTERNSHIP",
                min_yoe=0.0,
                max_yoe=0.0,
                loc="Chennai, Tamil Nadu, India",
                published_delta_days=90,
                first_seen_delta_hours=2000,
                role_family="DATA_ENGINEERING_ANALYTICS",
            ),
            # Unknown experience job (should only show when include_unknown_exp=True)
            _make_job(
                "unknown_exp_fresh",
                company_id=co_id,
                title="Systems Developer",
                emp_type="FULL_TIME",
                exp_level="UNKNOWN",
                min_yoe=None,
                max_yoe=None,
                loc="Noida, Uttar Pradesh, India",
                published_delta_days=3,
                first_seen_delta_hours=5,
            ),
        ]
        session.add_all(jobs)
        session.flush()

        # Record a real REOPENED event inside window + a dry_run REOPENED event that must be ignored
        session.add_all(
            [
                JobLifecycleEvent(
                    job_id=job_ids["fresher_recent"],
                    previous_state="CLOSED",
                    new_state="REOPENED",
                    previous_status="CLOSED",
                    new_status="OPEN",
                    reason="Reappeared in board snapshot",
                    dry_run=False,
                    created_at=as_of - timedelta(hours=2),
                ),
                JobLifecycleEvent(
                    job_id=job_ids["intern_stale"],
                    previous_state="CLOSED",
                    new_state="REOPENED",
                    previous_status="CLOSED",
                    new_status="OPEN",
                    reason="Dry run reopened simulation",
                    dry_run=True,
                    created_at=as_of - timedelta(hours=1),
                ),
            ]
        )
        session.commit()
    return job_ids


def test_phase5_migration_idempotency_rollback_and_postgres_ddl(
    sqlite_engine, session_factory
) -> None:
    as_of = datetime.now(timezone.utc)
    job_ids = _seed_sample_jobs(session_factory, as_of=as_of)

    # Phase 5 tables created via init_database; re-applying must be idempotent
    res_again = apply_phase5_migration(sqlite_engine)
    assert res_again["created_tables"] == []
    assert set(inspect(sqlite_engine).get_table_names()) >= {
        "job_applications",
        "job_application_history",
    }

    # Check PostgreSQL DDL file and SQLAlchemy model compilation
    sql_text = (DATA_DIR / "phase5_schema.sql").read_text(encoding="utf-8").upper()
    assert "CREATE TABLE IF NOT EXISTS JOB_APPLICATIONS" in sql_text
    assert "CREATE TABLE IF NOT EXISTS JOB_APPLICATION_HISTORY" in sql_text
    for model in (JobApplication, JobApplicationHistory):
        pg_ddl = str(CreateTable(model.__table__).compile(dialect=postgresql.dialect()))
        assert "UUID" in pg_ddl
        assert "TIMESTAMP WITH TIME ZONE" in pg_ddl

    # Rollback must drop only Phase 5 tables while preserving existing jobs and companies
    rb = rollback_phase5_migration(sqlite_engine)
    assert set(rb["dropped_tables"]) == {"job_application_history", "job_applications"}
    with session_factory() as session:
        assert session.scalar(select(func.count(Job.id))) == len(job_ids)
        assert session.scalar(select(func.count(Company.company_id))) == 2

    # Re-apply cleanly restores both tables
    reapplied = apply_phase5_migration(sqlite_engine)
    assert set(reapplied["created_tables"]) == {"job_applications", "job_application_history"}


def test_application_tracking_transitions_and_no_duplicate_history(session_factory) -> None:
    as_of = datetime.now(timezone.utc)
    job_ids = _seed_sample_jobs(session_factory, as_of=as_of)
    target_id = job_ids["intern_fresh_blr"]
    svc = JobApplicationService()

    with session_factory() as session:
        # Invalid status rejected
        with pytest.raises(ValueError):
            svc.upsert_status(session, target_id, status="INVALID")

        # Initial SAVED creation sets saved_at and logs 1 history entry
        rec1 = svc.upsert_status(session, target_id, status="saved", notes="  Top pick  ")
        assert rec1.status == "SAVED"
        assert rec1.notes == "Top pick"
        assert rec1.saved_at is not None
        assert rec1.applied_at is None

        # Identical repeat upsert must NOT create duplicate history transition
        rec1_dup = svc.upsert_status(session, target_id, status="SAVED", notes="Top pick")
        assert rec1_dup.status == "SAVED"
        assert len(svc.get_history(session, target_id)) == 1

        # Transition SAVED -> APPLIED -> INTERVIEW -> OFFER preserving notes if omitted
        rec2 = svc.upsert_status(session, target_id, status="APPLIED", resume_version="v3")
        assert rec2.status == "APPLIED"
        assert rec2.notes == "Top pick"
        assert rec2.resume_version == "v3"
        assert rec2.applied_at is not None

        svc.upsert_status(session, target_id, status="INTERVIEW", notes="Round 1 scheduled")
        svc.upsert_status(session, target_id, status="OFFER")
        session.commit()

        history = svc.get_history(session, target_id)
        assert [h.new_status for h in history] == ["OFFER", "INTERVIEW", "APPLIED", "SAVED"]
        assert [h.previous_status for h in history] == ["INTERVIEW", "APPLIED", "SAVED", None]
        # Verify strictly monotonic history ordering (newest first)
        for i in range(len(history) - 1):
            assert history[i].changed_at > history[i + 1].changed_at

        summary = svc.get_pipeline_summary(session)
        assert summary.total_tracked == 1
        assert summary.counts["OFFER"] == 1


def test_personal_feed_freshness_ranking_tracks_variants_and_hiding(session_factory) -> None:
    as_of = datetime.now(timezone.utc)
    job_ids = _seed_sample_jobs(session_factory, as_of=as_of)
    profile = get_candidate_profile()
    app_svc = JobApplicationService()
    feed_svc = PersonalFeedService(app_svc)

    with session_factory() as session:
        # Default feed: FRESH before RECENT (even when RECENT has higher raw score), STALE excluded, variants collapsed
        resp = feed_svc.get_feed(session, profile=profile)
        assert resp.freshness_counts["STALE"] == 0
        assert resp.freshness_counts["FRESH"] >= 1
        assert resp.items[0].freshness_status.value == "FRESH"
        # Multi-city internship variant collapsed into 1 card with 2 cities & alternate URLs
        intern_cards = [m for m in resp.items if "Software Engineer Intern" in m.title]
        assert len(intern_cards) == 1
        assert intern_cards[0].location_variant_count == 2
        assert len(intern_cards[0].alternate_apply_urls) == 2
        assert resp.track_counts["INTERNSHIP_AND_NEW_GRAD"] == 2
        assert resp.track_counts["ENTRY_FULL_TIME"] == 1

        # Unknown-exp hidden by default, shown when include_unknown_exp=True
        titles_default = {m.title for m in resp.items}
        assert "Systems Developer" not in titles_default
        relaxed = feed_svc.get_feed(
            session, profile=profile, feed_filter=FeedFilter(include_unknown_exp=True)
        )
        assert "Systems Developer" in {m.title for m in relaxed.items}

        # Track split filter works
        intern_only = feed_svc.get_feed(
            session,
            profile=profile,
            feed_filter=FeedFilter(track=FeedTrack.INTERNSHIP_AND_NEW_GRAD),
        )
        assert all(
            m.employment_category.value in {"Internship", "New Grad Full-time"}
            for m in intern_only.items
        )

        # SAVED remains visible with badge; APPLIED hides by default unless hide_tracked=False
        rep_id = intern_cards[0].job_id
        app_svc.upsert_status(session, rep_id, status="SAVED", notes="Review tonight")
        resp_saved = feed_svc.get_feed(session, profile=profile)
        saved_card = next(m for m in resp_saved.items if m.job_id == rep_id)
        assert saved_card.application_status == "SAVED"
        assert saved_card.application_notes == "Review tonight"

        app_svc.upsert_status(session, job_ids["fresher_recent"], status="APPLIED")
        resp_hidden = feed_svc.get_feed(session, profile=profile)
        assert resp_hidden.hidden_tracked_count == 1
        assert str(job_ids["fresher_recent"]) not in {m.job_id for m in resp_hidden.items}

        resp_shown = feed_svc.get_feed(
            session, profile=profile, feed_filter=FeedFilter(hide_tracked=False)
        )
        assert str(job_ids["fresher_recent"]) in {m.job_id for m in resp_shown.items}


def test_digest_delta_detection_and_idempotency(session_factory, tmp_path: Path) -> None:
    as_of = datetime.now(timezone.utc)
    job_ids = _seed_sample_jobs(session_factory, as_of=as_of)
    profile = get_candidate_profile()
    app_svc = JobApplicationService()
    digest_svc = DigestService(app_service=app_svc)

    with session_factory() as session:
        # Run twice with identical as_of window -> identical match sets, counts, and Markdown/JSON files
        d1 = digest_svc.build_digest(session, since_hours=24, profile=profile, as_of=as_of)
        d2 = digest_svc.build_digest(session, since_hours=24, profile=profile, as_of=as_of)

        assert [m.job_id for m in d1.new_matches] == [m.job_id for m in d2.new_matches]
        assert "Data Engineering Intern" not in {m.title for m in d1.new_matches}
        assert "Software Engineer, New Grad" not in {m.title for m in d1.new_matches}
        assert "Backend Engineer I" in {m.title for m in d1.new_matches}
        # Only non-dry-run REOPENED event is surfaced
        assert d1.reopened_count == 1
        assert d1.reopened_jobs[0].job_id == str(job_ids["fresher_recent"])

        files1 = digest_svc.write_digest_files(d1, output_dir=tmp_path)
        md1 = files1[1].read_text(encoding="utf-8")
        json1 = files1[2].read_text(encoding="utf-8")

        files2 = digest_svc.write_digest_files(d2, output_dir=tmp_path)
        assert files1 == files2
        assert files2[1].read_text(encoding="utf-8") == md1
        assert files2[2].read_text(encoding="utf-8") == json1


def test_web_dashboard_api_security_and_cli_roundtrip(
    session_factory, fast_settings, tmp_path: Path
) -> None:
    as_of = datetime.now(timezone.utc)
    job_ids = _seed_sample_jobs(session_factory, as_of=as_of)
    profile = get_candidate_profile()

    # Non-loopback binding must be refused unless explicitly authorized
    with pytest.raises(ValueError):
        create_web_server(session_factory, host="0.0.0.0", port=0, profile=profile)

    server = create_web_server(session_factory, host="127.0.0.1", port=0, profile=profile)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    try:
        with httpx.Client(base_url=base_url, timeout=10.0) as client:
            r_home = client.get("/")
            assert r_home.status_code == 200
            assert "Intern Tracker" in r_home.text
            assert r_home.headers.get("x-content-type-options") == "nosniff"
            assert r_home.headers.get("x-frame-options") == "DENY"
            assert "default-src 'none'" in r_home.headers.get("content-security-policy", "")

            r_feed = client.get("/api/feed?include_unknown_exp=true")
            assert r_feed.status_code == 200
            feed_data = r_feed.json()
            assert feed_data["total_matching_items"] >= 3

            target_jid = str(job_ids["intern_fresh_blr"])
            r_det = client.get(f"/api/jobs/{target_jid}")
            assert r_det.status_code == 200
            assert r_det.json()["item"]["job_id"] == target_jid

            r_post = client.post(
                f"/api/applications/{target_jid}",
                json={"status": "APPLIED", "notes": "Submitted via API"},
            )
            assert r_post.status_code == 200
            assert r_post.json()["pipeline"]["counts"]["APPLIED"] == 1

            r_pipe = client.get("/api/pipeline")
            assert r_pipe.status_code == 200
            assert len(r_pipe.json()["items"]) == 1

            r_dig = client.get("/api/digest?since_hours=24")
            assert r_dig.status_code == 200
            assert "Intern Tracker Delta Digest" in r_dig.json()["markdown"]

            r_del = client.delete(f"/api/applications/{target_jid}")
            assert r_del.status_code == 200
            assert r_del.json()["removed"] is True
    finally:
        server.shutdown()
        server.server_close()

    # Exercise CLI subcommands against the isolated test DB
    db_url = fast_settings.database_url
    assert phase5_cli_main(["--database-url", db_url, "feed", "--limit", "5"]) == 0
    assert (
        phase5_cli_main(
            [
                "--database-url",
                db_url,
                "track",
                "--job-id",
                str(job_ids["fresher_recent"]),
                "--status",
                "SAVED",
                "--notes",
                "CLI test",
            ]
        )
        == 0
    )
    assert phase5_cli_main(["--database-url", db_url, "pipeline"]) == 0
    assert (
        phase5_cli_main(
            [
                "--database-url",
                db_url,
                "digest",
                "--since-hours",
                "24",
                "--write",
                "--output-dir",
                str(tmp_path / "cli_reports"),
            ]
        )
        == 0
    )
    assert (tmp_path / "cli_reports" / "latest_digest.md").exists()
    assert json.loads((tmp_path / "cli_reports" / "latest_digest.json").read_text(encoding="utf-8"))
