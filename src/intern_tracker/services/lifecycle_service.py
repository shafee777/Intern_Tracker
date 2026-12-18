"""Evidence-based job freshness classification and lifecycle management service."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from intern_tracker.config.automation import (
    AutomationConfig,
    FreshnessPolicyConfig,
    LifecyclePolicyConfig,
    get_automation_config,
)
from intern_tracker.connectors.schemas import (
    ConnectorDiscoveryResult,
    DiscoveryStatus,
    SourceCoverage,
)
from intern_tracker.db.models import Company, Job, JobLifecycleEvent, JobStatusHistory


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def classify_freshness_from_dates(
    *,
    posted_at: datetime | None = None,
    published_at: datetime | None = None,
    source_updated_at: datetime | None = None,
    first_seen_at: datetime | None = None,
    last_seen_at: datetime | None = None,
    as_of: datetime | None = None,
    policy: FreshnessPolicyConfig | None = None,
) -> tuple[float | None, str, str | None]:
    """Classify job freshness using strongest available date evidence without altering job status."""
    cfg = policy or get_automation_config().freshness
    eval_time = _ensure_utc(as_of) or utcnow()

    candidates: tuple[tuple[str, datetime | None], ...] = (
        ("posted_at", posted_at),
        ("published_at", published_at),
        ("source_updated_at", source_updated_at),
        ("first_seen_at", first_seen_at),
        ("last_seen_at", last_seen_at),
    )

    chosen_source: str | None = None
    chosen_dt: datetime | None = None
    for name, dt_val in candidates:
        normalized = _ensure_utc(dt_val)
        if normalized is not None:
            chosen_source = name
            chosen_dt = normalized
            break

    if chosen_dt is None:
        return None, "UNKNOWN", None

    age_days = max(0.0, round((eval_time - chosen_dt).total_seconds() / 86400.0, 1))
    if age_days <= float(cfg.fresh_max_days):
        return age_days, "FRESH", chosen_source
    if age_days <= float(cfg.recent_max_days):
        return age_days, "RECENT", chosen_source
    if age_days <= float(cfg.aging_max_days):
        return age_days, "AGING", chosen_source
    return age_days, "STALE", chosen_source


def classify_job_freshness(
    job: Job,
    *,
    as_of: datetime | None = None,
    policy: FreshnessPolicyConfig | None = None,
) -> tuple[float | None, str, str | None]:
    """Classify freshness for an ORM Job instance using strongest available timestamp."""
    return classify_freshness_from_dates(
        posted_at=getattr(job, "posted_at", None),
        published_at=job.published_at,
        source_updated_at=getattr(job, "source_updated_at", None),
        first_seen_at=getattr(job, "first_seen_at", None),
        last_seen_at=getattr(job, "last_seen_at", None),
        as_of=as_of,
        policy=policy,
    )


def resolve_active_lifecycle_state(
    *,
    posted_at: datetime | None = None,
    published_at: datetime | None = None,
    source_updated_at: datetime | None = None,
    first_seen_at: datetime | None = None,
    last_seen_at: datetime | None = None,
    just_reopened: bool = False,
    as_of: datetime | None = None,
    freshness_policy: FreshnessPolicyConfig | None = None,
) -> tuple[str, float | None, str, str | None]:
    """Determine lifecycle_state for an active (OPEN) job without conflating age with closure."""
    age_days, freshness, date_source = classify_freshness_from_dates(
        posted_at=posted_at,
        published_at=published_at,
        source_updated_at=source_updated_at,
        first_seen_at=first_seen_at,
        last_seen_at=last_seen_at,
        as_of=as_of,
        policy=freshness_policy,
    )
    if just_reopened:
        return "REOPENED", age_days, freshness, date_source
    if freshness == "STALE":
        return "STALE", age_days, freshness, date_source
    if freshness == "AGING":
        return "AGING", age_days, freshness, date_source
    return "OPEN", age_days, freshness, date_source


def is_reliable_complete_snapshot(
    connector_result: ConnectorDiscoveryResult,
    *,
    lifecycle_policy: LifecyclePolicyConfig | None = None,
) -> tuple[bool, str]:
    """Verify whether a connector result constitutes a complete board snapshot safe for missing-job tracking."""
    policy = lifecycle_policy or get_automation_config().lifecycle
    allowed_providers = {p.lower() for p in policy.snapshot_capable_providers}

    if connector_result.provider.lower() not in allowed_providers:
        return (
            False,
            f"Provider '{connector_result.provider}' is not configured as a complete-snapshot source",
        )
    if connector_result.discovery_status not in {
        DiscoveryStatus.SUCCESS,
        DiscoveryStatus.EMPTY_SUCCESS,
    }:
        return (
            False,
            f"Discovery status '{connector_result.discovery_status.value}' is not a complete success",
        )
    if not connector_result.is_full_sync or not connector_result.pagination_complete:
        return False, "Sync was partial or pagination did not complete"
    if connector_result.source_coverage != SourceCoverage.FULL:
        return (
            False,
            f"Source coverage '{connector_result.source_coverage.value}' is not FULL",
        )
    if (
        connector_result.discovery_status == DiscoveryStatus.EMPTY_SUCCESS
        and not policy.allow_empty_board_closure
    ):
        return (
            False,
            "EMPTY_SUCCESS cannot trigger closure while allow_empty_board_closure is disabled",
        )
    return True, "Complete verified board snapshot"


@dataclass
class LifecycleEvaluationSummary:
    """Aggregated summary of lifecycle evaluations or dry-run proposals."""

    dry_run: bool = True
    evaluated_jobs: int = 0
    marked_aging: int = 0
    marked_stale: int = 0
    marked_closed: int = 0
    reopened: int = 0
    missing_incremented: int = 0
    preserved_partial_or_failed: int = 0
    freshness_distribution: dict[str, int] = field(default_factory=dict)
    lifecycle_distribution: dict[str, int] = field(default_factory=dict)
    proposed_transitions: list[dict[str, Any]] = field(default_factory=list)


class JobLifecycleService:
    """Manages evidence-based job lifecycle transitions and freshness evaluation."""

    def __init__(self, config: AutomationConfig | None = None) -> None:
        self.config = config or get_automation_config()

    def reconcile_after_company_discovery(
        self,
        session: Session,
        *,
        connector_result: ConnectorDiscoveryResult,
        seen_job_ids: set[uuid.UUID],
        batch_run_id: uuid.UUID | None,
        run_id: uuid.UUID | None,
        lifecycle_dry_run: bool | None = None,
        now: datetime | None = None,
    ) -> LifecycleEvaluationSummary:
        """Evaluate missing jobs for a company after discovery with strict anti-mass-closure guards."""
        eval_time = now or utcnow()
        policy = self.config.lifecycle
        effective_dry_run = policy.dry_run if lifecycle_dry_run is None else lifecycle_dry_run
        summary = LifecycleEvaluationSummary(dry_run=effective_dry_run)

        if connector_result.discovery_status not in {
            DiscoveryStatus.SUCCESS,
            DiscoveryStatus.EMPTY_SUCCESS,
            DiscoveryStatus.PARTIAL,
        }:
            # Failed, blocked, or unsupported runs must preserve all active jobs untouched.
            active_count = len(
                session.scalars(
                    select(Job.id).where(
                        Job.company_id == connector_result.company_id,
                        Job.source_scope == connector_result.source_scope,
                        Job.is_active.is_(True),
                    )
                ).all()
            )
            summary.preserved_partial_or_failed = active_count
            return summary

        active_jobs = session.scalars(
            select(Job).where(
                Job.company_id == connector_result.company_id,
                Job.source_scope == connector_result.source_scope,
                Job.is_active.is_(True),
            )
        ).all()

        # Observation succeeded (or partial): mark last_checked_at on active jobs for PARTIAL?
        # Requirement: last_checked_at = Most recent successful observation of the relevant source or board.
        # For complete SUCCESS/EMPTY_SUCCESS, update last_checked_at on all active jobs on that board.
        is_snapshot, snapshot_reason = is_reliable_complete_snapshot(
            connector_result, lifecycle_policy=policy
        )

        for job in active_jobs:
            summary.evaluated_jobs += 1
            if job.id in seen_job_ids:
                continue

            if connector_result.discovery_status in {
                DiscoveryStatus.SUCCESS,
                DiscoveryStatus.EMPTY_SUCCESS,
            }:
                if not effective_dry_run:
                    job.last_checked_at = eval_time

            if not is_snapshot:
                summary.preserved_partial_or_failed += 1
                continue

            next_missing = (job.consecutive_missing_count or 0) + 1
            should_close = (
                policy.allow_auto_closure
                and next_missing >= policy.missing_runs_before_closure
            )

            if effective_dry_run:
                summary.missing_incremented += 1
                if next_missing >= policy.missing_runs_before_closure:
                    summary.marked_closed += 1
                    summary.proposed_transitions.append(
                        {
                            "job_id": str(job.id),
                            "title": job.title,
                            "current_status": job.status,
                            "current_lifecycle_state": job.lifecycle_state,
                            "proposed_state": "CLOSED",
                            "consecutive_missing_if_applied": next_missing,
                            "reason": snapshot_reason,
                        }
                    )
                continue

            job.consecutive_missing_count = next_missing
            summary.missing_incremented += 1

            if should_close:
                prev_status = job.status
                prev_state = job.lifecycle_state
                reason = (
                    f"Absent in {next_missing} consecutive complete snapshots "
                    f"for {connector_result.source_scope}"
                )
                job.status = "CLOSED"
                job.is_active = False
                job.lifecycle_state = "CLOSED"
                job.closure_reason = reason
                job.status_changed_at = eval_time
                job.lifecycle_changed_at = eval_time
                session.add(
                    JobStatusHistory(
                        history_id=uuid.uuid4(),
                        job_id=job.id,
                        run_id=run_id,
                        previous_status=prev_status,
                        new_status="CLOSED",
                        reason=reason,
                    )
                )
                session.add(
                    JobLifecycleEvent(
                        event_id=uuid.uuid4(),
                        job_id=job.id,
                        batch_run_id=batch_run_id,
                        run_id=run_id,
                        previous_state=prev_state,
                        new_state="CLOSED",
                        previous_status=prev_status,
                        new_status="CLOSED",
                        reason=reason,
                        evidence={
                            "consecutive_missing_count": next_missing,
                            "source_scope": connector_result.source_scope,
                            "provider": connector_result.provider,
                        },
                        dry_run=False,
                    )
                )
                summary.marked_closed += 1

        return summary

    def evaluate_database_lifecycle(
        self,
        session: Session,
        *,
        dry_run: bool = True,
        as_of: datetime | None = None,
        batch_run_id: uuid.UUID | None = None,
    ) -> LifecycleEvaluationSummary:
        """Evaluate freshness and lifecycle states across all active jobs in the database."""
        eval_time = _ensure_utc(as_of) or utcnow()
        summary = LifecycleEvaluationSummary(dry_run=dry_run)

        rows = session.execute(
            select(Job, Company.company_name)
            .join(Company, Job.company_id == Company.company_id)
            .where(Job.is_active.is_(True))
        ).all()

        for job, company_name in rows:
            summary.evaluated_jobs += 1
            new_state, age_days, freshness, date_source = resolve_active_lifecycle_state(
                posted_at=getattr(job, "posted_at", None),
                published_at=job.published_at,
                source_updated_at=getattr(job, "source_updated_at", None),
                first_seen_at=job.first_seen_at,
                last_seen_at=job.last_seen_at,
                just_reopened=False,
                as_of=eval_time,
                freshness_policy=self.config.freshness,
            )
            summary.freshness_distribution[freshness] = (
                summary.freshness_distribution.get(freshness, 0) + 1
            )
            summary.lifecycle_distribution[new_state] = (
                summary.lifecycle_distribution.get(new_state, 0) + 1
            )

            current_state = getattr(job, "lifecycle_state", "OPEN") or "OPEN"
            if new_state != current_state:
                if new_state == "AGING":
                    summary.marked_aging += 1
                elif new_state == "STALE":
                    summary.marked_stale += 1

                if len(summary.proposed_transitions) < 100:
                    summary.proposed_transitions.append(
                        {
                            "job_id": str(job.id),
                            "company_name": company_name,
                            "title": job.title,
                            "current_status": job.status,
                            "current_lifecycle_state": current_state,
                            "proposed_lifecycle_state": new_state,
                            "freshness": freshness,
                            "age_days": age_days,
                            "date_evidence": date_source,
                        }
                    )

                if not dry_run:
                    job.lifecycle_state = new_state
                    job.lifecycle_changed_at = eval_time
                    session.add(
                        JobLifecycleEvent(
                            event_id=uuid.uuid4(),
                            job_id=job.id,
                            batch_run_id=batch_run_id,
                            run_id=None,
                            previous_state=current_state,
                            new_state=new_state,
                            previous_status=job.status,
                            new_status=job.status,
                            reason=f"Freshness threshold classification ({freshness}, age={age_days}d via {date_source})",
                            evidence={
                                "freshness": freshness,
                                "age_days": age_days,
                                "date_evidence": date_source,
                            },
                            dry_run=False,
                        )
                    )

        return summary
