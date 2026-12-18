"""Lightweight, restart-safe, provider-aware and host-aware discovery scheduler."""

from __future__ import annotations

import asyncio
import os
import signal
import uuid
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session, sessionmaker

from intern_tracker.config import DATA_DIR, Settings, get_settings
from intern_tracker.config.automation import (
    AutomationConfig,
    ProviderScheduleConfig,
    get_automation_config,
)
from intern_tracker.connectors.base import build_non_fetch_result
from intern_tracker.connectors.registry import ConnectorRegistry
from intern_tracker.connectors.schemas import (
    CompanyDiscoverySummary,
    DiscoveryBatchReport,
    DiscoveryStatus,
    SourceCoverage,
)
from intern_tracker.db.models import (
    Company,
    CompanyEnrichment,
    DiscoveryBatchRun,
    Job,
    JobDiscoveryRun,
    ProviderSchedulerState,
    SchedulerControlState,
)
from intern_tracker.http import AsyncHttpClient, HostCircuitStore, extract_rate_limit_host
from intern_tracker.logging_config import get_logger
from intern_tracker.services.job_discovery_service import JobDiscoveryService
from intern_tracker.services.job_repository import JobDiscoveryRepository
from intern_tracker.services.lifecycle_service import classify_job_freshness

logger = get_logger("scheduler_service")

ALL_TRACKED_PROVIDERS: tuple[str, ...] = (
    "Greenhouse",
    "Lever",
    "Ashby",
    "SmartRecruiters",
    "Oracle",
    "Workday",
    "Workable",
    "Eightfold",
    "Keka",
    "Kula",
    "Zoho Recruit",
    "PyjamaHR",
    "Amazon",
    "Google",
    "D. E. Shaw",
    "Apple",
    "Freshteam",
    "Phenom",
    "SAP SuccessFactors",
    "MyNextHire",
    "Radancy",
    "Avature",
    "UKG Pro",
    "Reczee",
    "Trakstar Hire",
    "JazzHR",
    "Kenexa BrassRing",
    "Upstox",
    "Goldman Sachs",
    "Atlassian",
    "JSON-LD",
    "iCIMS",
)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


class SchedulerOverlapError(RuntimeError):
    """Raised when a discovery run is attempted while another active run holds a fresh lease."""


