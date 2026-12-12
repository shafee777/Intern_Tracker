"""DeepSeek company discovery JSON inspection, matching, live verification, and safe DB integration."""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import time
import uuid
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, sessionmaker

from intern_tracker.config import DATA_DIR, PROJECT_ROOT, Settings, get_settings
from intern_tracker.db.models import (
    Company,
    CompanyEnrichment,
    EnrichmentAuditLog,
    EnrichmentFieldEvidence,
)
from intern_tracker.http import AsyncHttpClient, OptionalPlaywrightAdapter
from intern_tracker.logging_config import get_logger
from intern_tracker.schemas.enrichment import (
    ATSDetectionResult,
    CareersDiscoveryResult,
    CompanyEnrichmentBundle,
    ConfidenceLevel,
    ContactDiscoveryResult,
    EnrichmentStatus,
    FieldEvidenceRecord,
    ResearchEnrichmentResult,
    VerificationStatus,
)
from intern_tracker.services.ats_detection import (
    EXTERNAL_JOB_AGGREGATOR_HOSTS,
    ORACLE_CLOUD_PATTERN,
    ORACLE_SITE_PATTERN,
    ATSDetectionService,
)
from intern_tracker.services.audit_diagnostics import (
    redact_sensitive_text,
    redact_sensitive_url,
    start_http_trace,
    stop_http_trace,
    summarize_diagnostics,
)
from intern_tracker.services.careers_discovery import (
    CareersDiscoveryService,
    _has_careers_page_evidence,
    _registrable_domain,
    _verify_page_belongs_to_company,
    is_non_india_locale_url,
)
from intern_tracker.services.company_research import CompanyResearchService
from intern_tracker.services.contact_discovery import ContactDiscoveryService
from intern_tracker.services.db_updater import EnrichmentRepository
from intern_tracker.services.enrichment_service import _determine_status
from intern_tracker.services.validation_report_service import capture_persisted_snapshot

logger = get_logger("deepseek_integration")

SHORTENER_HOSTS = (
    "bit.ly",
    "j.mp",
    "lnkd.in",
    "t.co",
    "tinyurl.com",
    "goo.gl",
    "ow.ly",
    "rb.gy",
)
FORM_DOC_HOSTS = ("docs.google.com", "forms.gle", "notion.so", "www.notion.so")
EXTRA_AGGREGATOR_HOSTS = (
    "craydesi.com",
    "freejobalert.com",
    "coursejoiner.com",
    "edubard.in",
    "elitmus.com",
    "geeksgod.com",
    "feedproxy.google.com",
    "firstnaukri.com",
    "freshersworld.com",
    "internshala.com",
)
ALL_AGGREGATOR_HOSTS = EXTERNAL_JOB_AGGREGATOR_HOSTS + EXTRA_AGGREGATOR_HOSTS

# Explicit canonical aliases verified against data/intern_tracker.db
EXPLICIT_VERIFIED_ALIASES: dict[str, str] = {
    "amazon": "Amazon (AWS)",
    "jpmorgan": "JPMorgan Chase",
}

# Potential overlaps that must NOT be auto-merged or duplicated without manual resolution
AMBIGUOUS_EXISTING_OVERLAPS: dict[str, tuple[str, str]] = {
    "fractal": (
        "Fractal Analytics",
        "Truncated name 'Fractal' paired with shared aggregate bit.ly URL",
    ),
    "walmart": (
        "Walmart Global Tech",
        "Parent entity 'Walmart' vs India GCC 'Walmart Global Tech' paired with shared aggregate bit.ly URL",
    ),
    "olacabs": (
        "Ola Electric",
        "Distinct Ola entity ('OLA Cabs' vs 'Ola Electric') with unresolved lnkd.in shortener",
    ),
    "hotstar": (
        "JioStar",
        "Historical 'Hotstar' entity vs merged 'JioStar' with unresolved bit.ly shortener",
    ),
}

# Corporate domain overrides when the DeepSeek URL uses an official jobs-specific domain
OFFICIAL_WEBSITE_FROM_DOMAIN: dict[str, str] = {
    "amazon.jobs": "https://www.amazon.com",
    "adidas-group.com": "https://www.adidas-group.com",
    "accenture.com": "https://www.accenture.com",
    "aptiv.com": "https://www.aptiv.com",
    "capgemini.com": "https://www.capgemini.com",
    "cognizant.com": "https://www.cognizant.com",
    "hitachivantara.com": "https://www.hitachivantara.com",
    "ibm.com": "https://www.ibm.com",
    "robinhood.com": "https://robinhood.com",
    "scaler.com": "https://www.scaler.com",
    "tcs.com": "https://www.tcs.com",
}

WORKDAY_URL_RE = re.compile(
    r"^https?://([A-Za-z0-9_-]+)\.(wd\d+)\.myworkdayjobs\.com(?:/([a-z]{2}-[A-Z]{2}))?/([^/?#]+)",
    re.I,
)
LEVER_URL_RE = re.compile(r"^https?://jobs\.lever\.co/([A-Za-z0-9_-]+)", re.I)
GREENHOUSE_URL_RE = re.compile(
    r"^https?://(?:job-)?boards(?:\.eu)?\.greenhouse\.io/([A-Za-z0-9_-]+)", re.I
)
ASHBY_URL_RE = re.compile(r"^https?://jobs\.ashbyhq\.com/([A-Za-z0-9_.-]+)", re.I)
SMARTRECRUITERS_URL_RE = re.compile(r"^https?://jobs\.smartrecruiters\.com/([A-Za-z0-9_.-]+)", re.I)
TALEO_URL_RE = re.compile(r"^https?://([A-Za-z0-9_.-]+)\.taleo\.net", re.I)
KLIMB_URL_RE = re.compile(r"^https?://jobs\.klimb\.io/([A-Za-z0-9_-]+)", re.I)
TALNET_URL_RE = re.compile(r"^https?://([A-Za-z0-9_-]+)\.tal\.net", re.I)
TTCPORTAL_URL_RE = re.compile(r"^https?://([A-Za-z0-9_-]+)\.ttcportals\.com", re.I)
ZOHORECRUIT_URL_RE = re.compile(r"^https?://([A-Za-z0-9_-]+)\.zohorecruit\.com", re.I)


def normalize_company_name(name: str) -> str:
    """Normalize a company name for deterministic comparison."""
    return re.sub(r"[^a-z0-9]+", "", name.lower())


def _extract_taleo_org(url: str) -> str | None:
    qs = parse_qs(urlparse(url).query)
    org = qs.get("org", [])
    if org and org[0].strip():
        return org[0].strip()
    return None


@dataclass
class InspectedUrl:
    """Structured inspection of one DeepSeek application entry."""

    application_url_original: str | None
    application_url_normalized: str | None
    source_channel: str
    source_message_id: int | None
    posted_at: str | None
    needs_review: bool
    review_reason: str | None
    url_category: str
    official_domain: str | None = None
    official_careers_candidate: str | None = None
    ats_provider: str = "Unknown"
    ats_label: str = "Unknown"
    ats_identifier: str | None = None
    workday_tenant: str | None = None
    workday_site_id: str | None = None
    oracle_host: str | None = None
    oracle_site_id: str | None = None
    public_api_endpoint: str | None = None
    ambiguity_notes: list[str] = field(default_factory=list)


