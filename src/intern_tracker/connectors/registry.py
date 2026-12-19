"""Connector registry & verified company-to-board mapping without identifier fabrication."""

from __future__ import annotations

import re
from typing import Iterable
from urllib.parse import urlparse

from sqlalchemy import inspect

from intern_tracker.config import Settings
from intern_tracker.connectors.amazon_jobs import AmazonJobsConnector
from intern_tracker.connectors.apple_jobs import AppleJobsConnector
from intern_tracker.connectors.ashby import AshbyConnector
from intern_tracker.connectors.atlassian import AtlassianConnector
from intern_tracker.connectors.avature import AvatureConnector
from intern_tracker.connectors.base import JobBoardConnector, build_non_fetch_result
from intern_tracker.connectors.brassring import BrassRingConnector
from intern_tracker.connectors.deshaw import DEShawConnector
from intern_tracker.connectors.eightfold import EightfoldConnector
from intern_tracker.connectors.freshteam import FreshteamConnector
from intern_tracker.connectors.goldman import GoldmanSachsConnector
from intern_tracker.connectors.google_careers import GoogleCareersConnector
from intern_tracker.connectors.greenhouse import GreenhouseConnector
from intern_tracker.connectors.jazzhr import JazzHRConnector
from intern_tracker.connectors.jsonld_connector import JsonLdCareersConnector
from intern_tracker.connectors.keka import KekaConnector
from intern_tracker.connectors.kula import KulaConnector
from intern_tracker.connectors.lever import LeverConnector
from intern_tracker.connectors.mynexthire import MyNextHireConnector
from intern_tracker.connectors.oracle_cloud import OracleCloudConnector
from intern_tracker.connectors.phenom import PhenomConnector
from intern_tracker.connectors.pyjamahr import PyjamaHRConnector
from intern_tracker.connectors.radancy import RadancyConnector
from intern_tracker.connectors.reczee import ReczeeConnector
from intern_tracker.connectors.sapsf import SAPSuccessFactorsConnector
from intern_tracker.connectors.schemas import (
    CompanyBoardTarget,
    ConnectorDiscoveryResult,
    DiscoveryStatus,
)
from intern_tracker.connectors.smartrecruiters import SmartRecruitersConnector
from intern_tracker.connectors.trakstar import TrakstarConnector
from intern_tracker.connectors.ukg_pro import UKGProConnector
from intern_tracker.connectors.upstox_careers import UpstoxCareersConnector
from intern_tracker.connectors.workable import WorkableConnector
from intern_tracker.connectors.workday import WorkdayConnector
from intern_tracker.connectors.zoho_recruit import ZohoRecruitConnector
from intern_tracker.db.models import Company, CompanyEnrichment, EnrichmentFieldEvidence

