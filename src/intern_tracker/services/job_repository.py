"""Non-destructive database repository for Checkpoint 4 job discovery runs and job upserts."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from intern_tracker.config.automation import AutomationConfig, get_automation_config
from intern_tracker.connectors.registry import VERIFIED_ENRICHMENT_STATUSES
from intern_tracker.connectors.schemas import ConnectorDiscoveryResult
from intern_tracker.db.models import (
    Company,
    CompanyEnrichment,
    DiscoveryBatchRun,
    Job,
    JobDiscoveryRun,
    JobLifecycleEvent,
    JobStatusHistory,
    ProviderSchedulerState,
    SchedulerControlState,
)
from intern_tracker.normalization.schemas import NormalizedJob
from intern_tracker.services.lifecycle_service import (
    JobLifecycleService,
    LifecycleEvaluationSummary,
    resolve_active_lifecycle_state,
)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _to_decimal(val: float | None) -> Decimal | None:
    if val is None:
        return None
    return Decimal(str(round(val, 1)))


def _serialized_provenance(normalized: NormalizedJob) -> dict[str, Any]:
    return {
        key: prov.model_dump(mode="json")
        for key, prov in normalized.field_provenance.items()
    }


def _serialized_extraction_metadata(normalized: NormalizedJob) -> dict[str, Any]:
    return {
        **normalized.extraction_metadata,
        "role_classification_confidence_raw": normalized.role_classification_confidence,
        "deduplication_confidence": normalized.deduplication_decision.confidence,
        "deduplication_explanation": normalized.deduplication_decision.explanation,
        "deduplication_limitations": list(normalized.deduplication_decision.limitations),
        "normalization_warnings": list(normalized.normalization_warnings),
    }


def _parse_iso_datetime(raw: Any) -> datetime | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, datetime):
        return raw if raw.tzinfo is not None else raw.replace(tzinfo=timezone.utc)
    if isinstance(raw, (int, float)) and raw > 0:
        seconds = raw / 1000.0 if raw > 1e11 else float(raw)
        return datetime.fromtimestamp(seconds, tz=timezone.utc)
    if isinstance(raw, str):
        try:
            dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
            return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


def _extract_source_updated_at(norm: NormalizedJob) -> datetime | None:
    raw = norm.raw_payload or {}
    for key in ("updated_at", "updatedAt", "lastUpdatedAt", "releasedDate"):
        if key in raw:
            parsed = _parse_iso_datetime(raw.get(key))
            if parsed is not None:
                return parsed
    detail = raw.get("detail") if isinstance(raw.get("detail"), dict) else None
    if detail:
        for key in ("updated_at", "updatedAt", "releasedDate"):
            if key in detail:
                parsed = _parse_iso_datetime(detail.get(key))
                if parsed is not None:
                    return parsed
    return None


def _non_empty_str(val: str | None) -> bool:
    return bool(val and val.strip())


class JobDiscoveryRepository:
    """Safely persists discovery runs, normalized jobs, and status history without touching company/enrichment tables."""

    def find_company_with_enrichment(
        self,
        session: Session,
        company_identifier: str | uuid.UUID,
    ) -> tuple[Company, CompanyEnrichment | None] | None:
        stmt = (
            select(Company, CompanyEnrichment)
            .outerjoin(CompanyEnrichment, Company.company_id == CompanyEnrichment.company_id)
            .options(selectinload(Company.evidences))
        )
        if isinstance(company_identifier, uuid.UUID):
            company_pair = session.execute(
                stmt.where(Company.company_id == company_identifier)
            ).first()
        else:
            raw = str(company_identifier).strip()
            try:
                uid = uuid.UUID(raw)
                company_pair = session.execute(stmt.where(Company.company_id == uid)).first()
            except ValueError:
                company_pair = session.execute(
                    stmt.where(func.lower(Company.company_name) == raw.lower())
                ).first()
        if company_pair is None:
            return None
        return company_pair[0], company_pair[1]

    def select_target_companies(
        self,
        session: Session,
        *,
        providers: list[str] | None = None,
        limit: int | None = None,
        only_verified: bool = True,
    ) -> list[tuple[Company, CompanyEnrichment | None]]:
        stmt = (
            select(Company, CompanyEnrichment)
            .outerjoin(CompanyEnrichment, Company.company_id == CompanyEnrichment.company_id)
            .options(selectinload(Company.evidences))
        )
        if providers:
            direct_providers = list(providers)
            clauses = [Company.ats_provider.in_(direct_providers)]
            label_map = {
                "Workable": "Workable",
                "Eightfold": "Eightfold",
                "Keka": "Keka",
                "Kula": "Kula",
                "Zoho Recruit": "Zoho Recruit",
                "PyjamaHR": "PyjamaHR",
                "Amazon": "In-house Amazon Jobs API",
                "Google": "In-house Google Careers Portal",
                "Apple": "In-house Apple Jobs Portal",
                "Freshteam": "Freshteam",
                "SAP SuccessFactors": "SAP SuccessFactors",
                "MyNextHire": "MyNextHire",
                "Radancy": "Radancy / TalentBrew",
                "Avature": "Avature",
                "UKG Pro": "UKG Pro (UltiPro)",
                "Reczee": "Reczee",
                "Trakstar Hire": "Trakstar Hire",
                "JazzHR": "JazzHR",
                "Kenexa BrassRing": "Kenexa BrassRing",
                "Goldman Sachs": "Goldman Sachs GraphQL",
                "JSON-LD": "JSON-LD JobPosting",
            }
            other_labels = [label_map[p] for p in providers if p in label_map]
            if other_labels:
                clauses.append(
                    (Company.ats_provider == "Other")
                    & (CompanyEnrichment.detected_ats_label.in_(other_labels))
                )
            if "Atlassian" in providers:
                clauses.append(
                    (Company.ats_provider.in_(["Other", "iCIMS"]))
                    & (CompanyEnrichment.detected_ats_label == "Atlassian SSR")
                )
            if "Phenom" in providers:
                clauses.append(
                    (Company.ats_provider == "Other")
                    & (CompanyEnrichment.detected_ats_label.in_(["Phenom", "Phenom People"]))
                )
            if "D. E. Shaw" in providers:
                clauses.append(
                    (Company.ats_provider == "Other")
                    & (Company.company_name == "D. E. Shaw")
                )
            if "Upstox" in providers:
                clauses.append(
                    (Company.ats_provider == "Other")
                    & (Company.company_name == "Upstox")
                )
            stmt = stmt.where(or_(*clauses))
        if only_verified:
            stmt = stmt.where(CompanyEnrichment.enrichment_status.in_(VERIFIED_ENRICHMENT_STATUSES))
        stmt = stmt.order_by(Company.priority.asc(), Company.company_name.asc())
        if limit is not None:
            stmt = stmt.limit(limit)
        return [(row[0], row[1]) for row in session.execute(stmt).all()]

    def _find_existing_job(self, session: Session, norm: NormalizedJob) -> Job | None:
        existing = session.scalar(
            select(Job).where(
                Job.company_id == norm.company_id,
                Job.deduplication_key == norm.deduplication_key,
            )
        )
        if existing is None and norm.external_job_id:
            existing = session.scalar(
                select(Job).where(
                    Job.company_id == norm.company_id,
                    Job.source_provider == norm.source_provider,
                    Job.external_job_id == norm.external_job_id,
                )
            )
        return existing

    def _apply_existing_job_update(
        self,
        session: Session,
        existing: Job,
        norm: NormalizedJob,
        *,
        run_id: uuid.UUID,
        fk_batch_run_id: uuid.UUID | None,
        now: datetime,
        config: AutomationConfig,
        lifecycle_dry_run: bool = False,
    ) -> tuple[bool, bool, bool, bool]:
        """Update an existing Job safely without overwriting non-empty descriptions or original posted dates.

        Returns (updated, reopened, marked_aging, marked_stale).
        """
        provenance_json = _serialized_provenance(norm)
        meta_json = _serialized_extraction_metadata(norm)
        loc_str = norm.normalized_location.formatted_location or norm.normalized_location.original_location
        src_updated = _extract_source_updated_at(norm)

        incoming_has_desc = _non_empty_str(norm.description_text) or _non_empty_str(
            norm.original_description
        )
        existing_has_desc = _non_empty_str(existing.description_text) or _non_empty_str(
            existing.description
        )
        preserve_existing_desc = existing_has_desc and not incoming_has_desc

        content_changed = (
            (not preserve_existing_desc and existing.content_hash != norm.content_hash)
            or existing.title != (norm.normalized_title or norm.original_title)
            or (bool(loc_str) and existing.normalized_location != loc_str)
            or (bool(norm.canonical_url) and existing.canonical_url != norm.canonical_url)
            or (
                norm.employment_type.value != "UNKNOWN"
                and existing.employment_type != norm.employment_type.value
            )
            or (
                norm.experience_level.value != "UNKNOWN"
                and existing.experience_level != norm.experience_level.value
            )
        )

        prev_status = existing.status
        prev_lifecycle = getattr(existing, "lifecycle_state", "OPEN") or "OPEN"
        reopened = (existing.status != "OPEN") or (not existing.is_active) or (prev_lifecycle == "CLOSED")

        if reopened and not lifecycle_dry_run:
            session.add(
                JobStatusHistory(
                    history_id=uuid.uuid4(),
                    job_id=existing.id,
                    run_id=run_id,
                    previous_status=prev_status,
                    new_status="OPEN",
                    reason=f"Re-discovered on active board via {norm.connector_name}",
                )
            )
            existing.status = "OPEN"
            existing.is_active = True
            existing.closure_reason = None
            existing.status_changed_at = now

        existing.last_seen_run_id = run_id
        existing.last_seen_at = now
        existing.last_checked_at = now
        existing.last_verified_at = now
        if not lifecycle_dry_run:
            existing.consecutive_missing_count = 0

        # Preserve original posting dates; only backfill if missing
        if existing.published_at is None and norm.published_at is not None:
            existing.published_at = norm.published_at
        if getattr(existing, "posted_at", None) is None:
            existing.posted_at = existing.published_at or norm.published_at
        if src_updated is not None:
            existing.source_updated_at = src_updated

        new_lifecycle_state, age_days, freshness, date_source = resolve_active_lifecycle_state(
            posted_at=getattr(existing, "posted_at", None),
            published_at=existing.published_at,
            source_updated_at=getattr(existing, "source_updated_at", None),
            first_seen_at=existing.first_seen_at,
            last_seen_at=existing.last_seen_at,
            just_reopened=reopened,
            as_of=now,
            freshness_policy=config.freshness,
        )

        marked_aging = False
        marked_stale = False
        if reopened:
            if not lifecycle_dry_run:
                existing.lifecycle_state = "REOPENED"
                existing.lifecycle_changed_at = now
                session.add(
                    JobLifecycleEvent(
                        event_id=uuid.uuid4(),
                        job_id=existing.id,
                        batch_run_id=fk_batch_run_id,
                        run_id=run_id,
                        previous_state=prev_lifecycle,
                        new_state="REOPENED",
                        previous_status=prev_status,
                        new_status="OPEN",
                        reason=f"Previously {prev_lifecycle}/{prev_status} job reappeared via {norm.connector_name}",
                        evidence={"freshness": freshness, "age_days": age_days, "date_evidence": date_source},
                        dry_run=False,
                    )
                )
        elif new_lifecycle_state != prev_lifecycle:
            if new_lifecycle_state == "AGING":
                marked_aging = True
            elif new_lifecycle_state == "STALE":
                marked_stale = True
            if not lifecycle_dry_run:
                existing.lifecycle_state = new_lifecycle_state
                existing.lifecycle_changed_at = now
                session.add(
                    JobLifecycleEvent(
                        event_id=uuid.uuid4(),
                        job_id=existing.id,
                        batch_run_id=fk_batch_run_id,
                        run_id=run_id,
                        previous_state=prev_lifecycle,
                        new_state=new_lifecycle_state,
                        previous_status=prev_status,
                        new_status=existing.status,
                        reason=f"Observed active job classified as {new_lifecycle_state} ({freshness}, age={age_days}d via {date_source})",
                        evidence={"freshness": freshness, "age_days": age_days, "date_evidence": date_source},
                        dry_run=False,
                    )
                )

        if content_changed:
            existing.title = norm.normalized_title or norm.original_title
            existing.original_job_title = norm.original_title
            if not preserve_existing_desc:
                existing.description = norm.original_description
                existing.description_text = norm.description_text
                existing.raw_payload = dict(norm.raw_payload)
                existing.content_hash = norm.content_hash
            if _non_empty_str(norm.department):
                existing.department = norm.department
            if _non_empty_str(norm.team):
                existing.team = norm.team
            if _non_empty_str(norm.category):
                existing.category = norm.category
            existing.canonical_role = norm.canonical_role or "Unknown"
            existing.role_family = norm.role_family or "Other Technical Roles"
            existing.role_specialization = list(norm.specializations)
            existing.role_classification_confidence = norm.db_role_classification_confidence
            existing.role_classification_method = norm.role_classification_method
            existing.employment_type = norm.employment_type.value
            existing.experience_level = norm.experience_level.value
            existing.min_experience_years = _to_decimal(norm.min_experience_years)
            existing.max_experience_years = _to_decimal(norm.max_experience_years)
            if _non_empty_str(norm.normalized_location.original_location):
                existing.location = norm.normalized_location.original_location
            if _non_empty_str(loc_str):
                existing.normalized_location = loc_str
            if _non_empty_str(norm.normalized_location.country):
                existing.country = norm.normalized_location.country
            existing.workplace_type = norm.db_workplace_type
            existing.remote_eligibility = norm.db_remote_eligibility
            if _non_empty_str(norm.original_job_url):
                existing.job_url = norm.original_job_url
            if _non_empty_str(norm.application_url):
                existing.application_url = norm.application_url
            if _non_empty_str(norm.source_url):
                existing.source_url = norm.source_url
            if norm.application_deadline is not None:
                existing.application_deadline = norm.application_deadline
            existing.extraction_metadata = meta_json
            existing.field_provenance = provenance_json
            if _non_empty_str(norm.canonical_url):
                existing.canonical_url = norm.canonical_url
            if src_updated is not None:
                existing.updated_at = src_updated

        return bool(content_changed or (reopened and not lifecycle_dry_run)), reopened, marked_aging, marked_stale

    def persist_discovery_result(
        self,
        session: Session,
        *,
        batch_run_id: uuid.UUID,
        connector_result: ConnectorDiscoveryResult,
        unique_normalized_jobs: list[NormalizedJob],
        in_batch_duplicates: int,
        rejected_count: int,
        lifecycle_dry_run: bool | None = None,
        config: AutomationConfig | None = None,
        lifecycle_summary_out: dict[str, int] | None = None,
    ) -> tuple[uuid.UUID, int, int, int]:
        """Persist JobDiscoveryRun, upsert normalized jobs safely, and reconcile lifecycle.

        Upsert policy:
        - Lookup existing Job by (company_id, deduplication_key), falling back to
          (company_id, source_provider, external_job_id) when external_job_id is non-null.
        - Never close or delete existing jobs on FAILED, BLOCKED, PARTIAL, UNSUPPORTED,
          or a single EMPTY_SUCCESS run.
        - Never overwrite existing non-empty descriptions or original posted dates.
        - Never modify companies or company_enrichments tables.
        """
        active_config = config or get_automation_config()
        effective_lifecycle_dry_run = (
            active_config.lifecycle.dry_run
            if lifecycle_dry_run is None
            else lifecycle_dry_run
        )
        now = utcnow()
        run_id = uuid.uuid4()
        fk_batch_run_id = (
            batch_run_id
            if session.get(DiscoveryBatchRun, batch_run_id) is not None
            else None
        )

        run = JobDiscoveryRun(
            run_id=run_id,
            batch_run_id=batch_run_id,
            company_id=connector_result.company_id,
            source_provider=connector_result.provider,
            connector_name=connector_result.connector_name,
            source_scope=connector_result.source_scope,
            source_endpoint=connector_result.source_endpoint,
            discovery_status=connector_result.discovery_status.value,
            is_full_sync=connector_result.is_full_sync,
            pagination_complete=connector_result.pagination_complete,
            source_coverage=connector_result.source_coverage.value,
            sync_started_at=connector_result.sync_started_at,
            sync_completed_at=connector_result.sync_completed_at,
            raw_count=connector_result.fetched_count,
            normalized_count=len(unique_normalized_jobs),
            new_count=0,
            updated_count=0,
            duplicate_count=in_batch_duplicates,
            rejected_count=rejected_count,
            http_status=connector_result.http_status,
            error_message=connector_result.error_details,
            duration_ms=connector_result.duration_ms,
            dry_run=False,
        )
        session.add(run)
        session.flush()

        new_count = 0
        updated_count = 0
        duplicate_count = in_batch_duplicates
        seen_job_ids: set[uuid.UUID] = set()
        reopened_count = 0
        aging_count = 0
        stale_count = 0

        for norm in unique_normalized_jobs:
            existing = self._find_existing_job(session, norm)
            provenance_json = _serialized_provenance(norm)
            meta_json = _serialized_extraction_metadata(norm)
            loc_str = norm.normalized_location.formatted_location or norm.normalized_location.original_location
            src_updated = _extract_source_updated_at(norm)

            if existing is None:
                job_id = uuid.uuid4()
                initial_state, age_days, freshness, date_source = resolve_active_lifecycle_state(
                    posted_at=norm.published_at,
                    published_at=norm.published_at,
                    source_updated_at=src_updated,
                    first_seen_at=now,
                    last_seen_at=now,
                    just_reopened=False,
                    as_of=now,
                    freshness_policy=active_config.freshness,
                )
                job = Job(
                    id=job_id,
                    company_id=norm.company_id,
                    external_job_id=norm.external_job_id,
                    source_provider=norm.source_provider,
                    connector_name=norm.connector_name,
                    source_board_identifier=norm.source_board_identifier,
                    source_scope=norm.source_scope,
                    last_seen_run_id=run_id,
                    title=norm.normalized_title or norm.original_title,
                    original_job_title=norm.original_title,
                    description=norm.original_description,
                    description_text=norm.description_text,
                    department=norm.department,
                    team=norm.team,
                    category=norm.category,
                    canonical_role=norm.canonical_role or "Unknown",
                    role_family=norm.role_family or "Other Technical Roles",
                    role_specialization=list(norm.specializations),
                    role_classification_confidence=norm.db_role_classification_confidence,
                    role_classification_method=norm.role_classification_method,
                    employment_type=norm.employment_type.value,
                    experience_level=norm.experience_level.value,
                    min_experience_years=_to_decimal(norm.min_experience_years),
                    max_experience_years=_to_decimal(norm.max_experience_years),
                    location=norm.normalized_location.original_location,
                    normalized_location=loc_str,
                    country=norm.normalized_location.country,
                    workplace_type=norm.db_workplace_type,
                    remote_eligibility=norm.db_remote_eligibility,
                    job_url=norm.original_job_url,
                    application_url=norm.application_url,
                    source_url=norm.source_url,
                    published_at=norm.published_at,
                    posted_at=norm.published_at,
                    source_updated_at=src_updated,
                    application_deadline=norm.application_deadline,
                    first_seen_at=now,
                    last_seen_at=now,
                    last_checked_at=now,
                    last_verified_at=now,
                    updated_at=src_updated or norm.published_at or now,
                    status="OPEN",
                    lifecycle_state="OPEN" if effective_lifecycle_dry_run else initial_state,
                    is_active=True,
                    consecutive_missing_count=0,
                    status_changed_at=now,
                    lifecycle_changed_at=None if effective_lifecycle_dry_run else now,
                    raw_payload=dict(norm.raw_payload),
                    extraction_metadata=meta_json,
                    field_provenance=provenance_json,
                    content_hash=norm.content_hash,
                    canonical_url=norm.canonical_url,
                    deduplication_key=norm.deduplication_key,
                )
                try:
                    with session.begin_nested():
                        session.add(job)
                        session.flush()
                    seen_job_ids.add(job_id)
                    session.add(
                        JobStatusHistory(
                            history_id=uuid.uuid4(),
                            job_id=job_id,
                            run_id=run_id,
                            previous_status=None,
                            new_status="OPEN",
                            reason=f"Initial discovery via {norm.connector_name}",
                        )
                    )
                    if not effective_lifecycle_dry_run:
                        session.add(
                            JobLifecycleEvent(
                                event_id=uuid.uuid4(),
                                job_id=job_id,
                                batch_run_id=fk_batch_run_id,
                                run_id=run_id,
                                previous_state=None,
                                new_state=initial_state,
                                previous_status=None,
                                new_status="OPEN",
                                reason=f"Initial discovery via {norm.connector_name}",
                                evidence={"freshness": freshness, "age_days": age_days, "date_evidence": date_source},
                                dry_run=False,
                            )
                        )
                    if initial_state == "AGING":
                        aging_count += 1
                    elif initial_state == "STALE":
                        stale_count += 1
                    new_count += 1
                    continue
                except IntegrityError:
                    existing = self._find_existing_job(session, norm)
                    if existing is None:
                        raise

            assert existing is not None
            seen_job_ids.add(existing.id)
            did_update, did_reopen, did_aging, did_stale = self._apply_existing_job_update(
                session,
                existing,
                norm,
                run_id=run_id,
                fk_batch_run_id=fk_batch_run_id,
                now=now,
                config=active_config,
                lifecycle_dry_run=effective_lifecycle_dry_run,
            )
            if did_reopen:
                reopened_count += 1
            if did_aging:
                aging_count += 1
            if did_stale:
                stale_count += 1
            if did_update:
                updated_count += 1
            else:
                duplicate_count += 1

        lifecycle_svc = JobLifecycleService(config=active_config)
        reconcile_summary = lifecycle_svc.reconcile_after_company_discovery(
            session,
            connector_result=connector_result,
            seen_job_ids=seen_job_ids,
            batch_run_id=fk_batch_run_id,
            run_id=run_id,
            lifecycle_dry_run=lifecycle_dry_run,
            now=now,
        )

        if lifecycle_summary_out is not None:
            lifecycle_summary_out["aging"] = lifecycle_summary_out.get("aging", 0) + aging_count
            lifecycle_summary_out["stale"] = lifecycle_summary_out.get("stale", 0) + stale_count
            lifecycle_summary_out["reopened"] = lifecycle_summary_out.get("reopened", 0) + reopened_count
            lifecycle_summary_out["closed"] = (
                lifecycle_summary_out.get("closed", 0) + reconcile_summary.marked_closed
            )

        run.new_count = new_count
        run.updated_count = updated_count
        run.duplicate_count = duplicate_count
        return run_id, new_count, updated_count, duplicate_count

    def get_or_create_scheduler_control(
        self, session: Session, *, default_interval_minutes: int = 60
    ) -> SchedulerControlState:
        row = session.get(SchedulerControlState, "default")
        if row is None:
            row = SchedulerControlState(
                scheduler_name="default",
                status="STOPPED",
                is_paused=False,
                stop_requested=False,
                interval_minutes=default_interval_minutes,
                updated_at=utcnow(),
            )
            session.add(row)
            session.flush()
        return row

    def get_or_create_provider_state(
        self,
        session: Session,
        provider_name: str,
        *,
        enabled: bool = True,
        interval_minutes: int = 60,
    ) -> ProviderSchedulerState:
        row = session.get(ProviderSchedulerState, provider_name)
        if row is None:
            row = ProviderSchedulerState(
                provider_name=provider_name,
                enabled=enabled,
                interval_minutes=interval_minutes,
                updated_at=utcnow(),
            )
            session.add(row)
            session.flush()
        return row

    def get_discovery_stats(self, session: Session) -> dict[str, Any]:
        """Return read-only discovery run and job inventory statistics."""
        total_jobs = session.scalar(select(func.count()).select_from(Job)) or 0
        by_status = dict(
            session.execute(
                select(Job.status, func.count()).group_by(Job.status)
            ).all()
        )
        by_employment = dict(
            session.execute(
                select(Job.employment_type, func.count()).group_by(Job.employment_type)
            ).all()
        )
        by_role_family = dict(
            session.execute(
                select(Job.role_family, func.count()).group_by(Job.role_family)
            ).all()
        )
        by_provider = dict(
            session.execute(
                select(Job.source_provider, func.count()).group_by(Job.source_provider)
            ).all()
        )
        total_runs = session.scalar(select(func.count()).select_from(JobDiscoveryRun)) or 0
        runs_by_status = dict(
            session.execute(
                select(JobDiscoveryRun.discovery_status, func.count()).group_by(
                    JobDiscoveryRun.discovery_status
                )
            ).all()
        )
        by_lifecycle = dict(
            session.execute(
                select(Job.lifecycle_state, func.count()).group_by(Job.lifecycle_state)
            ).all()
        )
        total_batch_runs = session.scalar(select(func.count()).select_from(DiscoveryBatchRun)) or 0
        return {
            "total_jobs": total_jobs,
            "jobs_by_status": by_status,
            "jobs_by_lifecycle_state": by_lifecycle,
            "jobs_by_employment_type": by_employment,
            "jobs_by_role_family": by_role_family,
            "jobs_by_source_provider": by_provider,
            "total_discovery_runs": total_runs,
            "runs_by_status": runs_by_status,
            "total_batch_runs": total_batch_runs,
        }