def inspect_application_url(
    company_name: str,
    app: dict[str, Any],
    *,
    shared_url_counts: Counter[str] | None = None,
) -> InspectedUrl:
    """Inspect a DeepSeek application URL without guessing identifiers or accepting aggregators."""
    orig = app.get("application_url_original")
    norm = app.get("application_url_normalized") or orig
    if isinstance(norm, str) and norm and not norm.startswith(("http://", "https://")):
        norm = f"https://{norm}"

    needs_review = bool(app.get("needs_review", False))
    review_reason = app.get("review_reason")
    msg_id = app.get("source_message_id")
    posted_at = app.get("posted_at")
    channel = str(app.get("source_channel") or "DeepSeek JSON")

    if not norm:
        return InspectedUrl(
            application_url_original=orig,
            application_url_normalized=None,
            source_channel=channel,
            source_message_id=msg_id,
            posted_at=posted_at,
            needs_review=True,
            review_reason=review_reason or "No application URL provided",
            url_category="email_only",
            ambiguity_notes=[review_reason or "Email-only or missing URL"],
        )

    parsed = urlparse(norm)
    host = (parsed.netloc or "").lower().split(":")[0]
    reg_domain = _registrable_domain(host)
    notes: list[str] = []

    if shared_url_counts and shared_url_counts.get(norm, 0) > 1:
        notes.append(f"Shared aggregate URL across {shared_url_counts[norm]} companies")

    if any(host == s or host.endswith(f".{s}") for s in SHORTENER_HOSTS):
        return InspectedUrl(
            application_url_original=orig,
            application_url_normalized=norm,
            source_channel=channel,
            source_message_id=msg_id,
            posted_at=posted_at,
            needs_review=True,
            review_reason=review_reason or "Shortened URL; destination not resolved",
            url_category="shortened_link",
            ambiguity_notes=notes + ["Shortened link is not an official careers/ATS URL"],
        )

    if any(host == f or host.endswith(f".{f}") for f in FORM_DOC_HOSTS):
        return InspectedUrl(
            application_url_original=orig,
            application_url_normalized=norm,
            source_channel=channel,
            source_message_id=msg_id,
            posted_at=posted_at,
            needs_review=True,
            review_reason=review_reason or "Document/form URL; not official careers/ATS",
            url_category="form_or_doc",
            ambiguity_notes=notes + ["Google Form/Doc or Notion page is not an official ATS"],
        )

    if any(agg in host for agg in ALL_AGGREGATOR_HOSTS):
        return InspectedUrl(
            application_url_original=orig,
            application_url_normalized=norm,
            source_channel=channel,
            source_message_id=msg_id,
            posted_at=posted_at,
            needs_review=True,
            review_reason=review_reason or "Third-party aggregator/job board URL",
            url_category="aggregator_or_social",
            ambiguity_notes=notes + ["Third-party aggregator/LinkedIn URL is not an official ATS"],
        )

    comp_tokens = [
        t for t in re.split(r"[^a-z0-9]+", company_name.lower()) if len(t) >= 3 and t not in {"inc", "ltd", "llc", "labs", "technologies", "global", "services"}
    ]

    # Workday
    wd_m = WORKDAY_URL_RE.match(norm)
    if wd_m:
        tenant, wd_cluster, locale, site_id = wd_m.group(1), wd_m.group(2), wd_m.group(3), wd_m.group(4)
        base_portal = f"https://{tenant}.{wd_cluster}.myworkdayjobs.com/{f'{locale}/' if locale else ''}{site_id}"
        return InspectedUrl(
            application_url_original=orig,
            application_url_normalized=norm,
            source_channel=channel,
            source_message_id=msg_id,
            posted_at=posted_at,
            needs_review=needs_review,
            review_reason=review_reason,
            url_category="ats_url",
            official_careers_candidate=base_portal,
            ats_provider="Workday",
            ats_label="Workday",
            ats_identifier=tenant,
            workday_tenant=tenant,
            workday_site_id=site_id,
            ambiguity_notes=notes,
        )

    # Oracle Recruiting Cloud
    oc_m = ORACLE_CLOUD_PATTERN.search(norm)
    os_m = ORACLE_SITE_PATTERN.search(norm)
    if oc_m or os_m:
        site_id = os_m.group(1) if os_m else None
        if not site_id:
            site_match = re.search(r"/sites/([A-Za-z0-9_-]+)/", norm, re.I)
            site_id = site_match.group(1) if site_match else None
        base_portal = (
            f"https://{host}/hcmUI/CandidateExperience/en/sites/{site_id}/jobs"
            if site_id
            else f"https://{host}/"
        )
        return InspectedUrl(
            application_url_original=orig,
            application_url_normalized=norm,
            source_channel=channel,
            source_message_id=msg_id,
            posted_at=posted_at,
            needs_review=needs_review,
            review_reason=review_reason,
            url_category="ats_url",
            official_careers_candidate=base_portal,
            ats_provider="Oracle",
            ats_label="Oracle Recruiting",
            ats_identifier=site_id,
            oracle_host=host,
            oracle_site_id=site_id,
            ambiguity_notes=notes,
        )

    # Lever
    lv_m = LEVER_URL_RE.match(norm)
    if lv_m:
        slug = lv_m.group(1)
        slug_matches = any(tok in slug.lower() for tok in comp_tokens) or normalize_company_name(company_name) == slug.lower()
        api_url = f"https://api.lever.co/v0/postings/{slug}?mode=json"
        if not slug_matches:
            notes.append(f"Lever slug '{slug}' does not clearly match company '{company_name}'")
        return InspectedUrl(
            application_url_original=orig,
            application_url_normalized=norm,
            source_channel=channel,
            source_message_id=msg_id,
            posted_at=posted_at,
            needs_review=needs_review or not slug_matches,
            review_reason=review_reason or (None if slug_matches else f"Lever board slug '{slug}' mismatches company name"),
            url_category="ats_url",
            official_careers_candidate=f"https://jobs.lever.co/{slug}",
            ats_provider="Lever",
            ats_label="Lever",
            ats_identifier=slug if slug_matches else None,
            public_api_endpoint=api_url,
            ambiguity_notes=notes,
        )

    # Greenhouse / Ashby / SmartRecruiters direct boards
    for pat, prov in (
        (GREENHOUSE_URL_RE, "Greenhouse"),
        (ASHBY_URL_RE, "Ashby"),
        (SMARTRECRUITERS_URL_RE, "SmartRecruiters"),
    ):
        gm = pat.match(norm)
        if gm:
            slug = gm.group(1)
            api_map = {
                "Greenhouse": f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true",
                "Ashby": f"https://api.ashbyhq.com/posting-api/job-board/{slug}",
                "SmartRecruiters": f"https://api.smartrecruiters.com/v1/companies/{slug}/postings",
            }
            return InspectedUrl(
                application_url_original=orig,
                application_url_normalized=norm,
                source_channel=channel,
                source_message_id=msg_id,
                posted_at=posted_at,
                needs_review=needs_review,
                review_reason=review_reason,
                url_category="ats_url",
                official_careers_candidate=f"{parsed.scheme}://{host}/{slug}",
                ats_provider=prov,
                ats_label=prov,
                ats_identifier=slug,
                public_api_endpoint=api_map[prov],
                ambiguity_notes=notes,
            )

    # Taleo
    tl_m = TALEO_URL_RE.match(norm)
    if tl_m:
        org = _extract_taleo_org(norm)
        ident = org or tl_m.group(1)
        return InspectedUrl(
            application_url_original=orig,
            application_url_normalized=norm,
            source_channel=channel,
            source_message_id=msg_id,
            posted_at=posted_at,
            needs_review=needs_review,
            review_reason=review_reason,
            url_category="ats_url",
            official_careers_candidate=norm,
            ats_provider="Taleo",
            ats_label="Taleo",
            ats_identifier=ident,
            ambiguity_notes=notes + [f"Taleo host={host}" + (f", org={org}" if org else "")],
        )

    # Other third-party ATS URLs (Klimb, tal.net, ttcportals, zohorecruit)
    if KLIMB_URL_RE.match(norm):
        slug = KLIMB_URL_RE.match(norm).group(1)  # type: ignore[union-attr]
        return InspectedUrl(
            application_url_original=orig,
            application_url_normalized=norm,
            source_channel=channel,
            source_message_id=msg_id,
            posted_at=posted_at,
            needs_review=needs_review,
            review_reason=review_reason,
            url_category="ats_url",
            official_careers_candidate=f"https://jobs.klimb.io/{slug}",
            ats_provider="Other",
            ats_label="Klimb",
            ats_identifier=slug,
            ambiguity_notes=notes,
        )

    if TALNET_URL_RE.match(norm):
        slug = TALNET_URL_RE.match(norm).group(1)  # type: ignore[union-attr]
        return InspectedUrl(
            application_url_original=orig,
            application_url_normalized=norm,
            source_channel=channel,
            source_message_id=msg_id,
            posted_at=posted_at,
            needs_review=needs_review,
            review_reason=review_reason,
            url_category="ats_url",
            official_careers_candidate=f"https://{host}/",
            ats_provider="Other",
            ats_label="Oleeo (tal.net)",
            ats_identifier=slug,
            ambiguity_notes=notes,
        )

    if TTCPORTAL_URL_RE.match(norm):
        slug = TTCPORTAL_URL_RE.match(norm).group(1)  # type: ignore[union-attr]
        return InspectedUrl(
            application_url_original=orig,
            application_url_normalized=norm,
            source_channel=channel,
            source_message_id=msg_id,
            posted_at=posted_at,
            needs_review=needs_review,
            review_reason=review_reason,
            url_category="ats_url",
            official_careers_candidate=f"https://{host}/jobs",
            ats_provider="Other",
            ats_label="TTC Portals",
            ats_identifier=slug,
            ambiguity_notes=notes,
        )

    if ZOHORECRUIT_URL_RE.match(norm):
        return InspectedUrl(
            application_url_original=orig,
            application_url_normalized=norm,
            source_channel=channel,
            source_message_id=msg_id,
            posted_at=posted_at,
            needs_review=needs_review,
            review_reason=review_reason,
            url_category="ats_url",
            official_careers_candidate=norm,
            ats_provider="Other",
            ats_label="Zoho Recruit",
            ats_identifier=None,
            ambiguity_notes=notes,
        )

    # Corporate careers / job URL (e.g., careers.google.com, jobs.apple.com, careers.robinhood.com?gh_jid=...)
    if needs_review and review_reason and "Domain differs" in review_reason:
        notes.append(review_reason)
        return InspectedUrl(
            application_url_original=orig,
            application_url_normalized=norm,
            source_channel=channel,
            source_message_id=msg_id,
            posted_at=posted_at,
            needs_review=True,
            review_reason=review_reason,
            url_category="company_careers_url",
            official_domain=None,
            official_careers_candidate=None,
            ambiguity_notes=notes,
        )

    # Check Greenhouse query hints (never guess board slug!)
    qs = parse_qs(parsed.query)
    if "gh_jid" in qs or "gh_src" in qs:
        notes.append("Greenhouse query param hint observed; board slug not guessed")

    base_careers = _derive_base_careers_url(norm)
    return InspectedUrl(
        application_url_original=orig,
        application_url_normalized=norm,
        source_channel=channel,
        source_message_id=msg_id,
        posted_at=posted_at,
        needs_review=needs_review,
        review_reason=review_reason,
        url_category="company_careers_url",
        official_domain=reg_domain,
        official_careers_candidate=base_careers,
        ambiguity_notes=notes,
    )


