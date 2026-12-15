"""Async job discovery orchestration connecting ATS connectors to Checkpoint 3 normalization & safe DB persistence."""

from __future__ import annotations

import uuid
from typing import Any

import httpx
from sqlalchemy.orm import Session, sessionmaker

from intern_tracker.config import Settings, get_settings
from intern_tracker.connectors.registry import ConnectorRegistry, SUPPORTED_ATS_PROVIDERS
from intern_tracker.connectors.schemas import (
    CompanyDiscoverySummary,
    ConnectorDiscoveryResult,
    DiscoveryBatchReport,
    DiscoveryStatus,
)
from intern_tracker.db.models import Company, CompanyEnrichment
from intern_tracker.http import AsyncHttpClient
from intern_tracker.logging_config import get_logger
from intern_tracker.normalization import NormalizedJob, normalize_job
from intern_tracker.services.job_repository import JobDiscoveryRepository

logger = get_logger("job_discovery_service")


def _normalize_and_dedup_in_batch(
    connector_result: ConnectorDiscoveryResult,
) -> tuple[list[NormalizedJob], int, int]:
    """Pass raw jobs through Checkpoint 3 normalize_job() and deduplicate within the batch."""
    seen_dedup_keys: set[str] = set()
    seen_ext_ids: set[tuple[str, str]] = set()
    unique_jobs: list[NormalizedJob] = []
    in_batch_duplicates = 0
    rejected_count = 0

    for raw_job in connector_result.raw_jobs:
        try:
            normalized = normalize_job(raw_job.to_raw_job_input())
        except Exception as exc:  # pragma: no cover - defensive guard for malformed payloads
            rejected_count += 1
            logger.warning(
                "Rejected malformed raw job during normalization",
                extra={
                    "company_id": str(connector_result.company_id),
                    "external_job_id": raw_job.external_job_id,
                    "error": str(exc),
                },
            )
            continue

        ext_pair = (
            (normalized.source_provider, normalized.external_job_id)
            if normalized.external_job_id
            else None
        )
        if normalized.deduplication_key in seen_dedup_keys or (
            ext_pair is not None and ext_pair in seen_ext_ids
        ):
            in_batch_duplicates += 1
            continue

        seen_dedup_keys.add(normalized.deduplication_key)
        if ext_pair is not None:
            seen_ext_ids.add(ext_pair)
        unique_jobs.append(normalized)

    return unique_jobs, in_batch_duplicates, rejected_count