def get_scheduler_health_report(
    session: Session,
    *,
    automation_config: AutomationConfig | None = None,
) -> dict[str, Any]:
    """Build a read-only operational health and observability report for CLI/monitoring."""
    cfg = automation_config or get_automation_config()
    now = utcnow()
    repo = JobDiscoveryRepository()
    ctrl = repo.get_or_create_scheduler_control(
        session, default_interval_minutes=cfg.scheduler.default_interval_minutes
    )

    provider_rows = {
        row.provider_name: row
        for row in session.scalars(select(ProviderSchedulerState)).all()
    }
    providers_report: dict[str, Any] = {}
    degraded_providers = 0
    for pname in ALL_TRACKED_PROVIDERS:
        policy = cfg.get_provider_policy(pname)
        prow = provider_rows.get(pname)
        total_runs = prow.total_runs if prow else 0
        total_failures = prow.total_failures if prow else 0
        failure_rate = round(total_failures / total_runs, 4) if total_runs > 0 else 0.0
        cooldown_until = _ensure_utc(prow.cooldown_until) if prow else None
        in_cooldown = bool(cooldown_until is not None and cooldown_until > now)
        if in_cooldown or (prow and prow.consecutive_failures >= policy.cooldown_failure_threshold):
            degraded_providers += 1
        providers_report[pname] = {
            "enabled": policy.enabled if prow is None else prow.enabled,
            "interval_minutes": policy.interval_minutes if prow is None else prow.interval_minutes,
            "concurrency": policy.concurrency,
            "request_delay_seconds": policy.request_delay_seconds,
            "skip_unsupported": policy.skip_unsupported,
            "last_attempted_at": prow.last_attempted_at.isoformat() if prow and prow.last_attempted_at else None,
            "last_succeeded_at": prow.last_succeeded_at.isoformat() if prow and prow.last_succeeded_at else None,
            "consecutive_failures": prow.consecutive_failures if prow else 0,
            "cooldown_until": cooldown_until.isoformat() if cooldown_until else None,
            "in_cooldown": in_cooldown,
            "total_runs": total_runs,
            "total_failures": total_failures,
            "failure_rate": failure_rate,
            "total_429": prow.total_429 if prow else 0,
            "total_403_captcha": prow.total_403_captcha if prow else 0,
            "total_retries": prow.total_retries if prow else 0,
            "last_error": prow.last_error if prow else None,
        }

    recent_batches = session.scalars(
        select(DiscoveryBatchRun)
        .order_by(desc(DiscoveryBatchRun.started_at))
        .limit(5)
    ).all()
    batch_list = [
        {
            "batch_run_id": str(b.batch_run_id),
            "trigger_type": b.trigger_type,
            "overall_status": b.overall_status,
            "started_at": b.started_at.isoformat() if b.started_at else None,
            "completed_at": b.completed_at.isoformat() if b.completed_at else None,
            "duration_ms": b.duration_ms,
            "companies_targeted": b.companies_targeted,
            "companies_succeeded": b.companies_succeeded,
            "companies_empty": b.companies_empty,
            "companies_partial": b.companies_partial,
            "companies_failed": b.companies_failed,
            "companies_blocked": b.companies_blocked,
            "companies_unsupported": b.companies_unsupported,
            "raw_jobs_fetched": b.raw_jobs_fetched,
            "new_jobs_inserted": b.new_jobs_inserted,
            "existing_jobs_updated": b.existing_jobs_updated,
            "duplicate_jobs_detected": b.duplicate_jobs_detected,
            "jobs_marked_aging": b.jobs_marked_aging,
            "jobs_marked_stale": b.jobs_marked_stale,
            "jobs_marked_closed": b.jobs_marked_closed,
            "jobs_reopened": b.jobs_reopened,
            "http_429_count": b.http_429_count,
            "http_403_captcha_count": b.http_403_captcha_count,
            "retry_count": b.retry_count,
            "lifecycle_dry_run": b.lifecycle_dry_run,
        }
        for b in recent_batches
    ]

    # Latest per-company discovery status
    subq = (
        select(
            JobDiscoveryRun.company_id,
            func.max(JobDiscoveryRun.sync_started_at).label("max_started"),
        )
        .group_by(JobDiscoveryRun.company_id)
        .subquery()
    )
    latest_company_runs = session.execute(
        select(JobDiscoveryRun.discovery_status, func.count())
        .join(
            subq,
            (JobDiscoveryRun.company_id == subq.c.company_id)
            & (JobDiscoveryRun.sync_started_at == subq.c.max_started),
        )
        .group_by(JobDiscoveryRun.discovery_status)
    ).all()
    company_status_summary = {status: count for status, count in latest_company_runs}

    # Job inventory + freshness distribution
    total_jobs = session.scalar(select(func.count()).select_from(Job)) or 0
    jobs_by_status = dict(
        session.execute(select(Job.status, func.count()).group_by(Job.status)).all()
    )
    jobs_by_lifecycle = dict(
        session.execute(
            select(Job.lifecycle_state, func.count()).group_by(Job.lifecycle_state)
        ).all()
    )
    active_jobs = session.scalars(select(Job).where(Job.is_active.is_(True))).all()
    freshness_dist: dict[str, int] = {}
    for job in active_jobs:
        _, f_status, _ = classify_job_freshness(job, as_of=now, policy=cfg.freshness)
        freshness_dist[f_status] = freshness_dist.get(f_status, 0) + 1

    health_status = "HEALTHY"
    if ctrl.is_paused:
        health_status = "PAUSED"
    elif ctrl.status == "STOPPED":
        health_status = "IDLE" if recent_batches else "STOPPED"
    if degraded_providers > 0:
        health_status = "DEGRADED"

    return {
        "generated_at": now.isoformat(),
        "scheduler": {
            "status": ctrl.status,
            "health": health_status,
            "is_paused": ctrl.is_paused,
            "stop_requested": ctrl.stop_requested,
            "interval_minutes": ctrl.interval_minutes,
            "active_batch_run_id": str(ctrl.active_batch_run_id) if ctrl.active_batch_run_id else None,
            "active_owner_id": ctrl.active_owner_id,
            "heartbeat_at": ctrl.heartbeat_at.isoformat() if ctrl.heartbeat_at else None,
            "last_run_started_at": ctrl.last_run_started_at.isoformat() if ctrl.last_run_started_at else None,
            "last_run_completed_at": ctrl.last_run_completed_at.isoformat() if ctrl.last_run_completed_at else None,
            "next_run_at": ctrl.next_run_at.isoformat() if ctrl.next_run_at else None,
        },
        "lifecycle_policy": {
            "dry_run": cfg.lifecycle.dry_run,
            "allow_auto_closure": cfg.lifecycle.allow_auto_closure,
            "missing_runs_before_closure": cfg.lifecycle.missing_runs_before_closure,
            "snapshot_capable_providers": cfg.lifecycle.snapshot_capable_providers,
        },
        "freshness_policy": cfg.freshness.model_dump(),
        "latest_batch_run": batch_list[0] if batch_list else None,
        "recent_batch_runs": batch_list,
        "providers": providers_report,
        "company_latest_run_statuses": company_status_summary,
        "job_inventory": {
            "total_jobs": total_jobs,
            "active_jobs": len(active_jobs),
            "by_status": jobs_by_status,
            "by_lifecycle_state": jobs_by_lifecycle,
            "active_freshness_distribution": freshness_dist,
        },
    }