def _derive_base_careers_url(url: str) -> str:
    """Derive a clean base careers portal URL from a historical job detail URL."""
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    origin = f"{parsed.scheme}://{parsed.netloc}"
    path = parsed.path or "/"
    if host.startswith(("careers.", "jobs.", "nextstep.")):
        if host == "careers.robinhood.com":
            return f"{origin}/openings"
        if host == "nextstep.tcs.com":
            return f"{origin}/campus/"
        return f"{origin}/"
    for prefix in ("/in-en/careers", "/en-us/company/careers", "/company/careers", "/careers", "/in-en/jobs", "/jobs"):
        if prefix in path.lower():
            idx = path.lower().index(prefix) + len(prefix)
            return f"{origin}{path[:idx]}"
    return url


class RobotsTxtChecker:
    """Caches and enforces robots.txt rules per origin using AsyncHttpClient."""

    def __init__(self, http_client: AsyncHttpClient, user_agent: str) -> None:
        self.http = http_client
        self.user_agent = user_agent
        self._parsers: dict[str, RobotFileParser | None] = {}

    async def is_allowed(self, url: str) -> bool:
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return False
        origin = f"{parsed.scheme}://{parsed.netloc}"
        if origin not in self._parsers:
            robots_url = urljoin(origin, "/robots.txt")
            resp = await self.http.get(robots_url)
            if resp.ok and resp.text:
                rp = RobotFileParser()
                rp.parse(resp.text.splitlines())
                self._parsers[origin] = rp
            else:
                self._parsers[origin] = None
        rp = self._parsers[origin]
        if rp is None:
            return True
        return rp.can_fetch(self.user_agent, url)


def backup_sqlite_database(db_path: Path, backup_dir: Path | None = None) -> Path:
    """Create a transactionally consistent SQLite backup before persistent edits."""
    if not db_path.exists():
        raise FileNotFoundError(f"SQLite database not found: {db_path}")
    target_dir = backup_dir or (db_path.parent / "backups")
    target_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    backup_path = target_dir / f"{db_path.stem}_pre_deepseek_{ts}.db"

    src_conn = sqlite3.connect(str(db_path))
    dst_conn = sqlite3.connect(str(backup_path))
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()
    return backup_path


def verify_sqlite_integrity(session: Session) -> dict[str, Any]:
    """Run SQLite PRAGMA integrity_check, foreign_key_check, and uniqueness checks."""
    integrity_rows = [str(r[0]) for r in session.execute(text("PRAGMA integrity_check")).all()]
    fk_rows = [tuple(r) for r in session.execute(text("PRAGMA foreign_key_check")).all()]
    dup_names = session.execute(
        text(
            "SELECT company_name, COUNT(*) FROM companies GROUP BY company_name HAVING COUNT(*) > 1"
        )
    ).all()
    dup_websites = session.execute(
        text(
            "SELECT website, COUNT(*) FROM companies WHERE website IS NOT NULL GROUP BY website HAVING COUNT(*) > 1"
        )
    ).all()
    return {
        "integrity_check": integrity_rows,
        "integrity_ok": integrity_rows == ["ok"],
        "foreign_key_violations": len(fk_rows),
        "duplicate_company_names": len(dup_names),
        "duplicate_websites": len(dup_websites),
        "passed": (
            integrity_rows == ["ok"]
            and len(fk_rows) == 0
            and len(dup_names) == 0
            and len(dup_websites) == 0
        ),
    }