class JobDiscoveryService:
    """Orchestrates verified ATS discovery -> normalization -> deduplication -> optional persistence."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        settings: Settings | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        registry: ConnectorRegistry | None = None,
    ) -> None:
        self.session_factory = session_factory
        self.settings = settings or get_settings()
        self.transport = transport
        self.registry = registry or ConnectorRegistry(settings=self.settings)
        self.repo = JobDiscoveryRepository()

    async def _discover_resolved_pair(
        self,
        company: Company,
        enrichment: CompanyEnrichment | None,
        client: AsyncHttpClient,
        *,
        batch_run_id: uuid.UUID,
        dry_run: bool,
        persist: bool,
        require_verified: bool,
    ) -> CompanyDiscoverySummary:
        target, connector, pre_failure = self.registry.resolve_company_target(
            company, enrichment, require_verified=require_verified
        )
        if pre_failure is not None:
            connector_result = pre_failure
        else:
            assert connector is not None
            connector_result = await connector.fetch_jobs(target, client)

        unique_normalized, in_batch_dups, rejected = _normalize_and_dedup_in_batch(
            connector_result
        )

        should_persist = bool(persist and not dry_run)
        run_id: uuid.UUID | None = None
        new_count = 0
        updated_count = 0
        duplicate_count = in_batch_dups

        if should_persist:
            with self.session_factory() as session:
                run_id, new_count, updated_count, duplicate_count = (
                    self.repo.persist_discovery_result(
                        session,
                        batch_run_id=batch_run_id,
                        connector_result=connector_result,
                        unique_normalized_jobs=unique_normalized,
                        in_batch_duplicates=in_batch_dups,
                        rejected_count=rejected,
                    )
                )
                session.commit()
        else:
            new_count = len(unique_normalized)

        return CompanyDiscoverySummary(
            run_id=run_id,
            company_id=connector_result.company_id,
            company_name=connector_result.company_name,
            provider=connector_result.provider,
            connector_name=connector_result.connector_name,
            board_identifier=connector_result.board_identifier,
            source_scope=connector_result.source_scope,
            source_endpoint=connector_result.source_endpoint,
            discovery_status=connector_result.discovery_status,
            is_full_sync=connector_result.is_full_sync,
            pagination_complete=connector_result.pagination_complete,
            source_coverage=connector_result.source_coverage,
            raw_count=connector_result.fetched_count,
            normalized_count=len(unique_normalized),
            new_count=new_count,
            updated_count=updated_count,
            duplicate_count=duplicate_count,
            rejected_count=rejected,
            http_status=connector_result.http_status,
            error_details=connector_result.error_details,
            duration_ms=connector_result.duration_ms,
            persisted=should_persist,
            dry_run=not should_persist,
            normalized_preview=unique_normalized[:10] if not should_persist else [],
        )

    async def discover_company(
        self,
        company_identifier: str | uuid.UUID,
        *,
        dry_run: bool = True,
        persist: bool = False,
        require_verified: bool = True,
    ) -> CompanyDiscoverySummary:
        """Discover jobs for a single company by UUID or exact company name."""
        with self.session_factory() as session:
            pair = self.repo.find_company_with_enrichment(session, company_identifier)
            if pair is None:
                raise ValueError(f"Company not found: {company_identifier}")
            company, enrichment = pair

        batch_run_id = uuid.uuid4()
        async with AsyncHttpClient(settings=self.settings, transport=self.transport) as client:
            return await self._discover_resolved_pair(
                company,
                enrichment,
                client,
                batch_run_id=batch_run_id,
                dry_run=dry_run,
                persist=persist,
                require_verified=require_verified,
            )

    async def discover_batch(
        self,
        *,
        providers: list[str] | None = None,
        limit: int | None = None,
        dry_run: bool = True,
        persist: bool = False,
        only_verified: bool = True,
    ) -> DiscoveryBatchReport:
        """Discover jobs for verified companies matching supported ATS providers."""
        target_providers = providers if providers is not None else sorted(SUPPORTED_ATS_PROVIDERS)
        with self.session_factory() as session:
            pairs = self.repo.select_target_companies(
                session,
                providers=target_providers,
                limit=limit,
                only_verified=only_verified,
            )

        batch_run_id = uuid.uuid4()
        results: list[CompanyDiscoverySummary] = []
        async with AsyncHttpClient(settings=self.settings, transport=self.transport) as client:
            for company, enrichment in pairs:
                summary = await self._discover_resolved_pair(
                    company,
                    enrichment,
                    client,
                    batch_run_id=batch_run_id,
                    dry_run=dry_run,
                    persist=persist,
                    require_verified=only_verified,
                )
                results.append(summary)

        effective_persist = bool(persist and not dry_run)
        return DiscoveryBatchReport(
            batch_run_id=batch_run_id,
            dry_run=not effective_persist,
            persisted=effective_persist,
            companies_targeted=len(results),
            companies_succeeded=sum(
                1 for r in results if r.discovery_status == DiscoveryStatus.SUCCESS
            ),
            companies_empty=sum(
                1 for r in results if r.discovery_status == DiscoveryStatus.EMPTY_SUCCESS
            ),
            companies_partial=sum(
                1 for r in results if r.discovery_status == DiscoveryStatus.PARTIAL
            ),
            companies_failed=sum(
                1 for r in results if r.discovery_status == DiscoveryStatus.FAILED
            ),
            companies_blocked=sum(
                1 for r in results if r.discovery_status == DiscoveryStatus.BLOCKED
            ),
            companies_unsupported=sum(
                1 for r in results if r.discovery_status == DiscoveryStatus.UNSUPPORTED
            ),
            total_raw=sum(r.raw_count for r in results),
            total_normalized=sum(r.normalized_count for r in results),
            total_new=sum(r.new_count for r in results),
            total_updated=sum(r.updated_count for r in results),
            total_duplicates=sum(r.duplicate_count for r in results),
            total_rejected=sum(r.rejected_count for r in results),
            results=results,
        )

    def get_stats(self) -> dict[str, Any]:
        """Return read-only job and discovery-run statistics from the database."""
        with self.session_factory() as session:
            return self.repo.get_discovery_stats(session)
