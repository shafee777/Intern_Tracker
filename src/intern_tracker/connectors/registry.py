"""Connector registry & verified company-to-board mapping without identifier fabrication."""

from __future__ import annotations

import re
from typing import Iterable
from urllib.parse import urlparse

from sqlalchemy import inspect

from intern_tracker.config import Settings
from intern_tracker.connectors.ashby import AshbyConnector
from intern_tracker.connectors.base import JobBoardConnector, build_non_fetch_result
from intern_tracker.connectors.greenhouse import GreenhouseConnector
from intern_tracker.connectors.lever import LeverConnector
from intern_tracker.connectors.oracle_cloud import OracleCloudConnector
from intern_tracker.connectors.schemas import (
    CompanyBoardTarget,
    ConnectorDiscoveryResult,
    DiscoveryStatus,
)
from intern_tracker.connectors.smartrecruiters import SmartRecruitersConnector
from intern_tracker.connectors.workable import WorkableConnector
from intern_tracker.connectors.workday import WorkdayConnector
from intern_tracker.db.models import Company, CompanyEnrichment, EnrichmentFieldEvidence

SUPPORTED_ATS_PROVIDERS = {
    "Greenhouse",
    "Lever",
    "Ashby",
    "SmartRecruiters",
    "Oracle",
    "Workday",
    "Workable",
}
VERIFIED_ENRICHMENT_STATUSES = {"VERIFIED", "PARTIALLY_VERIFIED"}

_WORKDAY_URL_RX = re.compile(
    r"https?://([a-z0-9.-]+\.myworkdayjobs\.com)(?:/wday/cxs/([^/]+)/([^/?#]+)|/(?:[a-z]{2}-[a-z]{2}/)?([^/?#]+))",
    re.IGNORECASE,
)
_ORACLE_SITE_URL_RX = re.compile(
    r"https?://([a-z0-9.-]+\.oraclecloud\.com)/hcmUI/CandidateExperience/(?:[a-z]{2}(?:-[a-z]{2})?/)?sites/([^/?#]+)",
    re.IGNORECASE,
)


def _safe_company_evidences(company: Company) -> list[EnrichmentFieldEvidence]:
    try:
        state = inspect(company)
        if "evidences" in state.unloaded:
            return []
        return list(company.evidences or [])
    except Exception:
        return []


def _collect_candidate_urls(company: Company, enrichment: CompanyEnrichment | None) -> list[str]:
    urls: list[str] = []
    for cand in (
        company.careers_url,
        enrichment.discovered_careers_url if enrichment is not None else None,
    ):
        if isinstance(cand, str) and cand.strip():
            urls.append(cand.strip())
    for ev in _safe_company_evidences(company):
        if ev.field_name not in {"ats_provider", "ats_identifier", "careers_url"}:
            continue
        if isinstance(ev.source_url, str) and ev.source_url.strip():
            urls.append(ev.source_url.strip())
        if isinstance(ev.observed_value, str) and "http" in ev.observed_value.lower():
            urls.append(ev.observed_value.strip())
    return urls


def _extract_workday_coords(urls: Iterable[str], existing_tenant: str | None) -> tuple[str | None, str | None, str | None]:
    for raw in urls:
        if m := _WORKDAY_URL_RX.search(raw):
            host = m.group(1).lower()
            if m.group(2) and m.group(3):
                return host, m.group(2), m.group(3)
            site = m.group(4)
            tenant = existing_tenant or host.split(".")[0]
            if site and site.lower() not in {"wday", "en-us"}:
                return host, tenant, site
    return None, existing_tenant, None


def _extract_oracle_coords(urls: Iterable[str], existing_id: str | None) -> tuple[str | None, str | None]:
    for raw in urls:
        if m := _ORACLE_SITE_URL_RX.search(raw):
            return m.group(1).lower(), m.group(2)
    # Fallback: check if a stored careers_url is a bare *.oraclecloud.com host and existing_id is site
    for raw in urls:
        host = (urlparse(raw).netloc or "").lower()
        if host.endswith(".oraclecloud.com") and existing_id and "." not in existing_id:
            return host, existing_id
    return None, None