def _match_existing_company(
    entry_name: str,
    inspected_urls: list[InspectedUrl],
    by_norm_name: dict[str, Company],
    by_domain: dict[str, list[Company]],
) -> tuple[Company | None, str, str | None]:
    """Match a DeepSeek entry to an existing DB company or flag an ambiguous overlap."""
    norm = normalize_company_name(entry_name)

    if norm in by_norm_name:
        return by_norm_name[norm], "EXACT_NAME", None

    if norm in EXPLICIT_VERIFIED_ALIASES:
        alias_norm = normalize_company_name(EXPLICIT_VERIFIED_ALIASES[norm])
        if alias_norm in by_norm_name:
            return by_norm_name[alias_norm], "VERIFIED_ALIAS", EXPLICIT_VERIFIED_ALIASES[norm]

    if norm in AMBIGUOUS_EXISTING_OVERLAPS:
        cand_name, reason = AMBIGUOUS_EXISTING_OVERLAPS[norm]
        return None, "AMBIGUOUS_OVERLAP", f"{cand_name}: {reason}"

    for iu in inspected_urls:
        if iu.official_domain and iu.official_domain in by_domain:
            candidates = by_domain[iu.official_domain]
            if len(candidates) == 1:
                return (
                    candidates[0],
                    "VERIFIED_DOMAIN",
                    f"Matched official domain '{iu.official_domain}' to '{candidates[0].company_name}'",
                )

    return None, "NEW_COMPANY", None


async def _verify_portal_candidate(
    *,
    company_name: str,
    official_website: str | None,
    candidate_url: str,
    inspected: InspectedUrl,
    http: AsyncHttpClient,
    robots: RobotsTxtChecker,
) -> CareersDiscoveryResult:
    """Live-verify a candidate official careers/ATS portal URL respecting robots.txt."""
    if not await robots.is_allowed(candidate_url):
        return CareersDiscoveryResult(
            careers_url=None,
            verified=False,
            needs_manual_review=True,
            blocked_reason=f"Blocked by robots.txt ({candidate_url})",
        )

    page = await http.get(candidate_url)
    if page.blocked_reason:
        return CareersDiscoveryResult(
            careers_url=None,
            verified=False,
            final_url=page.final_url,
            status_code=page.status_code,
            blocked_reason=page.blocked_reason,
            needs_manual_review=True,
        )
    if not page.ok or not page.text:
        return CareersDiscoveryResult(
            careers_url=None,
            verified=False,
            final_url=page.final_url,
            status_code=page.status_code,
            blocked_reason=page.error or f"HTTP {page.status_code} fetching candidate portal",
            needs_manual_review=True,
        )

    # Check ownership against official website or company tokens on the live page
    website_for_check = official_website or f"https://{inspected.official_domain or 'invalid.local'}"
    belongs, owner_reason = _verify_page_belongs_to_company(
        company_name, website_for_check, page.final_url, page.text
    )
    if not belongs:
        # Also allow verified corporate subdomain/domain match when official_website wasn't known
        cand_host = urlparse(page.final_url).netloc.lower()
        comp_tokens = [
            t
            for t in re.split(r"[^a-z0-9]+", company_name.lower())
            if len(t) >= 3 and t not in {"inc", "ltd", "llc", "labs", "global", "services"}
        ]
        norm_comp = normalize_company_name(company_name)
        host_compact = re.sub(r"[^a-z0-9]+", "", cand_host)
        page_low = page.text[:50000].lower()
        if (
            (norm_comp and norm_comp in host_compact)
            or any(tok in cand_host for tok in comp_tokens)
            or any(tok in page_low for tok in comp_tokens)
        ):
            belongs = True
            owner_reason = f"Live portal references company '{company_name}'"
        else:
            return CareersDiscoveryResult(
                careers_url=None,
                verified=False,
                final_url=page.final_url,
                status_code=page.status_code,
                needs_manual_review=True,
                blocked_reason=f"Ownership could not be confirmed on live portal ({owner_reason})",
            )

    has_ev, ev_reason = _has_careers_page_evidence(page.final_url, page.text)
    if not has_ev:
        return CareersDiscoveryResult(
            careers_url=None,
            verified=False,
            final_url=page.final_url,
            status_code=page.status_code,
            needs_manual_review=True,
            blocked_reason=f"Live portal lacked recruitment evidence ({ev_reason})",
        )

    notes = f"{owner_reason}; {ev_reason} (seeded from DeepSeek candidate)"
    if is_non_india_locale_url(page.final_url):
        notes += "; non-India locale path observed (India recruitment must be verified separately)"

    return CareersDiscoveryResult(
        careers_url=page.final_url,
        verified=True,
        belongs_to_company=True,
        discovery_method="deepseek_verified_live_portal",
        html_content=page.text,
        final_url=page.final_url,
        status_code=page.status_code,
        evidence=[
            FieldEvidenceRecord(
                field_name="careers_url",
                observed_value=page.final_url,
                source_url=candidate_url,
                extraction_method="deepseek_verified_live_portal",
                confidence_level=ConfidenceLevel.HIGH,
                verification_status=VerificationStatus.VERIFIED,
                notes=notes,
            )
        ],
    )


def _augment_ats_from_verified_portal(
    ats: ATSDetectionResult,
    careers: CareersDiscoveryResult,
    inspected_candidates: list[InspectedUrl],
) -> ATSDetectionResult:
    """Recognize Taleo/Klimb/Tal.net/TTC/ZohoRecruit when live verified careers URL is on that ATS."""
    if not careers.verified or not careers.careers_url or ats.ats_provider != "Unknown":
        return ats

    url = careers.careers_url
    for pat, prov, label in (
        (TALEO_URL_RE, "Taleo", "Taleo"),
        (KLIMB_URL_RE, "Other", "Klimb"),
        (TALNET_URL_RE, "Other", "Oleeo (tal.net)"),
        (TTCPORTAL_URL_RE, "Other", "TTC Portals"),
        (ZOHORECRUIT_URL_RE, "Other", "Zoho Recruit"),
    ):
        m = pat.match(url)
        if m:
            ident = _extract_taleo_org(url) if prov == "Taleo" else m.group(1)
            if not ident and prov == "Taleo":
                ident = m.group(1)
            if label == "Zoho Recruit":
                ident = None
            ev = [
                FieldEvidenceRecord(
                    field_name="ats_provider",
                    observed_value={"ats_provider": prov, "ats_label": label},
                    source_url=url,
                    extraction_method="live_portal_url_inspection",
                    confidence_level=ConfidenceLevel.HIGH,
                    verification_status=VerificationStatus.VERIFIED,
                    notes=f"Verified live {label} portal",
                ),
                FieldEvidenceRecord(
                    field_name="job_source_type",
                    observed_value={"job_source_type": "HTML", "job_source_label": "HTML"},
                    source_url=url,
                    extraction_method="live_portal_url_inspection",
                    confidence_level=ConfidenceLevel.HIGH,
                    verification_status=VerificationStatus.VERIFIED,
                ),
            ]
            if ident:
                ev.append(
                    FieldEvidenceRecord(
                        field_name="ats_identifier",
                        observed_value=ident,
                        source_url=url,
                        extraction_method="live_portal_url_inspection",
                        confidence_level=ConfidenceLevel.HIGH,
                        verification_status=VerificationStatus.VERIFIED,
                    )
                )
            return ATSDetectionResult(
                ats_provider=prov,
                ats_label=label,
                ats_identifier=ident,
                job_source_type="HTML",
                job_source_label="HTML",
                endpoint_verified=False,
                needs_manual_review=False,
                notes=f"Verified live {label} portal",
                evidence=ev,
            )

    # Also check if a verified Lever API endpoint was confirmed on DeepSeek's ATS candidate
    for iu in inspected_candidates:
        if iu.ats_provider == "Workday" and iu.workday_tenant and iu.workday_tenant in url.lower():
            return ats
    return ats