SUPPORTED_ATS_PROVIDERS = {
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
_ORACLE_VANITY_SITE_URL_RX = re.compile(
    r"https?://([a-z0-9.-]+)/hcmUI/CandidateExperience/(?:[a-z]{2}(?:-[a-z]{2})?/)?sites/([^/?#]+)",
    re.IGNORECASE,
)
_EIGHTFOLD_URL_RX = re.compile(
    r"https?://([a-z0-9.-]+)/careers\?[^\s#]*\bdomain=([a-z0-9.-]+)",
    re.IGNORECASE,
)
_KEKA_HOST_RX = re.compile(
    r"https?://([a-z0-9.-]+\.keka\.com)\b",
    re.IGNORECASE,
)
_KULA_URL_RX = re.compile(
    r"https?://(careers\.kula\.ai)/([a-z0-9._-]+)",
    re.IGNORECASE,
)
_ZOHO_RECRUIT_URL_RX = re.compile(
    r"https?://([a-z0-9.-]+\.zohorecruit\.(?:in|com)|career\.qure\.ai|career\.quadeye\.com)/jobs(?:/([^/?#]+))?",
    re.IGNORECASE,
)
_PYJAMAHR_URL_RX = re.compile(
    r"https?://(jobs\.pyjamahr\.com)/([a-z0-9._-]+)",
    re.IGNORECASE,
)
_FRESHTEAM_URL_RX = re.compile(
    r"https?://([a-z0-9.-]+\.freshteam\.com)\b",
    re.IGNORECASE,
)
_PHENOM_URL_RX = re.compile(
    r"https?://((?:careers|talent)\.[a-z0-9.-]+|www\.jobs-ups\.com|www\.virtusa\.com)((?:/careers/job-search)?/(?:[a-z]{2}/[a-z]{2}|global/[a-z]{2}|imea/[a-z]{2}))",
    re.IGNORECASE,
)
_SAPSF_RMK_HOST_RX = re.compile(
    r"https?://(jobs\.adidas-group\.com|jobs\.chargebee\.com)\b",
    re.IGNORECASE,
)
_MYNEXTHIRE_URL_RX = re.compile(
    r"https?://([a-z0-9.-]+\.mynexthire\.com)\b",
    re.IGNORECASE,
)
_RADANCY_URL_RX = re.compile(
    r"https?://(jobs\.intuit\.com|careers\.synopsys\.com)/search-jobs/(?:[^/]+/)*(\d+)/"
    r"|https?://(jobs\.paloaltonetworks\.com)(/en/search-jobs)",
    re.IGNORECASE,
)
_AVATURE_URL_RX = re.compile(
    r"https?://(bloomberg\.avature\.net|jobs\.siemens\.com)(/(?:careers|en_US/externaljobs))",
    re.IGNORECASE,
)
_UKG_PRO_URL_RX = re.compile(
    r"https?://([a-z0-9.-]+\.ultipro\.com)/([^/]+)/JobBoard/([0-9a-f-]+)",
    re.IGNORECASE,
)
_RECZEE_URL_RX = re.compile(
    r"https?://(?:(jobs\.reczee\.com)/([a-z0-9._-]+)|(app\.reczee\.com)/talenthub/([a-z0-9._-]+))",
    re.IGNORECASE,
)
_TRAKSTAR_URL_RX = re.compile(
    r"https?://([a-z0-9.-]+\.hire\.trakstar\.com)\b",
    re.IGNORECASE,
)
_JAZZHR_URL_RX = re.compile(
    r"https?://([a-z0-9.-]+\.applytojob\.com)\b",
    re.IGNORECASE,
)
_BRASSRING_URL_RX = re.compile(
    r"https?://([a-z0-9.-]+)/TGnewUI/Search/Home/Home[^\"#\s]*[?&]partnerid=(\d+)[^\"#\s]*[?&]siteid=(\d+)",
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
    for raw in urls:
        if m := _ORACLE_VANITY_SITE_URL_RX.search(raw):
            return m.group(1).lower(), m.group(2)
    # Fallback: check if a stored careers_url is a bare *.oraclecloud.com host and existing_id is site
    for raw in urls:
        host = (urlparse(raw).netloc or "").lower()
        if host.endswith(".oraclecloud.com") and existing_id and "." not in existing_id:
            return host, existing_id
    return None, None


def _extract_eightfold_coords(urls: Iterable[str]) -> tuple[str | None, str | None]:
    for raw in urls:
        if m := _EIGHTFOLD_URL_RX.search(raw):
            return m.group(1).lower(), m.group(2).lower()
    return None, None


def _extract_keka_host(urls: Iterable[str]) -> str | None:
    for raw in urls:
        if m := _KEKA_HOST_RX.search(raw):
            return m.group(1).lower()
    return None


def _extract_kula_coords(urls: Iterable[str]) -> tuple[str | None, str | None]:
    for raw in urls:
        if m := _KULA_URL_RX.search(raw):
            return m.group(1).lower(), m.group(2)
    return None, None


def _extract_zoho_coords(urls: Iterable[str]) -> tuple[str | None, str | None]:
    for raw in urls:
        if m := _ZOHO_RECRUIT_URL_RX.search(raw):
            host = m.group(1).lower()
            pagename = (m.group(2) or "Careers").strip()
            return host, pagename
    return None, None


def _extract_pyjamahr_coords(urls: Iterable[str]) -> tuple[str | None, str | None]:
    for raw in urls:
        if m := _PYJAMAHR_URL_RX.search(raw):
            return m.group(1).lower(), m.group(2)
    return None, None


def _extract_freshteam_host(urls: Iterable[str]) -> str | None:
    for raw in urls:
        if m := _FRESHTEAM_URL_RX.search(raw):
            return m.group(1).lower()
    return None


def _extract_phenom_coords(urls: Iterable[str]) -> tuple[str | None, str | None]:
    for raw in urls:
        if m := _PHENOM_URL_RX.search(raw):
            return m.group(1).lower(), m.group(2)
    return None, None


def _extract_sapsf_rmk_host(urls: Iterable[str]) -> str | None:
    for raw in urls:
        if m := _SAPSF_RMK_HOST_RX.search(raw):
            return m.group(1).lower()
    return None


def _extract_mynexthire_host(urls: Iterable[str]) -> str | None:
    for raw in urls:
        if m := _MYNEXTHIRE_URL_RX.search(raw):
            return m.group(1).lower()
    return None


def _extract_radancy_coords(urls: Iterable[str]) -> tuple[str | None, str | None]:
    for raw in urls:
        if m := _RADANCY_URL_RX.search(raw):
            if m.group(1) and m.group(2):
                return m.group(1).lower(), m.group(2)
            if m.group(3) and m.group(4):
                return m.group(3).lower(), f"{m.group(4)}|1|Section 29 - Search Results"
    return None, None


def _extract_avature_coords(urls: Iterable[str]) -> tuple[str | None, str | None]:
    for raw in urls:
        if m := _AVATURE_URL_RX.search(raw):
            return m.group(1).lower(), m.group(2)
    return None, None


def _extract_ukg_coords(urls: Iterable[str]) -> tuple[str | None, str | None, str | None]:
    for raw in urls:
        if m := _UKG_PRO_URL_RX.search(raw):
            return m.group(1).lower(), m.group(2), m.group(3)
    return None, None, None


def _extract_reczee_coords(urls: Iterable[str]) -> tuple[str | None, str | None]:
    for raw in urls:
        if m := _RECZEE_URL_RX.search(raw):
            if m.group(1) and m.group(2):
                return m.group(1).lower(), m.group(2)
            if m.group(3) and m.group(4):
                return m.group(3).lower(), m.group(4)
    return None, None


def _extract_trakstar_host(urls: Iterable[str]) -> str | None:
    for raw in urls:
        if m := _TRAKSTAR_URL_RX.search(raw):
            return m.group(1).lower()
    return None


def _extract_jazzhr_host(urls: Iterable[str]) -> str | None:
    for raw in urls:
        if m := _JAZZHR_URL_RX.search(raw):
            return m.group(1).lower()
    return None


def _extract_brassring_coords(urls: Iterable[str]) -> tuple[str | None, str | None, str | None]:
    for raw in urls:
        if m := _BRASSRING_URL_RX.search(raw):
            return m.group(1).lower(), m.group(2), m.group(3)
    return None, None, None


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
        eightfold_connector: EightfoldConnector | None = None,
        keka_connector: KekaConnector | None = None,
        kula_connector: KulaConnector | None = None,
        zoho_recruit_connector: ZohoRecruitConnector | None = None,
        pyjamahr_connector: PyjamaHRConnector | None = None,
        amazon_connector: AmazonJobsConnector | None = None,
        google_connector: GoogleCareersConnector | None = None,
        deshaw_connector: DEShawConnector | None = None,
        apple_connector: AppleJobsConnector | None = None,
        freshteam_connector: FreshteamConnector | None = None,
        phenom_connector: PhenomConnector | None = None,
        sapsf_connector: SAPSuccessFactorsConnector | None = None,
        mynexthire_connector: MyNextHireConnector | None = None,
        radancy_connector: RadancyConnector | None = None,
        avature_connector: AvatureConnector | None = None,
        ukg_pro_connector: UKGProConnector | None = None,
        reczee_connector: ReczeeConnector | None = None,
        trakstar_connector: TrakstarConnector | None = None,
        jazzhr_connector: JazzHRConnector | None = None,
        brassring_connector: BrassRingConnector | None = None,
        upstox_connector: UpstoxCareersConnector | None = None,
        goldman_connector: GoldmanSachsConnector | None = None,
        atlassian_connector: AtlassianConnector | None = None,
        jsonld_connector: JsonLdCareersConnector | None = None,
    ) -> None:
        max_pages = settings.connector_max_pages if settings is not None else 80
        max_jobs = settings.connector_max_jobs_per_company if settings is not None else 2000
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
            "Eightfold": eightfold_connector
            or EightfoldConnector(max_pages=max(max_pages, 30), max_jobs=max_jobs),
            "Keka": keka_connector or KekaConnector(max_jobs=max_jobs),
            "Kula": kula_connector or KulaConnector(max_jobs=max_jobs),
            "Zoho Recruit": zoho_recruit_connector or ZohoRecruitConnector(max_jobs=max_jobs),
            "PyjamaHR": pyjamahr_connector or PyjamaHRConnector(max_pages=max_pages, max_jobs=max_jobs),
            "Amazon": amazon_connector or AmazonJobsConnector(max_pages=25, max_jobs=2500),
            "Google": google_connector or GoogleCareersConnector(max_pages=20, max_jobs=500),
            "D. E. Shaw": deshaw_connector or DEShawConnector(max_jobs=max_jobs),
            "Apple": apple_connector or AppleJobsConnector(max_pages=20, max_jobs=500),
            "Freshteam": freshteam_connector or FreshteamConnector(max_jobs=max_jobs),
            "Phenom": phenom_connector or PhenomConnector(max_pages=max(max_pages, 150), max_jobs=max_jobs),
            "SAP SuccessFactors": sapsf_connector
            or SAPSuccessFactorsConnector(max_pages=max_pages, max_jobs=150),
            "MyNextHire": mynexthire_connector or MyNextHireConnector(max_jobs=max_jobs),
            "Radancy": radancy_connector or RadancyConnector(max_pages=max(max_pages, 15), max_jobs=max_jobs),
            "Avature": avature_connector or AvatureConnector(max_pages=max_pages, max_jobs=150),
            "UKG Pro": ukg_pro_connector or UKGProConnector(max_pages=max_pages, max_jobs=max_jobs),
            "Reczee": reczee_connector or ReczeeConnector(max_jobs=max_jobs),
            "Trakstar Hire": trakstar_connector or TrakstarConnector(max_jobs=max_jobs),
            "JazzHR": jazzhr_connector or JazzHRConnector(max_jobs=max_jobs),
            "Kenexa BrassRing": brassring_connector or BrassRingConnector(max_pages=max(max_pages, 15), max_jobs=300),
            "Upstox": upstox_connector or UpstoxCareersConnector(),
            "Goldman Sachs": goldman_connector or GoldmanSachsConnector(max_jobs=max_jobs),
            "Atlassian": atlassian_connector or AtlassianConnector(max_jobs=max_jobs),
            "JSON-LD": jsonld_connector or JsonLdCareersConnector(),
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
        label_provider_map = {
            "workable": "Workable",
            "eightfold": "Eightfold",
            "keka": "Keka",
            "kula": "Kula",
            "zoho recruit": "Zoho Recruit",
            "pyjamahr": "PyjamaHR",
            "in-house amazon jobs api": "Amazon",
            "in-house google careers portal": "Google",
            "in-house apple jobs portal": "Apple",
            "freshteam": "Freshteam",
            "phenom": "Phenom",
            "phenom people": "Phenom",
            "sap successfactors": "SAP SuccessFactors",
            "mynexthire": "MyNextHire",
            "radancy / talentbrew": "Radancy",
            "avature": "Avature",
            "ukg pro (ultipro)": "UKG Pro",
            "ukg pro": "UKG Pro",
            "reczee": "Reczee",
            "trakstar hire": "Trakstar Hire",
            "jazzhr": "JazzHR",
            "kenexa brassring": "Kenexa BrassRing",
            "goldman sachs graphql": "Goldman Sachs",
            "atlassian ssr": "Atlassian",
            "json-ld jobposting": "JSON-LD",
        }
        if raw_provider == "Other" and detected_label.lower() in label_provider_map:
            effective_provider = label_provider_map[detected_label.lower()]
        elif raw_provider == "iCIMS" and detected_label.lower() == "atlassian ssr":
            effective_provider = "Atlassian"
        elif raw_provider == "Other" and company.company_name == "D. E. Shaw":
            effective_provider = "D. E. Shaw"
        elif raw_provider == "Other" and company.company_name == "Upstox":
            effective_provider = "Upstox"
        else:
            effective_provider = raw_provider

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
        elif effective_provider == "Eightfold":
            board_host, board_site = _extract_eightfold_coords(candidate_urls)
            board_id = board_id or board_site
        elif effective_provider == "Keka":
            board_host = _extract_keka_host(candidate_urls)
            board_id = board_id or (board_host.split(".")[0] if board_host else None)
        elif effective_provider == "Kula":
            board_host, board_site = _extract_kula_coords(candidate_urls)
            board_id = board_id or board_site
        elif effective_provider == "Zoho Recruit":
            board_host, board_site = _extract_zoho_coords(candidate_urls)
            board_id = board_id or board_host
        elif effective_provider == "PyjamaHR":
            board_host, board_site = _extract_pyjamahr_coords(candidate_urls)
            board_id = board_id or board_site
        elif effective_provider == "Amazon":
            board_host = "www.amazon.jobs"
            board_id = board_id or "amazon"
        elif effective_provider == "Google":
            board_host = "www.google.com"
            board_id = board_id or "google"
        elif effective_provider == "D. E. Shaw":
            board_host = "www.deshawindia.com"
            board_id = board_id or "deshawindia"
        elif effective_provider == "Apple":
            board_host = "jobs.apple.com"
            board_id = board_id or "apple"
        elif effective_provider == "Freshteam":
            board_host = _extract_freshteam_host(candidate_urls)
            board_id = board_id or (board_host.split(".")[0] if board_host else None)
        elif effective_provider == "Phenom":
            board_host, board_site = _extract_phenom_coords(candidate_urls)
        elif effective_provider == "SAP SuccessFactors":
            board_host = _extract_sapsf_rmk_host(candidate_urls)
        elif effective_provider == "MyNextHire":
            board_host = _extract_mynexthire_host(candidate_urls)
            board_id = board_id or (board_host.split(".")[0] if board_host else None)
        elif effective_provider == "Radancy":
            board_host, board_site = _extract_radancy_coords(candidate_urls)
            board_id = board_id or board_site
        elif effective_provider == "Avature":
            board_host, board_site = _extract_avature_coords(candidate_urls)
        elif effective_provider == "UKG Pro":
            board_host, ukg_tenant, board_site = _extract_ukg_coords(candidate_urls)
            board_id = board_id or ukg_tenant
        elif effective_provider == "Reczee":
            board_host, board_site = _extract_reczee_coords(candidate_urls)
            board_id = board_id or board_site
        elif effective_provider == "Trakstar Hire":
            board_host = _extract_trakstar_host(candidate_urls)
            board_id = board_id or (board_host.split(".")[0] if board_host else None)
        elif effective_provider == "JazzHR":
            board_host = _extract_jazzhr_host(candidate_urls)
            board_id = board_id or (board_host.split(".")[0] if board_host else None)
        elif effective_provider == "Kenexa BrassRing":
            board_host, br_partner, board_site = _extract_brassring_coords(candidate_urls)
            board_id = board_id or br_partner
        elif effective_provider == "Upstox":
            board_host = "upstox.com"
            board_id = board_id or "upstox"
        elif effective_provider == "Goldman Sachs":
            board_host = "api-higher.gs.com"
            board_id = board_id or "goldman-sachs"
        elif effective_provider == "Atlassian":
            board_host = "www.atlassian.com"
            board_id = board_id or "atlassian"
        elif effective_provider == "JSON-LD":
            parsed_host = (urlparse(company.careers_url or "").netloc or "").lower()
            if not parsed_host and enrichment is not None and enrichment.discovered_careers_url:
                parsed_host = (urlparse(enrichment.discovered_careers_url).netloc or "").lower()
            board_host = parsed_host or None
            board_id = board_id or board_host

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

        if effective_provider == "Eightfold" and (not board_host or not board_site):
            return (
                target,
                connector,
                build_non_fetch_result(
                    target,
                    connector_name=connector.connector_name,
                    status=DiscoveryStatus.UNSUPPORTED,
                    error_details=(
                        f"Eightfold company '{company.company_name}' lacks verified host & domain coordinates "
                        "in stored evidence; refusing to guess."
                    ),
                ),
            )

        if effective_provider == "Keka" and not board_host:
            return (
                target,
                connector,
                build_non_fetch_result(
                    target,
                    connector_name=connector.connector_name,
                    status=DiscoveryStatus.UNSUPPORTED,
                    error_details=(
                        f"Keka company '{company.company_name}' lacks verified *.keka.com host "
                        "in stored evidence; refusing to guess subdomain."
                    ),
                ),
            )

        if effective_provider in {"Kula", "Zoho Recruit", "PyjamaHR", "Phenom", "Radancy", "Avature"} and (not board_host or not board_site):
            return (
                target,
                connector,
                build_non_fetch_result(
                    target,
                    connector_name=connector.connector_name,
                    status=DiscoveryStatus.UNSUPPORTED,
                    error_details=(
                        f"{effective_provider} company '{company.company_name}' lacks verified portal URL "
                        "coordinates in stored evidence; refusing to guess."
                    ),
                ),
            )

        if effective_provider in {"UKG Pro", "Kenexa BrassRing"} and (not board_host or not board_site):
            return (
                target,
                connector,
                build_non_fetch_result(
                    target,
                    connector_name=connector.connector_name,
                    status=DiscoveryStatus.UNSUPPORTED,
                    error_details=(
                        f"{effective_provider} company '{company.company_name}' lacks verified board URL "
                        "coordinates in stored evidence; refusing to guess."
                    ),
                ),
            )

        if effective_provider == "Reczee" and not (board_site or board_id):
            return (
                target,
                connector,
                build_non_fetch_result(
                    target,
                    connector_name=connector.connector_name,
                    status=DiscoveryStatus.UNSUPPORTED,
                    error_details=(
                        f"Reczee company '{company.company_name}' lacks verified company slug "
                        "in stored evidence; refusing to guess."
                    ),
                ),
            )

        if effective_provider in {"Freshteam", "SAP SuccessFactors", "MyNextHire", "Trakstar Hire", "JazzHR"} and not board_host:
            return (
                target,
                connector,
                build_non_fetch_result(
                    target,
                    connector_name=connector.connector_name,
                    status=DiscoveryStatus.UNSUPPORTED,
                    error_details=(
                        f"{effective_provider} company '{company.company_name}' lacks verified public portal host "
                        "in stored evidence; refusing to guess or bypass."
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
