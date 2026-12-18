"""Comprehensive Phase 4.4 tests: scheduler, lifecycle, freshness, idempotency, Workday throttling, and DB safety."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from sqlalchemy import func, inspect, select, text

from intern_tracker.config import get_candidate_profile
from intern_tracker.connectors.schemas import DiscoveryStatus
from intern_tracker.config.automation import (
    AutomationConfig,
    FreshnessPolicyConfig,
    LifecyclePolicyConfig,
    ProviderScheduleConfig,
    SchedulerPolicyConfig,
    load_automation_config,
)
from intern_tracker.db import (
    Company,
    CompanyEnrichment,
    DiscoveryBatchRun,
    Job,
    JobDiscoveryRun,
    JobLifecycleEvent,
    JobStatusHistory,
    ProviderSchedulerState,
    SchedulerControlState,
    apply_phase44_migration,
    rollback_phase44_migration,
)
from intern_tracker.http import AsyncHttpClient, extract_rate_limit_host
from intern_tracker.matching import FreshnessStatus, match_job, match_jobs
from intern_tracker.services import (
    DiscoveryScheduler,
    JobDiscoveryService,
    JobLifecycleService,
    SchedulerOverlapError,
    classify_freshness_from_dates,
)
from scripts.discover_jobs import main as discover_cli_main
from scripts.match_jobs import main as match_cli_main


def _add_company(
    session_factory,
    *,
    name: str,
    provider: str,
    identifier: str | None,
    careers_url: str | None = None,
    enrichment_status: str = "VERIFIED",
) -> Company:
    cid = uuid.uuid4()
    with session_factory() as session:
        c = Company(
            company_id=cid,
            company_name=name,
            ats_provider=provider,
            ats_identifier=identifier,
            careers_url=careers_url,
            priority="P1",
            data_source="phase44_test",
        )
        enr = CompanyEnrichment(
            company_id=cid,
            enrichment_status=enrichment_status,
            discovered_careers_url=careers_url,
        )
        session.add_all([c, enr])
        session.commit()
        session.refresh(c)
        return c


def _fast_automation_config(*, allow_auto_closure: bool = False, dry_run: bool = True) -> AutomationConfig:
    zero_prov = ProviderScheduleConfig(
        enabled=True,
        interval_minutes=60,
        concurrency=2,
        host_concurrency=1,
        request_delay_seconds=0.0,
        inter_company_delay_seconds=0.0,
        max_retries=2,
        cooldown_minutes=15,
        cooldown_failure_threshold=2,
    )
    return AutomationConfig(
        scheduler=SchedulerPolicyConfig(
            default_interval_minutes=60,
            min_interval_minutes=30,
            lease_ttl_seconds=300,
            heartbeat_interval_seconds=1,
            shutdown_grace_seconds=5,
        ),
        freshness=FreshnessPolicyConfig(fresh_max_days=7, recent_max_days=30, aging_max_days=60),
        lifecycle=LifecyclePolicyConfig(
            dry_run=dry_run,
            allow_auto_closure=allow_auto_closure,
            missing_runs_before_closure=2,
            allow_empty_board_closure=False,
            snapshot_capable_providers=["Greenhouse", "Lever", "Ashby"],
        ),
        providers={
            "Greenhouse": zero_prov,
            "Lever": zero_prov,
            "Ashby": zero_prov,
            "SmartRecruiters": zero_prov,
            "Oracle": zero_prov,
            "Workday": zero_prov.model_copy(update={"concurrency": 1, "cooldown_failure_threshold": 1}),
            "Workable": zero_prov,
            "iCIMS": zero_prov.model_copy(update={"enabled": False, "skip_unsupported": True}),
        },
    )


def test_reversible_migration_preserves_jobs_and_fk_integrity(sqlite_engine, session_factory) -> None:
    c = _add_company(session_factory, name="MigCo", provider="Greenhouse", identifier="migco")
    now = datetime.now(timezone.utc)
    with session_factory() as session:
        session.add(
            Job(
                id=uuid.uuid4(),
                company_id=c.company_id,
                external_job_id="J1",
                source_provider="Greenhouse",
                connector_name="greenhouse_api",
                title="Software Engineer Intern",
                original_job_title="Software Engineer Intern",
                published_at=now - timedelta(days=10),
                first_seen_at=now - timedelta(days=5),
                last_seen_at=now - timedelta(days=1),
                status="OPEN",
                is_active=True,
                content_hash="abc",
                deduplication_key="ext:j1",
            )
        )
        session.commit()

    # Rollback and re-apply must be safe and preserve existing job row
    rb = rollback_phase44_migration(sqlite_engine)
    assert "discovery_batch_runs" in rb["dropped_tables"]
    assert "lifecycle_state" in rb["dropped_columns"]

    with sqlite_engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM jobs")).scalar() == 1
        assert conn.execute(text("PRAGMA integrity_check")).scalar() == "ok"
        assert conn.execute(text("PRAGMA foreign_key_check")).fetchall() == []

    applied = apply_phase44_migration(sqlite_engine)
    assert set(applied["added_job_columns"]) == {
        "posted_at",
        "source_updated_at",
        "last_checked_at",
        "lifecycle_state",
        "lifecycle_changed_at",
    }
    assert set(applied["created_tables"]) == {
        "discovery_batch_runs",
        "job_lifecycle_events",
        "provider_scheduler_states",
        "scheduler_control_states",
    }
    with session_factory() as session:
        job = session.scalar(select(Job))
        assert job is not None
        assert job.lifecycle_state == "OPEN"
        assert job.posted_at is not None
        assert job.last_checked_at is not None


def test_freshness_policy_configurable_without_code_edits(tmp_path: Path) -> None:
    cfg_path = tmp_path / "custom_automation.json"
    cfg_path.write_text(
        json.dumps(
            {
                "freshness": {
                    "fresh_max_days": 3,
                    "recent_max_days": 14,
                    "aging_max_days": 45,
                }
            }
        ),
        encoding="utf-8",
    )
    cfg = load_automation_config(cfg_path)
    as_of = datetime(2026, 12, 16, tzinfo=timezone.utc)

    _, f1, src1 = classify_freshness_from_dates(
        posted_at=as_of - timedelta(days=2), as_of=as_of, policy=cfg.freshness
    )
    _, f2, _ = classify_freshness_from_dates(
        posted_at=as_of - timedelta(days=10), as_of=as_of, policy=cfg.freshness
    )
    _, f3, _ = classify_freshness_from_dates(
        posted_at=as_of - timedelta(days=20), as_of=as_of, policy=cfg.freshness
    )
    _, f4, _ = classify_freshness_from_dates(
        posted_at=as_of - timedelta(days=50), as_of=as_of, policy=cfg.freshness
    )
    assert (f1, src1) == (FreshnessStatus.FRESH, "posted_at")
    assert f2 == FreshnessStatus.RECENT
    assert f3 == FreshnessStatus.AGING
    assert f4 == FreshnessStatus.STALE

    # Fallback date evidence when posted_at/published_at absent
    _, f_fallback, src_fb = classify_freshness_from_dates(
        first_seen_at=as_of - timedelta(days=5), as_of=as_of
    )
    assert (f_fallback, src_fb) == (FreshnessStatus.FRESH, "first_seen_at")


def test_freshness_filter_does_not_alter_phase43_scoring_weights() -> None:
    profile = get_candidate_profile()
    c = Company(
        company_id=uuid.uuid4(),
        company_name="ScoreCo",
        priority="P1",
        ats_provider="Greenhouse",
        ats_identifier="scoreco",
        data_source="test",
    )
    now = datetime(2026, 12, 16, tzinfo=timezone.utc)
    fresh_job = Job(
        id=uuid.uuid4(),
        company_id=c.company_id,
        external_job_id="1",
        source_provider="Greenhouse",
        connector_name="greenhouse_api",
        title="Software Engineer Intern",
        original_job_title="Software Engineer Intern",
        description_text="Python, TypeScript, REST APIs, SQL, Docker.",
        canonical_role="Software Engineer",
        role_family="SOFTWARE_ENGINEERING",
        employment_type="INTERNSHIP",
        experience_level="INTERNSHIP",
        country="India",
        location="Bengaluru, India",
        normalized_location="Bengaluru, India",
        workplace_type="ON_SITE",
        remote_eligibility="NOT_REMOTE",
        published_at=now - timedelta(days=2),
        posted_at=now - timedelta(days=2),
        status="OPEN",
        lifecycle_state="OPEN",
        is_active=True,
        content_hash="h1",
        deduplication_key="k1",
    )
    stale_open_job = Job(
        id=uuid.uuid4(),
        company_id=c.company_id,
        external_job_id="2",
        source_provider="Greenhouse",
        connector_name="greenhouse_api",
        title="Software Engineer Intern",
        original_job_title="Software Engineer Intern",
        description_text="Python, TypeScript, REST APIs, SQL, Docker.",
        canonical_role="Software Engineer",
        role_family="SOFTWARE_ENGINEERING",
        employment_type="INTERNSHIP",
        experience_level="INTERNSHIP",
        country="India",
        location="Bengaluru, India",
        normalized_location="Bengaluru, India",
        workplace_type="ON_SITE",
        remote_eligibility="NOT_REMOTE",
        published_at=now - timedelta(days=90),
        posted_at=now - timedelta(days=90),
        status="OPEN",
        lifecycle_state="STALE",
        is_active=True,
        content_hash="h2",
        deduplication_key="k2",
    )
    r_fresh = match_job(fresh_job, "ScoreCo", profile, as_of=now)
    r_stale = match_job(stale_open_job, "ScoreCo", profile, as_of=now)

    # Identical scoring weights; 90-day-old OPEN job still eligible unless filtered
    assert r_fresh.score == r_stale.score
    assert r_fresh.freshness_status == FreshnessStatus.FRESH
    assert r_stale.freshness_status == FreshnessStatus.STALE
    assert r_stale.eligible is True

    rep_filtered = match_jobs(
        [(fresh_job, "ScoreCo"), (stale_open_job, "ScoreCo")],
        profile,
        freshness_filter={FreshnessStatus.FRESH},
        as_of=now,
    )
    assert rep_filtered.eligible_count == 1
    assert rep_filtered.matches[0].job_id == str(fresh_job.id)


@pytest.mark.anyio
async def test_idempotent_repeated_discovery_preserves_descriptions_and_posted_at(
    session_factory, fast_settings
) -> None:
    _add_company(session_factory, name="RepeatCo", provider="Greenhouse", identifier="repeatco")
    call_count = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            return httpx.Response(
                200,
                json={
                    "jobs": [
                        {
                            "id": 101,
                            "title": "Backend Engineer Intern",
                            "location": {"name": "Bengaluru, India"},
                            "absolute_url": "https://boards.greenhouse.io/repeatco/jobs/101",
                            "content": "<p>Build Python FastAPI microservices.</p>",
                            "first_published": "2026-12-01T10:00:00Z",
                            "updated_at": "2026-12-05T12:00:00Z",
                        }
                    ],
                    "meta": {"total": 1},
                },
            )
        # Second run has empty content (incomplete payload) -> must NOT overwrite description!
        return httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": 101,
                        "title": "Backend Engineer Intern",
                        "location": {"name": "Bengaluru, India"},
                        "absolute_url": "https://boards.greenhouse.io/repeatco/jobs/101",
                        "content": "",
                        "first_published": "2026-12-01T10:00:00Z",
                        "updated_at": "2026-12-06T12:00:00Z",
                    }
                ],
                "meta": {"total": 1},
            },
        )

    svc = JobDiscoveryService(
        session_factory,
        settings=fast_settings,
        transport=httpx.MockTransport(handler),
        automation_config=_fast_automation_config(),
    )
    r1 = await svc.discover_batch(providers=["Greenhouse"], dry_run=False, persist=True)
    assert r1.total_new == 1
    assert r1.total_duplicates == 0

    with session_factory() as session:
        job_before = session.scalar(select(Job))
        assert job_before is not None
        first_seen_before = job_before.first_seen_at
        posted_before = job_before.posted_at
        desc_before = job_before.description_text
        assert "FastAPI" in (desc_before or "")

    r2 = await svc.discover_batch(providers=["Greenhouse"], dry_run=False, persist=True)
    assert r2.total_new == 0
    assert r2.total_updated == 0
    assert r2.total_duplicates == 1

    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(Job)) == 1
        job_after = session.scalar(select(Job))
        assert job_after is not None
        assert job_after.first_seen_at == first_seen_before
        assert job_after.posted_at == posted_before
        assert job_after.description_text == desc_before
        assert job_after.last_seen_at >= first_seen_before
        assert job_after.last_checked_at >= first_seen_before


@pytest.mark.anyio
async def test_lifecycle_transitions_closure_safeguards_and_reopen(
    session_factory, fast_settings
) -> None:
    _add_company(session_factory, name="LifeCo", provider="Greenhouse", identifier="lifeco")
    mode = "two_jobs"

    def handler(_request: httpx.Request) -> httpx.Response:
        if mode == "two_jobs":
            jobs = [
                {
                    "id": 1,
                    "title": "SWE Intern",
                    "location": {"name": "India"},
                    "absolute_url": "https://boards.greenhouse.io/lifeco/jobs/1",
                    "content": "<p>Python</p>",
                    "updated_at": "2026-12-10T00:00:00Z",
                },
                {
                    "id": 2,
                    "title": "ML Intern",
                    "location": {"name": "India"},
                    "absolute_url": "https://boards.greenhouse.io/lifeco/jobs/2",
                    "content": "<p>PyTorch</p>",
                    "updated_at": "2026-12-10T00:00:00Z",
                },
            ]
            return httpx.Response(200, json={"jobs": jobs, "meta": {"total": 2}})
        if mode == "one_job":
            return httpx.Response(
                200,
                json={
                    "jobs": [
                        {
                            "id": 1,
                            "title": "SWE Intern",
                            "location": {"name": "India"},
                            "absolute_url": "https://boards.greenhouse.io/lifeco/jobs/1",
                            "content": "<p>Python</p>",
                            "updated_at": "2026-12-10T00:00:00Z",
                        }
                    ],
                    "meta": {"total": 1},
                },
            )
        if mode == "blocked":
            return httpx.Response(403, text="cf-turnstile verify you are human")
        if mode == "failed":
            return httpx.Response(500, text="server error")
        return httpx.Response(200, json={"jobs": [], "meta": {"total": 0}})

    cfg_close = _fast_automation_config(allow_auto_closure=True, dry_run=False)
    scheduler = DiscoveryScheduler(
        session_factory,
        settings=fast_settings,
        automation_config=cfg_close,
        transport=httpx.MockTransport(handler),
    )

    # Initial discovery: 2 jobs OPEN
    await scheduler.run_once(providers=["Greenhouse"], force=True, lifecycle_dry_run=False)

    # Blocked or failed run must NEVER increment missing count or close jobs
    mode = "blocked"
    await scheduler.run_once(providers=["Greenhouse"], force=True, lifecycle_dry_run=False)
    mode = "failed"
    await scheduler.run_once(providers=["Greenhouse"], force=True, lifecycle_dry_run=False)
    with session_factory() as session:
        ml_job = session.scalar(select(Job).where(Job.external_job_id == "2"))
        assert ml_job is not None
        assert ml_job.status == "OPEN"
        assert ml_job.consecutive_missing_count == 0

    # 1st complete snapshot missing job #2: missing_count=1, still OPEN (threshold=2)
    mode = "one_job"
    await scheduler.run_once(providers=["Greenhouse"], force=True, lifecycle_dry_run=False)
    with session_factory() as session:
        ml_job = session.scalar(select(Job).where(Job.external_job_id == "2"))
        assert ml_job is not None
        assert ml_job.status == "OPEN"
        assert ml_job.consecutive_missing_count == 1

    # 2nd consecutive complete snapshot missing job #2 -> CLOSED
    rep_close = await scheduler.run_once(providers=["Greenhouse"], force=True, lifecycle_dry_run=False)
    with session_factory() as session:
        ml_job = session.scalar(select(Job).where(Job.external_job_id == "2"))
        assert ml_job is not None
        assert ml_job.status == "CLOSED"
        assert ml_job.is_active is False
        assert ml_job.lifecycle_state == "CLOSED"
        batch = session.get(DiscoveryBatchRun, rep_close.batch_run_id)
        assert batch is not None
        assert batch.jobs_marked_closed == 1

    # Job #2 reappears -> REOPENED / OPEN
    mode = "two_jobs"
    rep_reopen = await scheduler.run_once(providers=["Greenhouse"], force=True, lifecycle_dry_run=False)
    with session_factory() as session:
        ml_job = session.scalar(select(Job).where(Job.external_job_id == "2"))
        assert ml_job is not None
        assert ml_job.status == "OPEN"
        assert ml_job.is_active is True
        assert ml_job.lifecycle_state == "REOPENED"
        events = session.scalars(
            select(JobLifecycleEvent).where(JobLifecycleEvent.job_id == ml_job.id)
        ).all()
        assert [e.new_state for e in events] == ["OPEN", "CLOSED", "REOPENED"]
        batch_ro = session.get(DiscoveryBatchRun, rep_reopen.batch_run_id)
        assert batch_ro is not None
        assert batch_ro.jobs_reopened == 1


@pytest.mark.anyio
async def test_partial_and_non_snapshot_runs_never_close_jobs(session_factory, fast_settings) -> None:
    _add_company(
        session_factory,
        name="SRCo",
        provider="SmartRecruiters",
        identifier="srco",
    )
    # Pre-seed a missing SmartRecruiters job + test capped PARTIAL run
    with session_factory() as session:
        comp = session.scalar(select(Company).where(Company.company_name == "SRCo"))
        assert comp is not None
        session.add(
            Job(
                id=uuid.uuid4(),
                company_id=comp.company_id,
                external_job_id="OLD-SR",
                source_provider="SmartRecruiters",
                connector_name="smartrecruiters_api",
                source_scope="smartrecruiters:srco",
                title="Old Intern",
                original_job_title="Old Intern",
                status="OPEN",
                lifecycle_state="OPEN",
                is_active=True,
                content_hash="old",
                deduplication_key="ext:old",
            )
        )
        session.commit()

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"totalFound": 0, "content": []})

    cfg = _fast_automation_config(allow_auto_closure=True, dry_run=False)
    scheduler = DiscoveryScheduler(
        session_factory,
        settings=fast_settings,
        automation_config=cfg,
        transport=httpx.MockTransport(handler),
    )
    await scheduler.run_once(providers=["SmartRecruiters"], force=True, lifecycle_dry_run=False)
    await scheduler.run_once(providers=["SmartRecruiters"], force=True, lifecycle_dry_run=False)

    with session_factory() as session:
        old_job = session.scalar(select(Job).where(Job.external_job_id == "OLD-SR"))
        assert old_job is not None
        assert old_job.status == "OPEN"
        assert old_job.is_active is True
        assert old_job.consecutive_missing_count == 0


@pytest.mark.anyio
async def test_workday_host_aware_clustering_and_429_isolation(session_factory, fast_settings) -> None:
    assert extract_rate_limit_host("https://fractal.wd1.myworkdayjobs.com/Careers") == "wd1.myworkdayjobs.com"
    assert extract_rate_limit_host("https://hp.wd5.myworkdayjobs.com/ExternalCareerSite") == "wd5.myworkdayjobs.com"

    _add_company(
        session_factory,
        name="WD1_First",
        provider="Workday",
        identifier="wd1a",
        careers_url="https://wd1a.wd1.myworkdayjobs.com/SiteA",
    )
    _add_company(
        session_factory,
        name="WD1_Second",
        provider="Workday",
        identifier="wd1b",
        careers_url="https://wd1b.wd1.myworkdayjobs.com/SiteB",
    )

    wd1b_called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal wd1b_called
        if "wd1b.wd1.myworkdayjobs.com" in str(request.url):
            wd1b_called = True
        return httpx.Response(429, headers={"Retry-After": "0"}, text="rate limited")

    scheduler = DiscoveryScheduler(
        session_factory,
        settings=fast_settings,
        automation_config=_fast_automation_config(),
        transport=httpx.MockTransport(handler),
    )
    rep = await scheduler.run_once(providers=["Workday"], force=True)
    assert rep.companies_targeted == 2
    assert rep.companies_blocked == 2
    # Second company on the same wd1 cluster was deferred via cluster cooldown without sending HTTP requests!
    assert wd1b_called is False

    with session_factory() as session:
        pstate = session.get(ProviderSchedulerState, "Workday")
        assert pstate is not None
        assert pstate.total_429 >= 1
        assert pstate.cooldown_until is not None


@pytest.mark.anyio
async def test_scheduler_start_pause_resume_stop_overlap_and_restart_recovery(
    session_factory, fast_settings
) -> None:
    _add_company(session_factory, name="SchedCo", provider="Greenhouse", identifier="schedco")
    _add_company(session_factory, name="BrokenCo", provider="Lever", identifier="brokenco")

    def handler(request: httpx.Request) -> httpx.Response:
        if "lever.co" in str(request.url):
            raise httpx.ConnectError("Simulated DNS outage")
        return httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": 77,
                        "title": "Software Engineer Intern",
                        "location": {"name": "Bengaluru, India"},
                        "absolute_url": "https://boards.greenhouse.io/schedco/jobs/77",
                        "content": "<p>Python</p>",
                        "updated_at": "2026-12-15T00:00:00Z",
                    }
                ],
                "meta": {"total": 1},
            },
        )

    cfg = _fast_automation_config()
    scheduler = DiscoveryScheduler(
        session_factory,
        settings=fast_settings,
        automation_config=cfg,
        transport=httpx.MockTransport(handler),
    )

    # Simulate orphaned RUNNING batch & expired stale lease from a crashed process
    stale_id = uuid.uuid4()
    with session_factory() as session:
        session.add(
            DiscoveryBatchRun(
                batch_run_id=stale_id,
                trigger_type="scheduled",
                overall_status="RUNNING",
                started_at=datetime.now(timezone.utc) - timedelta(hours=2),
            )
        )
        session.add(
            SchedulerControlState(
                scheduler_name="default",
                status="RUNNING",
                active_batch_run_id=stale_id,
                active_owner_id="dead-worker",
                heartbeat_at=datetime.now(timezone.utc) - timedelta(hours=2),
            )
        )
        session.commit()

    # Running scheduler.start(max_cycles=1) recovers stale lease and isolates Lever failure
    reports = await scheduler.start(interval_minutes=60, max_cycles=1, sleep_chunk_seconds=0.05)
    assert len(reports) == 1
    assert reports[0].companies_succeeded == 1
    assert reports[0].companies_failed == 1
    assert reports[0].total_new == 1

    with session_factory() as session:
        stale_row = session.get(DiscoveryBatchRun, stale_id)
        assert stale_row is not None
        assert stale_row.overall_status == "FAILED"
        ctrl = session.get(SchedulerControlState, "default")
        assert ctrl is not None
        assert ctrl.status == "STOPPED"

        # Verify provider intervals skip immediate second scheduled cycle
        due = scheduler._select_due_providers(
            session, requested_providers=None, force=False, now=datetime.now(timezone.utc)
        )
        assert "Greenhouse" not in due
        assert "iCIMS" not in due

    # Pause & Resume controls
    assert scheduler.pause()["is_paused"] is True
    assert scheduler.resume()["is_paused"] is False

    # Active fresh lease prevents overlapping run
    active_id = uuid.uuid4()
    with session_factory() as session:
        ctrl = session.get(SchedulerControlState, "default")
        assert ctrl is not None
        ctrl.active_batch_run_id = active_id
        ctrl.active_owner_id = "other-worker"
        ctrl.heartbeat_at = datetime.now(timezone.utc)
        session.commit()

    with pytest.raises(SchedulerOverlapError):
        await scheduler.run_once(force=True)


def test_http_client_telemetry_counts_429_and_403(fast_settings) -> None:
    import asyncio

    async def _run() -> None:
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            if "retry" in str(request.url) and calls == 1:
                return httpx.Response(429, headers={"Retry-After": "0"})
            if "blocked" in str(request.url):
                return httpx.Response(403, text="Access denied")
            return httpx.Response(200, json={"ok": True})

        async with AsyncHttpClient(
            settings=fast_settings, transport=httpx.MockTransport(handler)
        ) as client:
            r1 = await client.get("https://api.example.com/retry")
            r2 = await client.get("https://api.example.com/blocked")
            metrics = client.get_metrics()

        assert r1.ok is True
        assert r1.retry_count == 1
        assert r1.rate_limited_count == 1
        assert r2.ok is False
        assert r2.blocked_reason is not None
        assert metrics["http_429"] == 1
        assert metrics["http_403_captcha"] == 1
        assert metrics["retries"] == 1

    asyncio.run(_run())


def test_cli_scheduler_status_lifecycle_and_match_freshness_filters(
    tmp_path: Path, capsys
) -> None:
    db_url = f"sqlite:///{(tmp_path / 'cli_p44.db').as_posix()}"
    assert discover_cli_main(["--database-url", db_url, "--scheduler-status"]) == 0
    status_out = json.loads(capsys.readouterr().out)
    assert "scheduler" in status_out
    assert "providers" in status_out
    assert status_out["lifecycle_policy"]["dry_run"] is True

    assert discover_cli_main(["provider-health", "--database-url", db_url]) == 0
    prov_out = json.loads(capsys.readouterr().out)
    assert "Workday" in prov_out["providers"]

    assert discover_cli_main(["lifecycle-dry-run", "--database-url", db_url]) == 0
    lc_out = json.loads(capsys.readouterr().out)
    assert lc_out["dry_run"] is True

    assert discover_cli_main(["scheduler-pause", "--database-url", db_url]) == 0
    assert json.loads(capsys.readouterr().out)["is_paused"] is True

    assert discover_cli_main(["scheduler-resume", "--database-url", db_url]) == 0
    assert json.loads(capsys.readouterr().out)["is_paused"] is False

    assert discover_cli_main(["scheduler-stop", "--database-url", db_url]) == 0
    assert json.loads(capsys.readouterr().out)["stop_requested"] is True

    assert match_cli_main(["--database-url", db_url, "--freshness", "FRESH,RECENT", "--exclude-stale", "--json"]) == 0
    match_out = json.loads(capsys.readouterr().out)
    assert match_out["total_jobs_evaluated"] == 0


@pytest.mark.anyio
async def test_lifecycle_dry_run_never_persists_lifecycle_mutations(
    session_factory, fast_settings
) -> None:
    comp = _add_company(
        session_factory,
        name="DryLifecycleCo",
        provider="Greenhouse",
        identifier="drylifecycleco",
    )
    now = datetime.now(timezone.utc)
    old_45_dt = (now - timedelta(days=45)).isoformat()
    old_90_dt = (now - timedelta(days=90)).isoformat()

    with session_factory() as session:
        session.add_all(
            [
                Job(
                    id=uuid.uuid4(),
                    company_id=comp.company_id,
                    external_job_id="EXIST-AGING",
                    source_provider="Greenhouse",
                    connector_name="greenhouse_api",
                    source_scope="greenhouse:drylifecycleco",
                    title="Existing Aging Intern",
                    original_job_title="Existing Aging Intern",
                    description_text="Python backend intern",
                    published_at=now - timedelta(days=45),
                    posted_at=now - timedelta(days=45),
                    status="OPEN",
                    lifecycle_state="OPEN",
                    is_active=True,
                    content_hash="h-exist-aging",
                    deduplication_key="ext:exist-aging",
                ),
                Job(
                    id=uuid.uuid4(),
                    company_id=comp.company_id,
                    external_job_id="EXIST-CLOSED",
                    source_provider="Greenhouse",
                    connector_name="greenhouse_api",
                    source_scope="greenhouse:drylifecycleco",
                    title="Existing Closed Intern",
                    original_job_title="Existing Closed Intern",
                    description_text="Python backend intern",
                    published_at=now - timedelta(days=10),
                    posted_at=now - timedelta(days=10),
                    status="CLOSED",
                    lifecycle_state="CLOSED",
                    is_active=False,
                    closure_reason="Previously closed",
                    content_hash="h-exist-closed",
                    deduplication_key="ext:exist-closed",
                ),
                Job(
                    id=uuid.uuid4(),
                    company_id=comp.company_id,
                    external_job_id="EXIST-MISSING",
                    source_provider="Greenhouse",
                    connector_name="greenhouse_api",
                    source_scope="greenhouse:drylifecycleco",
                    title="Missing Snapshot Intern",
                    original_job_title="Missing Snapshot Intern",
                    description_text="Python backend intern",
                    published_at=now - timedelta(days=5),
                    posted_at=now - timedelta(days=5),
                    status="OPEN",
                    lifecycle_state="OPEN",
                    is_active=True,
                    consecutive_missing_count=0,
                    content_hash="h-exist-missing",
                    deduplication_key="ext:exist-missing",
                ),
            ]
        )
        session.commit()

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": "EXIST-AGING",
                        "title": "Existing Aging Intern",
                        "location": {"name": "Bengaluru, India"},
                        "absolute_url": "https://boards.greenhouse.io/drylifecycleco/jobs/EXIST-AGING",
                        "content": "<p>Python backend intern</p>",
                        "first_published": old_45_dt,
                        "updated_at": old_45_dt,
                    },
                    {
                        "id": "EXIST-CLOSED",
                        "title": "Existing Closed Intern",
                        "location": {"name": "Bengaluru, India"},
                        "absolute_url": "https://boards.greenhouse.io/drylifecycleco/jobs/EXIST-CLOSED",
                        "content": "<p>Python backend intern</p>",
                        "updated_at": now.isoformat(),
                    },
                    {
                        "id": "NEW-STALE",
                        "title": "New Stale Intern",
                        "location": {"name": "Bengaluru, India"},
                        "absolute_url": "https://boards.greenhouse.io/drylifecycleco/jobs/NEW-STALE",
                        "content": "<p>Python backend intern</p>",
                        "first_published": old_90_dt,
                        "updated_at": old_90_dt,
                    },
                ],
                "meta": {"total": 3},
            },
        )

    cfg_dry = _fast_automation_config(allow_auto_closure=True, dry_run=True)
    scheduler = DiscoveryScheduler(
        session_factory,
        settings=fast_settings,
        automation_config=cfg_dry,
        transport=httpx.MockTransport(handler),
    )
    rep = await scheduler.run_once(providers=["Greenhouse"], force=True)

    with session_factory() as session:
        batch = session.get(DiscoveryBatchRun, rep.batch_run_id)
        assert batch is not None
        assert batch.lifecycle_dry_run is True

        exist_aging = session.scalar(select(Job).where(Job.external_job_id == "EXIST-AGING"))
        exist_closed = session.scalar(select(Job).where(Job.external_job_id == "EXIST-CLOSED"))
        exist_missing = session.scalar(select(Job).where(Job.external_job_id == "EXIST-MISSING"))
        new_stale = session.scalar(select(Job).where(Job.external_job_id == "NEW-STALE"))

        assert exist_aging is not None
        assert exist_aging.lifecycle_state == "OPEN"
        assert exist_aging.lifecycle_changed_at is None

        assert exist_closed is not None
        assert exist_closed.status == "CLOSED"
        assert exist_closed.is_active is False
        assert exist_closed.lifecycle_state == "CLOSED"

        assert exist_missing is not None
        assert exist_missing.status == "OPEN"
        assert exist_missing.consecutive_missing_count == 0

        assert new_stale is not None
        assert new_stale.lifecycle_state == "OPEN"
        assert new_stale.lifecycle_changed_at is None

        # Zero lifecycle event mutations persisted during lifecycle dry-run
        assert session.scalar(select(func.count()).select_from(JobLifecycleEvent)) == 0


@pytest.mark.anyio
async def test_workday_unsupported_target_not_mislabeled_blocked_during_cooldown(
    session_factory, fast_settings
) -> None:
    _add_company(
        session_factory,
        name="A_RateLimited",
        provider="Workday",
        identifier="ratelimited",
        careers_url="https://ratelimited.wd1.myworkdayjobs.com/SiteA",
    )
    _add_company(
        session_factory,
        name="B_MissingSite",
        provider="Workday",
        identifier="cadence",
        careers_url="https://cadence.wd1.myworkdayjobs.com/",
    )

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, text="rate limited")

    cfg = _fast_automation_config(allow_auto_closure=False, dry_run=True)
    scheduler = DiscoveryScheduler(
        session_factory,
        settings=fast_settings,
        automation_config=cfg,
        transport=httpx.MockTransport(handler),
    )
    rep = await scheduler.run_once(providers=["Workday"], force=True)
    by_name = {r.company_name: r for r in rep.results}
    assert by_name["A_RateLimited"].discovery_status == DiscoveryStatus.BLOCKED
    assert by_name["B_MissingSite"].discovery_status == DiscoveryStatus.UNSUPPORTED


@pytest.mark.anyio
async def test_workday_per_shard_concurrency_isolates_wd1_cooldown_from_wd503(
    session_factory, fast_settings
) -> None:
    _add_company(
        session_factory,
        name="Shard1_Co",
        provider="Workday",
        identifier="shardone",
        careers_url="https://shardone.wd1.myworkdayjobs.com/External",
    )
    _add_company(
        session_factory,
        name="Shard503_Co",
        provider="Workday",
        identifier="uniphore",
        careers_url="https://uniphore.wd503.myworkdayjobs.com/Uniphore",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if ".wd1." in str(request.url):
            return httpx.Response(429, text="wd1 throttled")
        return httpx.Response(
            200,
            json={
                "total": 1,
                "jobPostings": [
                    {
                        "title": "Software Engineer Intern",
                        "externalPath": "/job/Bengaluru/SWE-Intern_JR9",
                        "locationsText": "India - Bengaluru",
                        "postedOn": "Posted Today",
                        "bulletFields": ["JR9"],
                    }
                ],
            },
        )

    cfg = _fast_automation_config(allow_auto_closure=False, dry_run=True)
    cfg.providers["Workday"].concurrency = 2
    cfg.providers["Workday"].host_concurrency = 1
    scheduler = DiscoveryScheduler(
        session_factory,
        settings=fast_settings,
        automation_config=cfg,
        transport=httpx.MockTransport(handler),
    )
    rep = await scheduler.run_once(providers=["Workday"], force=True)
    by_name = {r.company_name: r for r in rep.results}
    assert by_name["Shard1_Co"].discovery_status == DiscoveryStatus.BLOCKED
    assert by_name["Shard503_Co"].discovery_status == DiscoveryStatus.SUCCESS
    assert by_name["Shard503_Co"].new_count == 1