def set_scheduler_pause(
    session: Session,
    paused: bool,
    *,
    default_interval_minutes: int = 60,
) -> dict[str, Any]:
    """Persist pause/resume control flag in scheduler_control_states."""
    repo = JobDiscoveryRepository()
    ctrl = repo.get_or_create_scheduler_control(
        session, default_interval_minutes=default_interval_minutes
    )
    ctrl.is_paused = paused
    if paused and ctrl.status == "RUNNING":
        ctrl.status = "PAUSED"
    elif not paused and ctrl.status == "PAUSED":
        ctrl.status = "RUNNING"
    ctrl.updated_at = utcnow()
    session.flush()
    return {
        "status": ctrl.status,
        "is_paused": ctrl.is_paused,
        "stop_requested": ctrl.stop_requested,
    }


def request_scheduler_stop(
    session: Session,
    *,
    default_interval_minutes: int = 60,
) -> dict[str, Any]:
    """Persist graceful stop request in scheduler_control_states."""
    repo = JobDiscoveryRepository()
    ctrl = repo.get_or_create_scheduler_control(
        session, default_interval_minutes=default_interval_minutes
    )
    ctrl.stop_requested = True
    if ctrl.status in {"RUNNING", "PAUSED"}:
        ctrl.status = "STOPPING"
    ctrl.updated_at = utcnow()
    session.flush()
    return {
        "status": ctrl.status,
        "is_paused": ctrl.is_paused,
        "stop_requested": ctrl.stop_requested,
    }


