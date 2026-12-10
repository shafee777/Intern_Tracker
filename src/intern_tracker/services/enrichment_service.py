"""Async enrichment orchestrator coordinating discovery, detection, research, and DB updates."""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any

import httpx
from sqlalchemy.orm import Session, sessionmaker

from intern_tracker.config import Settings, get_settings
from intern_tracker.db.models import Company
from intern_tracker.http import AsyncHttpClient, OptionalPlaywrightAdapter
from intern_tracker.logging_config import get_logger
from intern_tracker.schemas.enrichment import (
    ATSDetectionResult,
    CareersDiscoveryResult,
    CompanyEnrichmentBundle,
    ContactDiscoveryResult,
    EnrichmentStats,
    EnrichmentStatus,
    ResearchEnrichmentResult,
)
from intern_tracker.services.ats_detection import ATSDetectionService
from intern_tracker.services.audit_diagnostics import (
    start_http_trace,
    stop_http_trace,
    summarize_diagnostics,
)
from intern_tracker.services.careers_discovery import CareersDiscoveryService
from intern_tracker.services.company_research import CompanyResearchService
from intern_tracker.services.contact_discovery import ContactDiscoveryService
from intern_tracker.services.db_updater import EnrichmentRepository

logger = get_logger("enrichment_service")


def _determine_status(
    careers: CareersDiscoveryResult,
    ats: ATSDetectionResult,
) -> tuple[EnrichmentStatus, str | None, str | None]:
    if careers.blocked_reason and not careers.verified:
        if careers.needs_manual_review or "Anti-bot" in careers.blocked_reason or "Access restricted" in careers.blocked_reason:
            return EnrichmentStatus.NEEDS_MANUAL_REVIEW, None, careers.blocked_reason
        return EnrichmentStatus.FAILED, careers.blocked_reason, None

    has_verified_ats_evidence = any(
        ev.verification_status.value == "VERIFIED" for ev in ats.evidence
    )
    if careers.verified and ats.ats_provider != "Unknown" and (
        ats.endpoint_verified or has_verified_ats_evidence
    ):
        return EnrichmentStatus.VERIFIED, None, None

    if careers.verified:
        reason = ats.notes if (ats.needs_manual_review or not has_verified_ats_evidence) else None
        return EnrichmentStatus.PARTIALLY_VERIFIED, None, reason

    return (
        EnrichmentStatus.NEEDS_MANUAL_REVIEW,
        None,
        careers.blocked_reason or "Verification incomplete",
    )


class CompanyEnrichmentService:
    """Orchestrates incremental verification & enrichment for companies."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        settings: Settings | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        browser_adapter: OptionalPlaywrightAdapter | None = None,
    ) -> None:
        self.session_factory = session_factory
        self.settings = settings or get_settings()
        self.transport = transport
        self.browser_adapter = browser_adapter
        self.repo = EnrichmentRepository()

    async def enrich_company_record(
        self,
        company_id: uuid.UUID,
        *,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Enrich a single company by UUID."""
        return (await self.enrich_companies(company_ids=[company_id], dry_run=dry_run))[0]

    async def enrich_companies(
        self,
        *,
        statuses: list[str] | None = None,
        priority: str | None = None,
        limit: int | None = None,
        company_ids: list[uuid.UUID] | None = None,
        dry_run: bool = False,
    ) -> list[dict[str, Any]]:
        """Select companies by filter and run async verification/enrichment."""
        with self.session_factory() as session:
            targets = self.repo.select_companies(
                session,
                statuses=statuses,
                priority=priority,
                limit=limit,
                company_ids=company_ids,
            )
            target_snapshots = [
                (c.company_id, c.company_name, c.website) for c in targets
            ]

        if not target_snapshots:
            return []

        run_id = uuid.uuid4()
        results: list[dict[str, Any]] = []
        sem = asyncio.Semaphore(self.settings.global_concurrency)

        async with AsyncHttpClient(settings=self.settings, transport=self.transport) as http:
            careers_svc = CareersDiscoveryService(
                http, settings=self.settings, browser_adapter=self.browser_adapter
            )
            ats_svc = ATSDetectionService(http)
            research_svc = CompanyResearchService(http)
            contact_svc = ContactDiscoveryService(http)

            async def _process_one(cid: uuid.UUID, cname: str, website: str | None) -> dict[str, Any]:
                async with sem:
                    start = time.monotonic()
                    with self.session_factory() as session:
                        company = self.repo.get_company(session, cid)
                        if company is None:
                            return {"company_id": str(cid), "status": "NOT_FOUND"}
                        prev_status = self.repo.mark_in_progress(session, company, dry_run=dry_run)

                    trace_token = start_http_trace()
                    try:
                        careers = await careers_svc.discover(cname, website)
                        ats = await ats_svc.detect(careers.careers_url, careers.html_content)
                        research = await research_svc.enrich(website, careers, ats)
                        contacts = await contact_svc.discover(
                            website, careers.careers_url, careers.html_content
                        )
                        status, err_msg, manual_reason = _determine_status(careers, ats)
                    except Exception as exc:  # noqa: BLE001
                        logger.exception(
                            "Unexpected error enriching company",
                            extra={"company_id": str(cid), "company_name": cname},
                        )
                        careers = CareersDiscoveryResult(verified=False, blocked_reason=str(exc))
                        ats = ATSDetectionResult()
                        research = ResearchEnrichmentResult()
                        contacts = ContactDiscoveryResult()
                        status = EnrichmentStatus.FAILED
                        err_msg = f"{type(exc).__name__}: {exc}"
                        manual_reason = None
                    finally:
                        trace_events = stop_http_trace(trace_token)

                    duration_ms = int((time.monotonic() - start) * 1000)
                    bundle = CompanyEnrichmentBundle(
                        company_id=cid,
                        company_name=cname,
                        status=status,
                        careers=careers,
                        ats=ats,
                        research=research,
                        contacts=contacts,
                        error_message=err_msg,
                        needs_manual_review_reason=manual_reason,
                        duration_ms=duration_ms,
                    )
                    diagnostics = summarize_diagnostics(trace_events, bundle)

                    with self.session_factory() as session:
                        company = self.repo.get_company(session, cid)
                        assert company is not None
                        outcome = self.repo.apply_bundle(
                            session,
                            company,
                            bundle,
                            run_id=run_id,
                            previous_status=prev_status,
                            dry_run=dry_run,
                            diagnostics=diagnostics,
                        )
                        logger.info(
                            "Company enrichment finished",
                            extra={
                                "company_id": outcome["company_id"],
                                "company_name": outcome["company_name"],
                                "status": outcome["status"],
                                "fields_updated": outcome["fields_updated"],
                                "proposed_ats_provider": outcome["proposed_values"]["ats_provider"],
                                "proposed_careers_url": outcome["proposed_values"]["careers_url"],
                                "evidence_count": outcome["evidence_count"],
                                "dry_run": outcome["dry_run"],
                            },
                        )
                        return outcome

            results = await asyncio.gather(
                *(_process_one(cid, cname, website) for cid, cname, website in target_snapshots)
            )

        return list(results)

    def get_stats(self) -> EnrichmentStats:
        with self.session_factory() as session:
            return self.repo.get_stats(session)