async def _verify_official_homepage(
    domain: str,
    http: AsyncHttpClient,
    robots: RobotsTxtChecker,
) -> str | None:
    """Verify corporate homepage resolves cleanly before populating Company.website."""
    candidate = OFFICIAL_WEBSITE_FROM_DOMAIN.get(domain, f"https://www.{domain}")
    if not await robots.is_allowed(candidate):
        return None
    resp = await http.get(candidate)
    if resp.ok and resp.final_url and _registrable_domain(urlparse(resp.final_url).netloc) == _registrable_domain(urlparse(candidate).netloc):
        return f"{urlparse(resp.final_url).scheme}://{urlparse(resp.final_url).netloc}"
    alt = f"https://{domain}"
    if alt != candidate and await robots.is_allowed(alt):
        resp2 = await http.get(alt)
        if resp2.ok and resp2.final_url:
            return f"{urlparse(resp2.final_url).scheme}://{urlparse(resp2.final_url).netloc}"
    return None


def _build_deepseek_evidence_rows(
    company_id: uuid.UUID,
    inspected_list: list[InspectedUrl],
    *,
    conflicting: bool = False,
    note_prefix: str = "",
) -> list[EnrichmentFieldEvidence]:
    """Create non-destructive historical discovery evidence rows preserving msg IDs & URLs."""
    rows: list[EnrichmentFieldEvidence] = []
    for iu in inspected_list:
        meta_payload = {
            "source_channel": iu.source_channel,
            "source_message_id": iu.source_message_id,
            "posted_at": iu.posted_at,
            "url_category": iu.url_category,
            "application_url_original": iu.application_url_original,
            "official_domain": iu.official_domain,
            "ats_provider_hint": iu.ats_provider,
            "ats_identifier_hint": iu.ats_identifier,
            "workday_tenant": iu.workday_tenant,
            "workday_site_id": iu.workday_site_id,
            "oracle_host": iu.oracle_host,
            "oracle_site_id": iu.oracle_site_id,
            "public_api_endpoint_hint": iu.public_api_endpoint,
            "needs_review": iu.needs_review,
            "review_reason": iu.review_reason,
        }
        note_parts = [
            f"msg_id={iu.source_message_id}",
            f"posted_at={iu.posted_at}",
            f"category={iu.url_category}",
        ]
        if note_prefix:
            note_parts.insert(0, note_prefix)
        if iu.review_reason:
            note_parts.append(f"review={iu.review_reason}")
        if iu.ambiguity_notes:
            note_parts.extend(iu.ambiguity_notes)

        rows.append(
            EnrichmentFieldEvidence(
                evidence_id=uuid.uuid4(),
                company_id=company_id,
                field_name="deepseek_application_url",
                observed_value=meta_payload,
                applied_value=None,
                source_url=iu.application_url_original,
                extraction_method="deepseek_json_discovery",
                confidence_level=ConfidenceLevel.LOW.value,
                verification_status=(
                    VerificationStatus.CONFLICTING.value
                    if conflicting
                    else VerificationStatus.UNVERIFIED.value
                ),
                was_applied=False,
                notes="; ".join(note_parts),
            )
        )
    return rows


def _make_new_company_orm(
    company_name: str,
    website: str | None,
    inspected_list: list[InspectedUrl],
) -> Company:
    """Build a valid ORM Company record with Unknown/NULL defaults for unverified fields."""
    msg_ids = ",".join(
        str(iu.source_message_id) for iu in inspected_list if iu.source_message_id is not None
    )
    seed_key = website or f"deepseek:{company_name.lower()}"
    cid = uuid.uuid5(uuid.NAMESPACE_URL, seed_key)
    return Company(
        company_id=cid,
        company_name=company_name,
        website=website,
        industry="Unknown",
        company_type="Unknown",
        funding_stage="Unknown",
        employee_range="Unknown",
        india_locations=[],
        internship_eligible="Unknown",
        careers_url=None,
        ats_provider="Unknown",
        ats_identifier=None,
        job_source_type="Unknown",
        contact_source=[],
        priority="P1",
        last_verified_at=None,
        description=None,
        original_category=None,
        original_location_text=None,
        data_confidence="Low",
        data_source=f"data/deepseek_discovery.json (msg {msg_ids})" if msg_ids else "data/deepseek_discovery.json",
    )