class ConnectorRegistry:
    """Resolves verified company records across supported ATS providers without identifier fabrication."""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        greenhouse_connector: GreenhouseConnector | None = None,
        lever_connector: LeverConnector | None = None,
        ashby_connector: AshbyConnector | None = None,
        smartrecruiters_connector: SmartRecruitersConnector | None = None,
        oracle_connector: OracleCloudConnector | None = None,
        workday_connector: WorkdayConnector | None = None,
        workable_connector: WorkableConnector | None = None,
    ) -> None:
        max_pages = settings.connector_max_pages if settings is not None else 10
        max_jobs = settings.connector_max_jobs_per_company if settings is not None else 250
        self._connectors: dict[str, JobBoardConnector] = {
            "Greenhouse": greenhouse_connector or GreenhouseConnector(),
            "Lever": lever_connector or LeverConnector(),
            "Ashby": ashby_connector or AshbyConnector(max_jobs=max_jobs),
            "SmartRecruiters": smartrecruiters_connector
            or SmartRecruitersConnector(max_pages=max_pages, max_jobs=max_jobs),
            "Oracle": oracle_connector or OracleCloudConnector(max_pages=max_pages, max_jobs=max_jobs),
            "Workday": workday_connector
            or WorkdayConnector(max_pages=max_pages, max_jobs=min(max_jobs, 200)),
            "Workable": workable_connector or WorkableConnector(max_pages=max_pages, max_jobs=max_jobs),
        }

    def get_connector(self, ats_provider: str | None) -> JobBoardConnector | None:
        provider = (ats_provider or "").strip()
        return self._connectors.get(provider)

    def resolve_company_target(
        self,
        company: Company,
        enrichment: CompanyEnrichment | None,
        *,
        require_verified: bool = True,
        india_first: bool = True,
    ) -> tuple[CompanyBoardTarget, JobBoardConnector | None, ConnectorDiscoveryResult | None]:
        """Resolve a Company record to a verified target & connector without fabricating identifiers."""
        raw_provider = (company.ats_provider or "").strip() or "Unknown"
        detected_label = (enrichment.detected_ats_label or "").strip() if enrichment is not None else ""
        effective_provider = (
            "Workable"
            if raw_provider == "Other" and detected_label.lower() == "workable"
            else raw_provider
        )

        board_id = (company.ats_identifier or "").strip() or None
        enr_status = enrichment.enrichment_status if enrichment is not None else "PENDING"

        candidate_urls = _collect_candidate_urls(company, enrichment)
        board_host: str | None = None
        board_site: str | None = None

        if effective_provider == "Workday":
            board_host, resolved_tenant, board_site = _extract_workday_coords(candidate_urls, board_id)
            board_id = resolved_tenant or board_id
        elif effective_provider == "Oracle":
            board_host, board_site = _extract_oracle_coords(candidate_urls, board_id)

        source_scope = (
            f"{effective_provider.lower()}:{board_id}"
            if board_id
            else f"{effective_provider.lower()}:missing"
        )

        target = CompanyBoardTarget(
            company_id=company.company_id,
            company_name=company.company_name,
            ats_provider=effective_provider,
            ats_identifier=board_id,
            source_scope=source_scope,
            enrichment_status=enr_status,
            careers_url=company.careers_url,
            board_host=board_host,
            board_site=board_site,
            detected_ats_label=detected_label or None,
            india_first=india_first,
        )

        if effective_provider == "iCIMS":
            return (
                target,
                None,
                build_non_fetch_result(
                    target,
                    connector_name="unsupported_icims_blocked",
                    status=DiscoveryStatus.UNSUPPORTED,
                    error_details=(
                        f"ATS provider 'iCIMS' for '{company.company_name}' is UNSUPPORTED/BLOCKED: "
                        "native *.icims.com and Jibe frontends enforce HTTP 405 / anti-bot CAPTCHA/Cloudflare protection; "
                        "refusing bypass."
                    ),
                ),
            )

        connector = self.get_connector(effective_provider)
        if connector is None:
            return (
                target,
                None,
                build_non_fetch_result(
                    target,
                    connector_name=f"unsupported_{effective_provider.lower().replace(' ', '_')}",
                    status=DiscoveryStatus.UNSUPPORTED,
                    error_details=(
                        f"ATS provider '{effective_provider}' for '{company.company_name}' has no "
                        "implemented public connector."
                    ),
                ),
            )

        if not board_id:
            return (
                target,
                connector,
                build_non_fetch_result(
                    target,
                    connector_name=connector.connector_name,
                    status=DiscoveryStatus.FAILED,
                    error_details=(
                        f"Missing verified ats_identifier for {effective_provider} company "
                        f"'{company.company_name}'; refusing to infer slug from company name."
                    ),
                ),
            )

        if effective_provider == "Workday" and (not board_host or not board_site):
            return (
                target,
                connector,
                build_non_fetch_result(
                    target,
                    connector_name=connector.connector_name,
                    status=DiscoveryStatus.UNSUPPORTED,
                    error_details=(
                        f"Workday company '{company.company_name}' lacks verified *.myworkdayjobs.com "
                        "host/site coordinates in stored evidence; refusing to guess site ID."
                    ),
                ),
            )

        if effective_provider == "Oracle" and (not board_host or not board_site):
            return (
                target,
                connector,
                build_non_fetch_result(
                    target,
                    connector_name=connector.connector_name,
                    status=DiscoveryStatus.UNSUPPORTED,
                    error_details=(
                        f"Oracle company '{company.company_name}' uses a vanity careers domain without "
                        "captured *.oraclecloud.com CandidateExperience host/site; refusing to guess endpoint."
                    ),
                ),
            )

        if require_verified and enr_status not in VERIFIED_ENRICHMENT_STATUSES:
            return (
                target,
                connector,
                build_non_fetch_result(
                    target,
                    connector_name=connector.connector_name,
                    status=DiscoveryStatus.FAILED,
                    error_details=(
                        f"Company '{company.company_name}' has {effective_provider} identifier '{board_id}' "
                        f"but enrichment_status is '{enr_status}' (verified enrichment required)."
                    ),
                ),
            )

        return target, connector, None