class DiscoveryScheduler:
    """Restart-safe, provider-aware, host-aware job discovery scheduler."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        settings: Settings | None = None,
        automation_config: AutomationConfig | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        registry: ConnectorRegistry | None = None,
        owner_id: str | None = None,
        host_state_path: Path | str | None = None,
    ) -> None:
        self.session_factory = session_factory
        self.settings = settings or get_settings()
        self.automation_config = automation_config or get_automation_config()
        self.transport = transport
        self.registry = registry or ConnectorRegistry(settings=self.settings)
        self.repo = JobDiscoveryRepository()
        self.discovery_service = JobDiscoveryService(
            session_factory,
            settings=self.settings,
            transport=self.transport,
            registry=self.registry,
            automation_config=self.automation_config,
        )
        self.owner_id = owner_id or f"pid-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        self.host_state_path: Path | str | None = (
            host_state_path
            if host_state_path is not None
            else (DATA_DIR / "host_state.json" if transport is None else None)
        )
        self._stop_event = asyncio.Event()
        self._active_task: asyncio.Task[Any] | None = None

    def sync_provider_states(self, session: Session) -> None:
        """Ensure ProviderSchedulerState rows match configured providers."""
        now = utcnow()
        for pname in ALL_TRACKED_PROVIDERS:
            policy = self.automation_config.get_provider_policy(pname)
            prow = self.repo.get_or_create_provider_state(
                session,
                pname,
                enabled=policy.enabled,
                interval_minutes=policy.interval_minutes,
            )
            prow.enabled = policy.enabled
            prow.interval_minutes = policy.interval_minutes
            prow.updated_at = now

    def _acquire_run_lease(
        self,
        batch_run_id: uuid.UUID,
        *,
        interval_minutes: int,
    ) -> None:
        now = utcnow()
        lease_ttl = timedelta(seconds=self.automation_config.scheduler.lease_ttl_seconds)

        with self.session_factory() as session:
            self.sync_provider_states(session)
            ctrl = self.repo.get_or_create_scheduler_control(
                session, default_interval_minutes=interval_minutes
            )

            if ctrl.active_batch_run_id is not None:
                hb = _ensure_utc(ctrl.heartbeat_at)
                if hb is not None and (now - hb) < lease_ttl:
                    raise SchedulerOverlapError(
                        f"Discovery run {ctrl.active_batch_run_id} already active "
                        f"(owner={ctrl.active_owner_id}, heartbeat={hb.isoformat()})"
                    )
                # Recover stale/crashed run safely on restart
                stale_batch = session.get(DiscoveryBatchRun, ctrl.active_batch_run_id)
                if stale_batch is not None and stale_batch.overall_status == "RUNNING":
                    stale_batch.overall_status = "FAILED"
                    stale_batch.completed_at = now
                    stale_batch.error_summary = [
                        {
                            "error": "Recovered stale batch run lease after unexpected process interruption",
                            "previous_owner": ctrl.active_owner_id,
                        }
                    ]

            # Also close any orphaned RUNNING batch runs left over from crashes
            orphans = session.scalars(
                select(DiscoveryBatchRun).where(DiscoveryBatchRun.overall_status == "RUNNING")
            ).all()
            for orphan in orphans:
                orphan.overall_status = "FAILED"
                orphan.completed_at = now
                orphan.error_summary = [
                    {"error": "Marked FAILED during restart recovery (orphaned RUNNING batch)"}
                ]

            ctrl.active_batch_run_id = batch_run_id
            ctrl.active_owner_id = self.owner_id
            ctrl.heartbeat_at = now
            ctrl.last_run_started_at = now
            ctrl.interval_minutes = interval_minutes
            ctrl.updated_at = now
            session.commit()

    def _release_run_lease(
        self,
        batch_run_id: uuid.UUID,
        *,
        completed_at: datetime,
        next_run_at: datetime | None = None,
    ) -> None:
        with self.session_factory() as session:
            ctrl = self.repo.get_or_create_scheduler_control(
                session,
                default_interval_minutes=self.automation_config.scheduler.default_interval_minutes,
            )
            if ctrl.active_batch_run_id == batch_run_id:
                ctrl.active_batch_run_id = None
                ctrl.active_owner_id = None
            ctrl.last_run_completed_at = completed_at
            if next_run_at is not None:
                ctrl.next_run_at = next_run_at
            ctrl.updated_at = completed_at
            session.commit()

    def _select_due_providers(
        self,
        session: Session,
        *,
        requested_providers: list[str] | None,
        force: bool,
        now: datetime,
    ) -> list[str]:
        self.sync_provider_states(session)
        candidates = requested_providers if requested_providers is not None else list(ALL_TRACKED_PROVIDERS)
        due: list[str] = []

        for pname in candidates:
            policy = self.automation_config.get_provider_policy(pname)
            prow = session.get(ProviderSchedulerState, pname)

            if not force:
                if not policy.enabled or policy.skip_unsupported:
                    continue
                if prow is not None:
                    if not prow.enabled:
                        continue
                    cd = _ensure_utc(prow.cooldown_until)
                    if cd is not None and cd > now:
                        logger.info(
                            "Skipping provider in cooldown",
                            extra={"provider": pname, "cooldown_until": cd.isoformat()},
                        )
                        continue
                    last_ref = _ensure_utc(prow.last_succeeded_at or prow.last_attempted_at)
                    if last_ref is not None:
                        elapsed = now - last_ref
                        if elapsed < timedelta(minutes=policy.interval_minutes):
                            continue
            else:
                if requested_providers is None and (not policy.enabled or policy.skip_unsupported):
                    continue

            due.append(pname)

        return due

    async def _run_provider_group(
        self,
        provider_name: str,
        pairs: list[tuple[Company, CompanyEnrichment | None]],
        *,
        batch_run_id: uuid.UUID,
        dry_run: bool,
        persist: bool,
        only_verified: bool,
        lifecycle_dry_run: bool,
        lifecycle_counts: dict[str, int],
    ) -> tuple[list[CompanyDiscoverySummary], dict[str, int]]:
        policy: ProviderScheduleConfig = self.automation_config.get_provider_policy(provider_name)
        sem = asyncio.Semaphore(policy.concurrency)
        host_sems: dict[str, asyncio.Semaphore] = defaultdict(
            lambda: asyncio.Semaphore(policy.host_concurrency)
        )
        host_cooldowns: dict[str, float] = {}
        host_locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        host_last_done: dict[str, float] = {}

        results: list[CompanyDiscoverySummary] = []
        circuit_store = (
            HostCircuitStore(self.host_state_path)
            if self.host_state_path is not None
            else None
        )

        async with AsyncHttpClient(
            settings=self.settings,
            transport=self.transport,
            domain_concurrency_override=policy.host_concurrency,
            domain_min_delay_override=policy.request_delay_seconds,
            max_retries_override=policy.max_retries,
            host_circuit_store=circuit_store,
        ) as client:

            async def _run_one(
                company: Company, enrichment: CompanyEnrichment | None
            ) -> CompanyDiscoverySummary:
                target, _, pre_failure = self.registry.resolve_company_target(
                    company, enrichment, require_verified=only_verified
                )
                host_key = (
                    extract_rate_limit_host(f"https://{target.board_host}")
                    if target.board_host
                    else (
                        extract_rate_limit_host(target.careers_url)
                        if target.careers_url
                        else f"provider:{provider_name.lower()}"
                    )
                )

                async with sem, host_sems[host_key]:
                    # Check if this Workday/provider cluster hit 429 cooldown earlier in this batch or on disk
                    cooldown_deadline = host_cooldowns.get(host_key)
                    persisted_until = (
                        circuit_store.check_cooldown(host_key)
                        if circuit_store is not None
                        else None
                    )
                    now_mono = asyncio.get_running_loop().time()
                    if (
                        pre_failure is None
                        and provider_name == "Workday"
                        and (
                            (cooldown_deadline is not None and now_mono < cooldown_deadline)
                            or persisted_until is not None
                        )
                    ):
                        deferred = build_non_fetch_result(
                            target,
                            connector_name="workday_cxs_api",
                            status=DiscoveryStatus.BLOCKED,
                            error_details=(
                                f"Deferred due to Workday cluster host cooldown on '{host_key}' "
                                "after HTTP 429 rate limiting"
                            ),
                        )
                        deferred.http_status = 429
                        if persist and not dry_run:
                            with self.session_factory() as session:
                                run_id, new_c, upd_c, dup_c = self.repo.persist_discovery_result(
                                    session,
                                    batch_run_id=batch_run_id,
                                    connector_result=deferred,
                                    unique_normalized_jobs=[],
                                    in_batch_duplicates=0,
                                    rejected_count=0,
                                    lifecycle_dry_run=lifecycle_dry_run,
                                    config=self.automation_config,
                                    lifecycle_summary_out=lifecycle_counts,
                                )
                                session.commit()
                        else:
                            run_id, new_c, upd_c, dup_c = None, 0, 0, 0
                        return CompanyDiscoverySummary(
                            run_id=run_id,
                            company_id=deferred.company_id,
                            company_name=deferred.company_name,
                            provider=deferred.provider,
                            connector_name=deferred.connector_name,
                            board_identifier=deferred.board_identifier,
                            source_scope=deferred.source_scope,
                            source_endpoint=deferred.source_endpoint,
                            discovery_status=DiscoveryStatus.BLOCKED,
                            is_full_sync=False,
                            pagination_complete=False,
                            source_coverage=SourceCoverage.NONE,
                            http_status=429,
                            error_details=deferred.error_details,
                            persisted=bool(persist and not dry_run and run_id is not None),
                            dry_run=bool(dry_run or not persist),
                        )

                    if policy.inter_company_delay_seconds > 0:
                        async with host_locks[host_key]:
                            last_t = host_last_done.get(host_key)
                            if last_t is not None:
                                wait_s = policy.inter_company_delay_seconds - (
                                    asyncio.get_running_loop().time() - last_t
                                )
                                if wait_s > 0:
                                    await asyncio.sleep(wait_s)

                    summary = await self.discovery_service._discover_resolved_pair(
                        company,
                        enrichment,
                        client,
                        batch_run_id=batch_run_id,
                        dry_run=dry_run,
                        persist=persist,
                        require_verified=only_verified,
                        lifecycle_dry_run=lifecycle_dry_run,
                        lifecycle_summary_out=lifecycle_counts,
                    )
                    host_last_done[host_key] = asyncio.get_running_loop().time()

                    if (
                        provider_name == "Workday"
                        and summary.http_status == 429
                        and summary.discovery_status in {DiscoveryStatus.BLOCKED, DiscoveryStatus.PARTIAL}
                    ):
                        host_cooldowns[host_key] = (
                            asyncio.get_running_loop().time()
                            + min(float(policy.cooldown_minutes * 60), 300.0)
                        )
                        if circuit_store is not None:
                            circuit_store.open_circuit(host_key, float(policy.cooldown_minutes * 60))
                    return summary

            if provider_name == "Workday" and policy.concurrency <= 1:
                # Single-worker fallback runs Workday strictly sequentially
                for comp, enr in pairs:
                    results.append(await _run_one(comp, enr))
            else:
                # Workday runs concurrently across distinct wdN shards while host_sems(host_concurrency=1)
                # and host_locks keep each wdN cluster strictly serialized with inter-company delays.
                tasks = [asyncio.create_task(_run_one(comp, enr)) for comp, enr in pairs]
                results.extend(await asyncio.gather(*tasks))

            http_metrics = client.get_metrics()

        return results, http_metrics

    def _update_provider_state_after_run(
        self,
        session: Session,
        provider_name: str,
        summaries: list[CompanyDiscoverySummary],
        http_metrics: dict[str, int],
        *,
        attempted_at: datetime,
    ) -> dict[str, Any]:
        policy = self.automation_config.get_provider_policy(provider_name)
        prow = self.repo.get_or_create_provider_state(
            session,
            provider_name,
            enabled=policy.enabled,
            interval_minutes=policy.interval_minutes,
        )
        succeeded = sum(
            1
            for s in summaries
            if s.discovery_status in {DiscoveryStatus.SUCCESS, DiscoveryStatus.EMPTY_SUCCESS}
        )
        partial = sum(1 for s in summaries if s.discovery_status == DiscoveryStatus.PARTIAL)
        failed = sum(1 for s in summaries if s.discovery_status == DiscoveryStatus.FAILED)
        blocked = sum(1 for s in summaries if s.discovery_status == DiscoveryStatus.BLOCKED)

        prow.last_attempted_at = attempted_at
        prow.total_runs += 1
        prow.total_429 += http_metrics.get("http_429", 0)
        prow.total_403_captcha += http_metrics.get("http_403_captcha", 0)
        prow.total_retries += http_metrics.get("retries", 0)

        provider_had_success = (succeeded + partial) > 0 or (failed == 0 and blocked == 0)
        if provider_had_success:
            prow.last_succeeded_at = attempted_at
            prow.consecutive_failures = 0
            prow.cooldown_until = None
            prow.last_error = None
        else:
            prow.total_failures += 1
            prow.consecutive_failures += 1
            errors = [s.error_details for s in summaries if s.error_details]
            prow.last_error = errors[0] if errors else "All targeted companies failed or were blocked"
            if prow.consecutive_failures >= policy.cooldown_failure_threshold:
                prow.cooldown_until = attempted_at + timedelta(minutes=policy.cooldown_minutes)

        # Also apply cooldown if Workday hit pervasive 429 blocks with zero successes
        if (
            provider_name == "Workday"
            and http_metrics.get("http_429", 0) > 0
            and succeeded == 0
            and partial == 0
        ):
            prow.cooldown_until = attempted_at + timedelta(minutes=policy.cooldown_minutes)

        prow.updated_at = attempted_at
        return {
            "targeted": len(summaries),
            "succeeded": succeeded,
            "partial": partial,
            "failed": failed,
            "blocked": blocked,
            "raw_jobs": sum(s.raw_count for s in summaries),
            "new_jobs": sum(s.new_count for s in summaries),
            "updated_jobs": sum(s.updated_count for s in summaries),
            "http_429": http_metrics.get("http_429", 0),
            "http_403_captcha": http_metrics.get("http_403_captcha", 0),
            "retries": http_metrics.get("retries", 0),
        }

    async def run_once(
        self,
        *,
        trigger_type: str = "manual",
        providers: list[str] | None = None,
        limit: int | None = None,
        force: bool = True,
        dry_run: bool = False,
        persist: bool = True,
        only_verified: bool = True,
        lifecycle_dry_run: bool | None = None,
    ) -> DiscoveryBatchReport:
        """Execute a single restart-safe, provider-aware discovery cycle."""
        started_at = utcnow()
        batch_run_id = uuid.uuid4()
        effective_persist = bool(persist and not dry_run)
        effective_lifecycle_dry_run = (
            self.automation_config.lifecycle.dry_run
            if lifecycle_dry_run is None
            else lifecycle_dry_run
        )
        interval_mins = self.automation_config.scheduler.default_interval_minutes

        if effective_persist:
            self._acquire_run_lease(batch_run_id, interval_minutes=interval_mins)

        try:
            with self.session_factory() as session:
                due_providers = self._select_due_providers(
                    session,
                    requested_providers=providers,
                    force=force,
                    now=started_at,
                )
                pairs = (
                    self.repo.select_target_companies(
                        session,
                        providers=due_providers,
                        limit=limit,
                        only_verified=only_verified,
                    )
                    if due_providers
                    else []
                )
                if effective_persist:
                    session.add(
                        DiscoveryBatchRun(
                            batch_run_id=batch_run_id,
                            trigger_type=trigger_type,
                            overall_status="RUNNING",
                            started_at=started_at,
                            companies_targeted=len(pairs),
                            dry_run=False,
                            lifecycle_dry_run=effective_lifecycle_dry_run,
                        )
                    )
                    session.commit()

            # Group pairs by effective provider
            grouped: dict[str, list[tuple[Company, CompanyEnrichment | None]]] = defaultdict(list)
            for comp, enr in pairs:
                raw_prov = (comp.ats_provider or "").strip() or "Unknown"
                det = (enr.detected_ats_label or "").strip() if enr is not None else ""
                eff = "Workable" if raw_prov == "Other" and det.lower() == "workable" else raw_prov
                grouped[eff].append((comp, enr))

            lifecycle_counts: dict[str, int] = {
                "aging": 0,
                "stale": 0,
                "closed": 0,
                "reopened": 0,
            }

            provider_tasks = [
                asyncio.create_task(
                    self._run_provider_group(
                        pname,
                        plist,
                        batch_run_id=batch_run_id,
                        dry_run=dry_run,
                        persist=persist,
                        only_verified=only_verified,
                        lifecycle_dry_run=effective_lifecycle_dry_run,
                        lifecycle_counts=lifecycle_counts,
                    )
                )
                for pname, plist in grouped.items()
            ]
            provider_outputs = await asyncio.gather(*provider_tasks) if provider_tasks else []

            all_results: list[CompanyDiscoverySummary] = []
            provider_summary: dict[str, Any] = {}
            total_429 = 0
            total_403 = 0
            total_retries = 0
            completed_at = utcnow()

            if effective_persist:
                with self.session_factory() as session:
                    for (pname, _), (summaries, hmetrics) in zip(grouped.items(), provider_outputs):
                        all_results.extend(summaries)
                        total_429 += hmetrics.get("http_429", 0)
                        total_403 += hmetrics.get("http_403_captcha", 0)
                        total_retries += hmetrics.get("retries", 0)
                        provider_summary[pname] = self._update_provider_state_after_run(
                            session,
                            pname,
                            summaries,
                            hmetrics,
                            attempted_at=completed_at,
                        )
                    session.commit()
            else:
                for (pname, _), (summaries, hmetrics) in zip(grouped.items(), provider_outputs):
                    all_results.extend(summaries)
                    total_429 += hmetrics.get("http_429", 0)
                    total_403 += hmetrics.get("http_403_captcha", 0)
                    total_retries += hmetrics.get("retries", 0)
                    provider_summary[pname] = {
                        "targeted": len(summaries),
                        "raw_jobs": sum(s.raw_count for s in summaries),
                        "http_429": hmetrics.get("http_429", 0),
                    }

            report = DiscoveryBatchReport(
                batch_run_id=batch_run_id,
                dry_run=not effective_persist,
                persisted=effective_persist,
                companies_targeted=len(all_results),
                companies_succeeded=sum(
                    1 for r in all_results if r.discovery_status == DiscoveryStatus.SUCCESS
                ),
                companies_empty=sum(
                    1 for r in all_results if r.discovery_status == DiscoveryStatus.EMPTY_SUCCESS
                ),
                companies_partial=sum(
                    1 for r in all_results if r.discovery_status == DiscoveryStatus.PARTIAL
                ),
                companies_failed=sum(
                    1 for r in all_results if r.discovery_status == DiscoveryStatus.FAILED
                ),
                companies_blocked=sum(
                    1 for r in all_results if r.discovery_status == DiscoveryStatus.BLOCKED
                ),
                companies_unsupported=sum(
                    1 for r in all_results if r.discovery_status == DiscoveryStatus.UNSUPPORTED
                ),
                total_raw=sum(r.raw_count for r in all_results),
                total_normalized=sum(r.normalized_count for r in all_results),
                total_new=sum(r.new_count for r in all_results),
                total_updated=sum(r.updated_count for r in all_results),
                total_duplicates=sum(r.duplicate_count for r in all_results),
                total_rejected=sum(r.rejected_count for r in all_results),
                results=all_results,
            )

            if effective_persist:
                duration_ms = max(0, int((completed_at - started_at).total_seconds() * 1000))
                errors = [
                    {
                        "company_id": str(r.company_id),
                        "company_name": r.company_name,
                        "provider": r.provider,
                        "status": r.discovery_status.value,
                        "error": r.error_details,
                    }
                    for r in all_results
                    if r.discovery_status in {DiscoveryStatus.FAILED, DiscoveryStatus.BLOCKED}
                ]
                overall_status = (
                    "COMPLETED_WITH_ERRORS"
                    if (report.companies_failed > 0 or report.companies_blocked > 0)
                    else "COMPLETED"
                )
                with self.session_factory() as session:
                    batch_row = session.get(DiscoveryBatchRun, batch_run_id)
                    if batch_row is not None:
                        batch_row.overall_status = overall_status
                        batch_row.completed_at = completed_at
                        batch_row.duration_ms = duration_ms
                        batch_row.companies_succeeded = report.companies_succeeded
                        batch_row.companies_empty = report.companies_empty
                        batch_row.companies_partial = report.companies_partial
                        batch_row.companies_failed = report.companies_failed
                        batch_row.companies_blocked = report.companies_blocked
                        batch_row.companies_unsupported = report.companies_unsupported
                        batch_row.raw_jobs_fetched = report.total_raw
                        batch_row.new_jobs_inserted = report.total_new
                        batch_row.existing_jobs_updated = report.total_updated
                        batch_row.duplicate_jobs_detected = report.total_duplicates
                        batch_row.rejected_jobs_count = report.total_rejected
                        batch_row.jobs_marked_aging = lifecycle_counts["aging"]
                        batch_row.jobs_marked_stale = lifecycle_counts["stale"]
                        batch_row.jobs_marked_closed = lifecycle_counts["closed"]
                        batch_row.jobs_reopened = lifecycle_counts["reopened"]
                        batch_row.http_429_count = total_429
                        batch_row.http_403_captcha_count = total_403
                        batch_row.retry_count = total_retries
                        batch_row.error_summary = errors[:50]
                        batch_row.provider_summary = provider_summary
                        session.commit()

            return report
        except Exception as exc:
            if effective_persist:
                with self.session_factory() as session:
                    batch_row = session.get(DiscoveryBatchRun, batch_run_id)
                    if batch_row is not None and batch_row.overall_status == "RUNNING":
                        batch_row.overall_status = "FAILED"
                        batch_row.completed_at = utcnow()
                        batch_row.error_summary = [{"error": f"{type(exc).__name__}: {exc}"}]
                        session.commit()
            raise
        finally:
            if effective_persist:
                self._release_run_lease(batch_run_id, completed_at=utcnow())

    def pause(self) -> dict[str, Any]:
        with self.session_factory() as session:
            res = set_scheduler_pause(
                session,
                True,
                default_interval_minutes=self.automation_config.scheduler.default_interval_minutes,
            )
            session.commit()
            return res

    def resume(self) -> dict[str, Any]:
        with self.session_factory() as session:
            res = set_scheduler_pause(
                session,
                False,
                default_interval_minutes=self.automation_config.scheduler.default_interval_minutes,
            )
            session.commit()
            return res

    def stop(self) -> dict[str, Any]:
        self._stop_event.set()
        with self.session_factory() as session:
            res = request_scheduler_stop(
                session,
                default_interval_minutes=self.automation_config.scheduler.default_interval_minutes,
            )
            session.commit()
            return res

    def get_status(self) -> dict[str, Any]:
        with self.session_factory() as session:
            self.sync_provider_states(session)
            session.commit()
            return get_scheduler_health_report(
                session, automation_config=self.automation_config
            )

    async def start(
        self,
        *,
        interval_minutes: int | None = None,
        max_cycles: int | None = None,
        providers: list[str] | None = None,
        dry_run: bool = False,
        lifecycle_dry_run: bool | None = None,
        sleep_chunk_seconds: float = 1.0,
        install_signal_handlers: bool = False,
    ) -> list[DiscoveryBatchReport]:
        """Run the configurable scheduler loop with pause/resume and graceful shutdown."""
        effective_interval = (
            interval_minutes
            if interval_minutes is not None
            else self.automation_config.scheduler.default_interval_minutes
        )
        if effective_interval < self.automation_config.scheduler.min_interval_minutes:
            logger.warning(
                "Requested interval %sm is below configured minimum %sm; proceeding only as configured",
                effective_interval,
                self.automation_config.scheduler.min_interval_minutes,
            )

        self._stop_event.clear()
        with self.session_factory() as session:
            self.sync_provider_states(session)
            ctrl = self.repo.get_or_create_scheduler_control(
                session, default_interval_minutes=effective_interval
            )
            ctrl.status = "PAUSED" if ctrl.is_paused else "RUNNING"
            ctrl.stop_requested = False
            ctrl.interval_minutes = effective_interval
            ctrl.updated_at = utcnow()
            session.commit()

        if install_signal_handlers:
            loop = asyncio.get_running_loop()
            for sig in (signal.SIGINT, signal.SIGTERM):
                try:
                    loop.add_signal_handler(sig, self._stop_event.set)
                except NotImplementedError:
                    # Windows ProactorEventLoop does not support add_signal_handler
                    pass

        reports: list[DiscoveryBatchReport] = []
        cycles = 0

        try:
            while not self._stop_event.is_set():
                with self.session_factory() as session:
                    ctrl = self.repo.get_or_create_scheduler_control(
                        session, default_interval_minutes=effective_interval
                    )
                    if ctrl.stop_requested:
                        break
                    paused = ctrl.is_paused

                if paused:
                    await asyncio.sleep(sleep_chunk_seconds)
                    continue

                if max_cycles is not None and cycles >= max_cycles:
                    break

                try:
                    report = await self.run_once(
                        trigger_type="scheduled",
                        providers=providers,
                        force=False,
                        dry_run=dry_run,
                        persist=not dry_run,
                        lifecycle_dry_run=lifecycle_dry_run,
                    )
                    reports.append(report)
                except SchedulerOverlapError as exc:
                    logger.warning("Skipped overlapping scheduled cycle: %s", exc)

                cycles += 1
                if max_cycles is not None and cycles >= max_cycles:
                    break

                next_run = utcnow() + timedelta(minutes=effective_interval)
                with self.session_factory() as session:
                    ctrl = self.repo.get_or_create_scheduler_control(
                        session, default_interval_minutes=effective_interval
                    )
                    ctrl.next_run_at = next_run
                    ctrl.updated_at = utcnow()
                    session.commit()

                while not self._stop_event.is_set() and utcnow() < next_run:
                    with self.session_factory() as session:
                        ctrl = self.repo.get_or_create_scheduler_control(
                            session, default_interval_minutes=effective_interval
                        )
                        if ctrl.stop_requested:
                            self._stop_event.set()
                            break
                    await asyncio.sleep(min(sleep_chunk_seconds, 1.0))
        finally:
            with self.session_factory() as session:
                ctrl = self.repo.get_or_create_scheduler_control(
                    session, default_interval_minutes=effective_interval
                )
                ctrl.status = "STOPPED"
                ctrl.stop_requested = False
                ctrl.updated_at = utcnow()
                session.commit()

        return reports