async def run_deepseek_integration(
    session_factory: sessionmaker[Session],
    *,
    json_path: Path,
    dry_run: bool = True,
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    browser_adapter: OptionalPlaywrightAdapter | None = None,
    previous_audit_path: Path | None = None,
    db_path_for_backup: Path | None = None,
) -> dict[str, Any]:
    """Inspect, match, live-verify, and optionally persist DeepSeek JSON discoveries."""
    cfg = settings or get_settings()
    raw = json.loads(json_path.read_text(encoding="utf-8"))
    metadata = raw.get("extraction_metadata", {})
    raw_companies = raw.get("companies", [])

    # Pre-scan shared URLs across companies (e.g., CLL_Active_Job_list)
    url_company_counts: Counter[str] = Counter()
    for entry in raw_companies:
        seen_for_company: set[str] = set()
        for app in entry.get("applications", []):
            u = app.get("application_url_normalized") or app.get("application_url_original")
            if u and u not in seen_for_company:
                seen_for_company.add(u)
                url_company_counts[u] += 1

    # Snapshot persisted DB before run
    with session_factory() as session:
        snapshot_before = capture_persisted_snapshot(session)
        existing_companies = list(session.scalars(select(Company)).all())

    by_norm_name: dict[str, Company] = {
        normalize_company_name(c.company_name): c for c in existing_companies
    }
    by_domain: dict[str, list[Company]] = defaultdict(list)
    for c in existing_companies:
        if c.website:
            dom = _registrable_domain(urlparse(c.website).netloc)
            if dom:
                by_domain[dom].append(c)

    # Parse and classify all entries
    parsed_entries: list[dict[str, Any]] = []
    seen_json_norms: dict[str, str] = {}
    in_json_duplicates: list[dict[str, Any]] = []
    ambiguous_records: list[dict[str, Any]] = []

    for entry in raw_companies:
        cname = str(entry["company_name"]).strip()
        inspected_list = [
            inspect_application_url(cname, app, shared_url_counts=url_company_counts)
            for app in entry.get("applications", [])
        ]
        cnorm = normalize_company_name(cname)
        if cnorm in seen_json_norms:
            in_json_duplicates.append({"company_name": cname, "conflicts_with": seen_json_norms[cnorm]})
        else:
            seen_json_norms[cnorm] = cname

        matched, match_kind, match_note = _match_existing_company(
            cname, inspected_list, by_norm_name, by_domain
        )

        entry_ambiguities: list[str] = []
        if match_kind == "AMBIGUOUS_OVERLAP" and match_note:
            entry_ambiguities.append(f"Ambiguous existing DB overlap: {match_note}")
        for iu in inspected_list:
            entry_ambiguities.extend(iu.ambiguity_notes)
        if entry_ambiguities:
            ambiguous_records.append(
                {
                    "json_company_name": cname,
                    "match_kind": match_kind,
                    "reasons": sorted(set(entry_ambiguities)),
                    "urls": [iu.application_url_original for iu in inspected_list],
                }
            )

        parsed_entries.append(
            {
                "json_company_name": cname,
                "inspected": inspected_list,
                "matched_company_id": str(matched.company_id) if matched else None,
                "matched_company_name": matched.company_name if matched else None,
                "matched_website": matched.website if matched else None,
                "match_kind": match_kind,
                "match_note": match_note,
            }
        )

    # Create DB backup before any persistent modification
    backup_path: Path | None = None
    if not dry_run and db_path_for_backup is not None and db_path_for_backup.exists():
        backup_path = backup_sqlite_database(db_path_for_backup)

    run_id = uuid.uuid4()
    repo = EnrichmentRepository()
    sem = asyncio.Semaphore(cfg.global_concurrency)
    processed_outcomes: list[dict[str, Any]] = []

    async with AsyncHttpClient(settings=cfg, transport=transport) as http:
        robots = RobotsTxtChecker(http, cfg.user_agent)
        careers_svc = CareersDiscoveryService(http, settings=cfg, browser_adapter=browser_adapter)
        ats_svc = ATSDetectionService(http)
        research_svc = CompanyResearchService(http)
        contact_svc = ContactDiscoveryService(http)

        async def _verify_entry(item: dict[str, Any]) -> dict[str, Any]:
            async with sem:
                start = time.monotonic()
                cname = item["json_company_name"]
                match_kind = item["match_kind"]
                inspected_list: list[InspectedUrl] = item["inspected"]
                official_candidates = [
                    iu for iu in inspected_list if iu.official_careers_candidate
                ]

                if match_kind == "AMBIGUOUS_OVERLAP":
                    cand_name = (item["match_note"] or "").split(":")[0]
                    cand_comp = by_norm_name.get(normalize_company_name(cand_name))
                    return {
                        "json_company_name": cname,
                        "action": "SKIPPED_AMBIGUOUS_OVERLAP",
                        "match_kind": match_kind,
                        "match_note": item["match_note"],
                        "candidate_existing_id": str(cand_comp.company_id) if cand_comp else None,
                        "candidate_existing_name": cand_comp.company_name if cand_comp else None,
                        "proposed_status": EnrichmentStatus.NEEDS_MANUAL_REVIEW.value,
                        "inspected": [asdict(iu) for iu in inspected_list],
                        "bundle": None,
                        "verified_website": None,
                        "duration_ms": int((time.monotonic() - start) * 1000),
                    }

                # Determine whether live HTTP verification should run
                is_existing = item["matched_company_id"] is not None
                if not is_existing and not official_candidates:
                    reasons = "; ".join(
                        sorted(
                            {
                                iu.review_reason or "No official careers/ATS URL in DeepSeek JSON"
                                for iu in inspected_list
                            }
                        )
                    )
                    return {
                        "json_company_name": cname,
                        "action": "INSERT_NEW_MANUAL_REVIEW",
                        "match_kind": match_kind,
                        "match_note": item["match_note"],
                        "target_company_name": cname,
                        "proposed_status": EnrichmentStatus.NEEDS_MANUAL_REVIEW.value,
                        "needs_manual_review_reason": reasons,
                        "inspected": [asdict(iu) for iu in inspected_list],
                        "bundle": None,
                        "verified_website": None,
                        "duration_ms": int((time.monotonic() - start) * 1000),
                    }

                target_name = item["matched_company_name"] or cname
                verified_website: str | None = item["matched_website"]
                if not is_existing:
                    for iu in official_candidates:
                        if iu.official_domain:
                            verified_website = await _verify_official_homepage(
                                iu.official_domain, http, robots
                            )
                            if verified_website:
                                break

                trace_token = start_http_trace()
                try:
                    careers = CareersDiscoveryResult(
                        verified=False,
                        needs_manual_review=True,
                        blocked_reason="No official website or careers portal verified",
                    )
                    if verified_website and await robots.is_allowed(verified_website):
                        careers = await careers_svc.discover(target_name, verified_website)

                    if not careers.verified:
                        for iu in official_candidates:
                            if not iu.official_careers_candidate:
                                continue
                            # Skip slug-mismatched Lever candidate unless ownership passes explicitly
                            portal_res = await _verify_portal_candidate(
                                company_name=target_name,
                                official_website=verified_website,
                                candidate_url=iu.official_careers_candidate,
                                inspected=iu,
                                http=http,
                                robots=robots,
                            )
                            if portal_res.verified:
                                careers = portal_res
                                break
                            if portal_res.blocked_reason and not careers.blocked_reason:
                                careers = portal_res

                    ats = await ats_svc.detect(careers.careers_url, careers.html_content)
                    ats = _augment_ats_from_verified_portal(ats, careers, official_candidates)
                    research = await research_svc.enrich(verified_website, careers, ats)
                    contacts = await contact_svc.discover(
                        verified_website, careers.careers_url, careers.html_content
                    )
                    status, err_msg, manual_reason = _determine_status(careers, ats)
                except Exception as exc:  # noqa: BLE001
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
                bundle_cid = (
                    uuid.UUID(item["matched_company_id"])
                    if is_existing
                    else uuid.uuid5(
                        uuid.NAMESPACE_URL, verified_website or f"deepseek:{target_name.lower()}"
                    )
                )
                bundle = CompanyEnrichmentBundle(
                    company_id=bundle_cid,
                    company_name=target_name,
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
                return {
                    "json_company_name": cname,
                    "action": "UPDATE_EXISTING" if is_existing else "INSERT_NEW_VERIFIED_FLOW",
                    "match_kind": match_kind,
                    "match_note": item["match_note"],
                    "target_company_id": str(bundle_cid),
                    "target_company_name": target_name,
                    "verified_website": verified_website,
                    "proposed_status": status.value,
                    "careers_url": redact_sensitive_url(careers.careers_url) if careers.verified else None,
                    "careers_verified": careers.verified,
                    "ats_provider": ats.ats_provider,
                    "ats_label": ats.ats_label,
                    "ats_identifier": ats.ats_identifier,
                    "job_source_type": ats.job_source_type,
                    "endpoint_verified": ats.endpoint_verified,
                    "endpoint_url": redact_sensitive_url(ats.endpoint_url),
                    "error_message": redact_sensitive_text(err_msg),
                    "needs_manual_review_reason": redact_sensitive_text(manual_reason),
                    "inspected": [asdict(iu) for iu in inspected_list],
                    "bundle": bundle,
                    "diagnostics": diagnostics,
                    "duration_ms": duration_ms,
                }

        processed_outcomes = list(
            await asyncio.gather(*(_verify_entry(item) for item in parsed_entries))
        )

    # Apply or simulate DB writes safely inside transactions
    updated_existing_reports: list[dict[str, Any]] = []
    inserted_new_reports: list[dict[str, Any]] = []
    skipped_ambiguous_reports: list[dict[str, Any]] = []

    with session_factory() as session:
        # Track active websites in DB to prevent unique constraint violations on website
        used_websites: set[str] = {
            w for w in session.scalars(select(Company.website).where(Company.website.is_not(None))).all()
        }

        for out in processed_outcomes:
            action = out["action"]
            inspected_objs = [
                InspectedUrl(**iu_dict) for iu_dict in out["inspected"]
            ]

            if action == "SKIPPED_AMBIGUOUS_OVERLAP":
                cand_id_str = out.get("candidate_existing_id")
                if not dry_run and cand_id_str:
                    ev_rows = _build_deepseek_evidence_rows(
                        uuid.UUID(cand_id_str),
                        inspected_objs,
                        conflicting=True,
                        note_prefix=f"Ambiguous JSON entry '{out['json_company_name']}'",
                    )
                    for r in ev_rows:
                        session.add(r)
                    session.commit()
                skipped_ambiguous_reports.append(
                    {
                        "json_company_name": out["json_company_name"],
                        "candidate_existing_name": out.get("candidate_existing_name"),
                        "reason": out["match_note"],
                    }
                )
                continue

            if action == "UPDATE_EXISTING":
                cid = uuid.UUID(out["target_company_id"])
                company = session.get(Company, cid)
                assert company is not None
                prev_status = repo.mark_in_progress(session, company, dry_run=dry_run)
                bundle: CompanyEnrichmentBundle = out["bundle"]
                outcome = repo.apply_bundle(
                    session,
                    company,
                    bundle,
                    run_id=run_id,
                    previous_status=prev_status,
                    dry_run=dry_run,
                    diagnostics=out["diagnostics"],
                )
                if not dry_run:
                    for r in _build_deepseek_evidence_rows(cid, inspected_objs):
                        session.add(r)
                    session.commit()
                updated_existing_reports.append(
                    {
                        "company_id": str(cid),
                        "company_name": company.company_name,
                        "json_company_name": out["json_company_name"],
                        "match_kind": out["match_kind"],
                        "previous_status": prev_status,
                        "status": outcome["status"],
                        "fields_updated": outcome["fields_updated"],
                        "proposed_careers_url": outcome["proposed_values"]["careers_url"],
                        "proposed_ats_provider": outcome["proposed_values"]["ats_provider"],
                        "proposed_ats_identifier": outcome["proposed_values"]["ats_identifier"],
                    }
                )
                continue

            # New company insertion (either verified-flow or NEEDS_MANUAL_REVIEW)
            cname = out["target_company_name"]
            site = out.get("verified_website")
            if site and site in used_websites:
                site = None
            new_comp = _make_new_company_orm(cname, site, inspected_objs)
            # Ensure deterministic UUID never collides with existing PK
            if session.get(Company, new_comp.company_id) is not None:
                new_comp.company_id = uuid.uuid5(uuid.NAMESPACE_URL, f"deepseek-name:{cname.lower()}")

            if site:
                used_websites.add(site)

            if action == "INSERT_NEW_MANUAL_REVIEW":
                if not dry_run:
                    session.add(new_comp)
                    session.flush()
                    session.add(
                        CompanyEnrichment(
                            enrichment_id=uuid.uuid4(),
                            company_id=new_comp.company_id,
                            enrichment_status=EnrichmentStatus.NEEDS_MANUAL_REVIEW.value,
                            last_attempted_at=datetime.now(timezone.utc),
                            needs_manual_review_reason=out["needs_manual_review_reason"],
                        )
                    )
                    for r in _build_deepseek_evidence_rows(new_comp.company_id, inspected_objs):
                        session.add(r)
                    session.add(
                        EnrichmentAuditLog(
                            audit_id=uuid.uuid4(),
                            company_id=new_comp.company_id,
                            run_id=run_id,
                            action="deepseek_ingest",
                            previous_status=None,
                            new_status=EnrichmentStatus.NEEDS_MANUAL_REVIEW.value,
                            fields_updated=[],
                            fields_skipped=["all: requires manual review"],
                            error_message=out["needs_manual_review_reason"],
                            duration_ms=out["duration_ms"],
                            dry_run=False,
                        )
                    )
                    session.commit()
                inserted_new_reports.append(
                    {
                        "company_id": str(new_comp.company_id),
                        "company_name": cname,
                        "website": None,
                        "status": EnrichmentStatus.NEEDS_MANUAL_REVIEW.value,
                        "fields_updated": [],
                        "careers_url": None,
                        "ats_provider": "Unknown",
                        "ats_identifier": None,
                        "reason": out["needs_manual_review_reason"],
                    }
                )
                continue

            # INSERT_NEW_VERIFIED_FLOW
            bundle = out["bundle"]
            bundle.company_id = new_comp.company_id
            if not dry_run:
                try:
                    session.add(new_comp)
                    session.flush()
                    session.add(
                        CompanyEnrichment(
                            enrichment_id=uuid.uuid4(),
                            company_id=new_comp.company_id,
                            enrichment_status=EnrichmentStatus.IN_PROGRESS.value,
                            last_attempted_at=datetime.now(timezone.utc),
                        )
                    )
                    session.flush()
                    outcome = repo.apply_bundle(
                        session,
                        new_comp,
                        bundle,
                        run_id=run_id,
                        previous_status=None,
                        dry_run=False,
                        diagnostics=out["diagnostics"],
                    )
                    for r in _build_deepseek_evidence_rows(new_comp.company_id, inspected_objs):
                        session.add(r)
                    session.commit()
                except Exception:
                    session.rollback()
                    raise
                inserted_new_reports.append(
                    {
                        "company_id": str(new_comp.company_id),
                        "company_name": cname,
                        "website": site,
                        "status": outcome["status"],
                        "fields_updated": outcome["fields_updated"],
                        "careers_url": outcome["proposed_values"]["careers_url"],
                        "ats_provider": outcome["proposed_values"]["ats_provider"],
                        "ats_identifier": outcome["proposed_values"]["ats_identifier"],
                    }
                )
            else:
                # Dry-run simulation without modifying DB
                inserted_new_reports.append(
                    {
                        "company_id": str(new_comp.company_id),
                        "company_name": cname,
                        "website": site,
                        "status": out["proposed_status"],
                        "fields_updated": [],
                        "careers_url": out["careers_url"],
                        "ats_provider": out["ats_provider"],
                        "ats_identifier": out["ats_identifier"],
                        "reason": out.get("needs_manual_review_reason") or out.get("error_message"),
                    }
                )

        snapshot_after = capture_persisted_snapshot(session)
        integrity_check = verify_sqlite_integrity(session) if cfg.is_sqlite else {"passed": True}

    # Aggregate proposed counts & URL inspection summary
    proposed_status_counts = Counter(
        [r["status"] for r in updated_existing_reports]
        + [r["status"] for r in inserted_new_reports]
        + [EnrichmentStatus.NEEDS_MANUAL_REVIEW.value for _ in skipped_ambiguous_reports]
    )
    all_inspected_flat = [iu for item in parsed_entries for iu in item["inspected"]]
    url_category_counts = Counter(iu.url_category for iu in all_inspected_flat)
    ats_hints_identified = [
        {
            "company_name": item["json_company_name"],
            "ats_provider": iu.ats_provider,
            "ats_label": iu.ats_label,
            "ats_identifier": iu.ats_identifier,
            "workday_tenant": iu.workday_tenant,
            "workday_site_id": iu.workday_site_id,
            "oracle_host": iu.oracle_host,
            "oracle_site_id": iu.oracle_site_id,
            "public_api_endpoint": iu.public_api_endpoint,
            "url": iu.application_url_original,
        }
        for item in parsed_entries
        for iu in item["inspected"]
        if iu.ats_provider != "Unknown"
    ]

    # Live verified careers & ATS summary
    live_careers_verified = [
        r for r in updated_existing_reports if r.get("proposed_careers_url")
    ] + [r for r in inserted_new_reports if r.get("careers_url")]
    live_ats_verified = [
        r for r in updated_existing_reports if r.get("proposed_ats_provider") not in (None, "Unknown")
    ] + [r for r in inserted_new_reports if r.get("ats_provider") not in (None, "Unknown")]

    # Comparison with previous full-registry dry-run audit
    previous_audit_comparison: dict[str, Any] = {}
    if previous_audit_path and previous_audit_path.exists():
        prev_data = json.loads(previous_audit_path.read_text(encoding="utf-8"))
        prev_by_name = {
            c["company_name"]: c for c in prev_data.get("companies", [])
        }
        prev_run_status = prev_data.get("sections", {}).get("E_current_run_status_counts", {}).get("by_run_status", {})
        matched_diffs: list[dict[str, Any]] = []
        for r in updated_existing_reports:
            prev_c = prev_by_name.get(r["company_name"])
            if prev_c:
                matched_diffs.append(
                    {
                        "company_name": r["company_name"],
                        "prev_dryrun_status": prev_c.get("run_status"),
                        "prev_dryrun_careers": prev_c.get("proposed_values", {}).get("careers_url"),
                        "prev_dryrun_ats": prev_c.get("proposed_values", {}).get("ats_provider"),
                        "current_status": r["status"],
                        "current_careers": r["proposed_careers_url"],
                        "current_ats": r["proposed_ats_provider"],
                    }
                )
        previous_audit_comparison = {
            "previous_audit_file": str(previous_audit_path),
            "previous_dryrun_persisted": prev_data.get("dry_run_persisted", False),
            "previous_dryrun_status_counts": prev_run_status,
            "matched_company_comparisons": matched_diffs,
        }

    return {
        "run_id": str(run_id),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "dry_run": dry_run,
        "backup_path": str(backup_path) if backup_path else None,
        "input_summary": {
            "source_json_path": str(json_path),
            "metadata_unique_companies": metadata.get("unique_companies"),
            "metadata_company_url_mappings": metadata.get("company_url_mappings"),
            "metadata_unique_normalized_urls": metadata.get("unique_normalized_application_urls"),
            "actual_parsed_company_entries": len(raw_companies),
            "actual_parsed_applications": len(all_inspected_flat),
            "existing_company_matches": len(updated_existing_reports),
            "genuinely_new_candidates": len(inserted_new_reports),
            "ambiguous_existing_overlaps_skipped": len(skipped_ambiguous_reports),
            "in_json_duplicate_names": in_json_duplicates,
            "url_category_counts": dict(url_category_counts),
        },
        "ambiguous_and_duplicate_records": ambiguous_records,
        "url_ats_hints": ats_hints_identified,
        "verification_summary": {
            "proposed_status_counts": dict(proposed_status_counts),
            "live_careers_urls_verified_count": len(live_careers_verified),
            "live_ats_identified_count": len(live_ats_verified),
        },
        "updated_existing_companies": updated_existing_reports,
        "inserted_new_companies": inserted_new_reports,
        "skipped_ambiguous_overlaps": skipped_ambiguous_reports,
        "persisted_snapshot_before": snapshot_before,
        "persisted_snapshot_after": snapshot_after,
        "database_unchanged": snapshot_before == snapshot_after if dry_run else False,
        "sqlite_integrity": integrity_check,
        "previous_audit_comparison": previous_audit_comparison,
    }


def write_deepseek_integration_report(
    payload: dict[str, Any],
    *,
    output_dir: Path | None = None,
    timestamp: str | None = None,
) -> dict[str, str]:
    """Write JSON and human-readable TXT reports for the DeepSeek integration run."""
    out_dir = output_dir or (PROJECT_ROOT / "reports")
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = timestamp or datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    mode_tag = "dryrun" if payload.get("dry_run") else "applied"
    json_path = out_dir / f"deepseek_integration_{mode_tag}_{ts}.json"
    txt_path = out_dir / f"deepseek_integration_{mode_tag}_{ts}.txt"

    json_path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")

    inp = payload["input_summary"]
    ver = payload["verification_summary"]
    before_s = payload["persisted_snapshot_before"]["stats"]
    after_s = payload["persisted_snapshot_after"]["stats"]
    lines = [
        "=" * 88,
        f"DEEPSEEK DISCOVERY INTEGRATION REPORT ({'DRY-RUN' if payload['dry_run'] else 'APPLIED'})",
        "=" * 88,
        f"Generated at : {payload['generated_at']}",
        f"Run ID       : {payload['run_id']}",
        f"Dry-run      : {payload['dry_run']}",
        f"Backup Path  : {payload.get('backup_path')}",
        "",
        "1. INPUT PARSING & MATCHING SUMMARY",
        f"  Metadata unique_companies      : {inp['metadata_unique_companies']}",
        f"  Actual parsed company entries  : {inp['actual_parsed_company_entries']}",
        f"  Actual parsed applications     : {inp['actual_parsed_applications']}",
        f"  Existing company matches       : {inp['existing_company_matches']}",
        f"  Genuinely new company inserts  : {inp['genuinely_new_candidates']}",
        f"  Ambiguous overlaps skipped     : {inp['ambiguous_existing_overlaps_skipped']}",
        f"  URL categories                 : {json.dumps(inp['url_category_counts'])}",
        "",
        "2. VERIFICATION OUTCOMES (CURRENT RUN)",
        f"  Proposed/run status counts     : {json.dumps(ver['proposed_status_counts'])}",
        f"  Live careers URLs verified     : {ver['live_careers_urls_verified_count']}",
        f"  Live ATS identified            : {ver['live_ats_identified_count']}",
        "",
        "3. PERSISTED DATABASE SNAPSHOT (BEFORE -> AFTER)",
        f"  Total companies                : {before_s['total_companies']} -> {after_s['total_companies']}",
        f"  VERIFIED                       : {before_s['verified']} -> {after_s['verified']}",
        f"  PARTIALLY_VERIFIED             : {before_s['partially_verified']} -> {after_s['partially_verified']}",
        f"  PENDING                        : {before_s['pending']} -> {after_s['pending']}",
        f"  FAILED                         : {before_s['failed']} -> {after_s['failed']}",
        f"  NEEDS_MANUAL_REVIEW            : {before_s['needs_manual_review']} -> {after_s['needs_manual_review']}",
        f"  Evidence rows                  : {payload['persisted_snapshot_before']['evidence_records_total']} -> {payload['persisted_snapshot_after']['evidence_records_total']}",
        f"  Audit log rows                 : {payload['persisted_snapshot_before']['audit_log_count']} -> {payload['persisted_snapshot_after']['audit_log_count']}",
        f"  SQLite integrity passed        : {payload['sqlite_integrity'].get('passed')}",
        "",
        "4. EXISTING COMPANY MATCHES",
    ]
    for r in payload["updated_existing_companies"]:
        lines.append(
            f"  - {r['company_name']} [{r['match_kind']}]: {r['previous_status']} -> {r['status']} | "
            f"careers={r['proposed_careers_url']} | ats={r['proposed_ats_provider']} ({r['proposed_ats_identifier']})"
        )
    lines.append("")
    lines.append("5. NEWLY INSERTED / CANDIDATE COMPANIES")
    for r in payload["inserted_new_companies"]:
        lines.append(
            f"  - {r['company_name']}: status={r['status']} | website={r['website']} | "
            f"careers={r['careers_url']} | ats={r['ats_provider']} ({r['ats_identifier']})"
        )
    lines.append("")
    lines.append("6. SKIPPED AMBIGUOUS OVERLAPS")
    for r in payload["skipped_ambiguous_overlaps"]:
        lines.append(f"  - {r['json_company_name']} (candidate={r['candidate_existing_name']}): {r['reason']}")

    prev_cmp = payload.get("previous_audit_comparison") or {}
    if prev_cmp:
        lines.append("")
        lines.append("7. COMPARISON WITH PREVIOUS FULL-REGISTRY AUDIT (DRY-RUN)")
        lines.append(f"  Previous audit file     : {prev_cmp.get('previous_audit_file')}")
        lines.append(f"  Previous dry-run counts : {json.dumps(prev_cmp.get('previous_dryrun_status_counts', {}))}")
        for m in prev_cmp.get("matched_company_comparisons", []):
            lines.append(
                f"  - {m['company_name']}: prev={m['prev_dryrun_status']} (ats={m['prev_dryrun_ats']}) "
                f"-> current={m['current_status']} (ats={m['current_ats']})"
            )

    txt_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"json_path": str(json_path), "txt_path": str(txt_path)}
