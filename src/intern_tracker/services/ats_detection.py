"""ATS provider, verified board identifier, and job-source type detection service."""

from __future__ import annotations

import json
import re
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from intern_tracker.http import AsyncHttpClient
from intern_tracker.logging_config import get_logger
from intern_tracker.schemas.enrichment import (
    ATSDetectionResult,
    ConfidenceLevel,
    FieldEvidenceRecord,
    VerificationStatus,
)
from intern_tracker.services.careers_discovery import extract_secondary_recruitment_links

logger = get_logger("ats_detection")

GREENHOUSE_PATTERNS = (
    re.compile(r"https?://(?:job-)?boards\.greenhouse\.io/(?:embed/job_board\?for=)?([A-Za-z0-9_-]+)", re.I),
    re.compile(r"https?://boards-api\.greenhouse\.io/v1/boards/([A-Za-z0-9_-]+)", re.I),
)
LEVER_PATTERNS = (
    re.compile(r"https?://jobs\.lever\.co/([A-Za-z0-9_-]+)", re.I),
    re.compile(r"https?://api\.lever\.co/v0/postings/([A-Za-z0-9_-]+)", re.I),
)
ASHBY_PATTERNS = (
    re.compile(r"https?://jobs\.ashbyhq\.com/([A-Za-z0-9_.-]+)", re.I),
    re.compile(r"https?://api\.ashbyhq\.com/posting-api/job-board/([A-Za-z0-9_.-]+)", re.I),
)
SMARTRECRUITERS_PATTERNS = (
    re.compile(r"https?://jobs\.smartrecruiters\.com/([A-Za-z0-9_.-]+)", re.I),
    re.compile(r"https?://api\.smartrecruiters\.com/v1/companies/([A-Za-z0-9_.-]+)", re.I),
)
RECRUITEE_PATTERN = re.compile(r"https?://([A-Za-z0-9_-]+)\.recruitee\.com", re.I)
WORKDAY_PATTERN = re.compile(r"https?://([A-Za-z0-9_-]+)\.wd\d+\.myworkdayjobs\.com(?:/[^\"'\s<>]+)?", re.I)
ORACLE_SITE_PATTERN = re.compile(
    r"https?://[^\"'\s<>]+/en/sites/([A-Za-z0-9_-]+)/jobs", re.I
)
ORACLE_CLOUD_PATTERN = re.compile(
    r"https?://([A-Za-z0-9_.-]+)\.oraclecloud\.com/(?:hcmUI/CandidateExperience|hcmRestApi)?", re.I
)
TALEO_PATTERN = re.compile(r"https?://([A-Za-z0-9_-]+)\.taleo\.net", re.I)
ICIMS_PATTERN = re.compile(r"https?://([A-Za-z0-9_-]+)\.icims\.com", re.I)

# Other genuine third-party ATS platforms (stored as ats_provider='Other', exact ats_label in provenance)
THIRD_PARTY_OTHER_ATS: list[tuple[str, re.Pattern[str]]] = [
    ("Polymer", re.compile(r"https?://jobs\.polymer\.co/([A-Za-z0-9_-]+)", re.I)),
    ("Eightfold", re.compile(r"https?://([A-Za-z0-9_-]+)\.eightfold\.ai", re.I)),
    ("Workable", re.compile(r"https?://apply\.workable\.com/([A-Za-z0-9_-]+)", re.I)),
    ("Keka", re.compile(r"https?://([A-Za-z0-9_-]+)\.keka\.com/careers", re.I)),
    ("Freshteam", re.compile(r"https?://([A-Za-z0-9_-]+)\.freshteam\.com/jobs", re.I)),
    ("Darwinbox", re.compile(r"https?://([A-Za-z0-9_-]+)\.darwinbox\.(?:in|com)", re.I)),
    ("BambooHR", re.compile(r"https?://([A-Za-z0-9_-]+)\.bamboohr\.com/careers", re.I)),
]

INVALID_TOKENS = {"embed", "v1", "v0", "postings", "jobs", "assets", "static", "js", "css", "en"}


def _first_valid_match(patterns: tuple[re.Pattern[str], ...], haystack: str) -> str | None:
    for pat in patterns:
        for m in pat.finditer(haystack):
            token = m.group(1).strip().strip("/")
            if token and token.lower() not in INVALID_TOKENS:
                return token
    return None


def _collect_searchable_text(
    urls_and_html: list[tuple[str, str]], xhr_urls: list[str] | None = None
) -> str:
    parts: list[str] = []
    if xhr_urls:
        parts.extend(xhr_urls)
    for page_url, html in urls_and_html:
        parts.append(page_url)
        parts.append(html)
        soup = BeautifulSoup(html, "lxml")
        for tag in soup.find_all(["a", "iframe", "script", "link"]):
            for attr in ("href", "src", "data-src", "data-board", "data-gh-board"):
                val = tag.get(attr)
                if val:
                    parts.append(str(val))
    return "\n".join(parts)


def _has_job_posting_jsonld(html: str) -> bool:
    soup = BeautifulSoup(html, "lxml")
    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        raw = script.string or script.get_text()
        if not raw or "JobPosting" not in raw:
            continue
        try:
            parsed = json.loads(raw)
            items = parsed if isinstance(parsed, list) else [parsed]
            for item in items:
                if isinstance(item, dict) and item.get("@type") == "JobPosting":
                    return True
        except json.JSONDecodeError:
            if '"@type"' in raw and "JobPosting" in raw:
                return True
    return False


EXTERNAL_JOB_AGGREGATOR_HOSTS = (
    "linkedin.com",
    "glassdoor.",
    "indeed.",
    "naukri.com",
    "wellfound.com",
    "angel.co",
    "monster.com",
    "ziprecruiter.com",
    "instahyre.com",
    "hirist.",
    "cutshort.io",
)

INFORMATIONAL_CAREER_EXACT_SLUGS = {
    "about",
    "about-us",
    "all-jobs",
    "benefits",
    "blog",
    "browse",
    "campus",
    "careers",
    "company",
    "contact",
    "culture",
    "departments",
    "diversity",
    "early-careers",
    "events",
    "explore",
    "faq",
    "faqs",
    "graduates",
    "hiring-process",
    "inclusion",
    "internships",
    "interview-process",
    "jobs",
    "join-us",
    "joinus",
    "locations",
    "login",
    "news",
    "offices",
    "open-positions",
    "open-roles",
    "openings",
    "opportunities",
    "overview",
    "perks",
    "positions",
    "privacy",
    "search",
    "sign-in",
    "stories",
    "story",
    "students",
    "team",
    "teams",
    "terms",
    "university",
    "values",
    "work-with-us",
}

INFORMATIONAL_CAREER_PREFIXES = (
    "about-",
    "explore-",
    "grow-with-",
    "how-we-",
    "life-at-",
    "meet-",
    "our-",
    "why-",
    "work-at-",
    "working-at-",
)

ROLE_TITLE_HINT_RX = re.compile(
    r"\b(?:"
    r"engineer|developer|programmer|architect|scientist|analyst|designer|researcher|"
    r"intern|internship|sde|sdet|devops|sre|qa|lead|manager|director|specialist|"
    r"consultant|coordinator|administrator|associate|trainee|graduate|recruiter|"
    r"product|software|backend|frontend|full[- ]?stack|data|machine learning|ml|ai|cloud|security"
    r")\b",
    re.I,
)

JOB_ID_TOKEN_RX = re.compile(
    r"(?:req[-_]?[a-z0-9]+|jr[-_]?\d+|\d{2,}|[-_/]\d+\b)",
    re.I,
)

JOB_QUERY_ID_KEYS = {"job", "job_id", "jobid", "gh_jid", "req", "reqid", "requisition", "posting", "role_id", "id"}


def _is_external_job_aggregator_url(href: str) -> bool:
    host = (urlparse(href).netloc or "").lower()
    return any(agg in host for agg in EXTERNAL_JOB_AGGREGATOR_HOSTS)


def _is_external_job_board_link(href: str) -> bool:
    parsed = urlparse(href)
    host = (parsed.netloc or "").lower()
    path = (parsed.path or "").lower()
    if "linkedin.com" in host:
        return "/jobs" in path
    return any(agg in host for agg in EXTERNAL_JOB_AGGREGATOR_HOSTS)


def _is_informational_career_path(path: str) -> bool:
    segments = [seg.lower() for seg in path.split("/") if seg]
    if not segments:
        return True
    last = segments[-1]
    if last in INFORMATIONAL_CAREER_EXACT_SLUGS:
        return True
    if any(last.startswith(pref) for pref in INFORMATIONAL_CAREER_PREFIXES):
        return True
    return False


def _has_verified_custom_job_listings(html: str) -> bool:
    """Require genuine on-site job listing evidence, not culture subpages or LinkedIn redirects."""
    if _has_job_posting_jsonld(html):
        return True
    soup = BeautifulSoup(html, "lxml")
    if "no open roles" in soup.get_text(" ").lower():
        return False

    # Exclude navigation header/footer links so site-wide menus don't masquerade as job cards
    distinct_job_hrefs: set[str] = set()
    distinct_apply_hrefs: set[str] = set()

    for a in soup.find_all("a", href=True):
        if a.find_parent(["nav", "header", "footer"]) is not None:
            # Skip purely informational header/footer links unless href has an explicit req/job ID
            href_check = str(a["href"]).strip().lower()
            if not JOB_ID_TOKEN_RX.search(href_check):
                continue

        href_raw = str(a["href"]).strip()
        if not href_raw or href_raw.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        if _is_external_job_aggregator_url(href_raw):
            continue

        parsed = urlparse(href_raw)
        path_l = (parsed.path or "").lower()
        query_l = (parsed.query or "").lower()
        text = " ".join(a.get_text(" ").split()).lower()

        if _is_informational_career_path(path_l):
            continue

        is_apply_cta = text in {"apply", "apply now", "view role", "view job", "apply for this job"}
        has_job_path = bool(
            re.search(
                r"/(?:jobs?|careers?|positions?|openings?|roles?|vacancies?|requisitions?)/[a-z0-9_.-]{3,}",
                path_l,
            )
        )
        has_query_job_id = any(f"{k}=" in query_l for k in JOB_QUERY_ID_KEYS)
        has_id_token = bool(JOB_ID_TOKEN_RX.search(path_l)) or has_query_job_id
        has_role_title = bool(ROLE_TITLE_HINT_RX.search(text))

        if (has_job_path or has_query_job_id) and (has_id_token or has_role_title or is_apply_cta):
            distinct_job_hrefs.add(href_raw)
        if is_apply_cta and (has_job_path or has_id_token or not path_l.endswith("/")):
            distinct_apply_hrefs.add(href_raw)

    return (
        len(distinct_job_hrefs) >= 2
        or (len(distinct_job_hrefs) >= 1 and len(distinct_apply_hrefs) >= 1)
        or len(distinct_apply_hrefs) >= 2
    )


def _find_external_job_board_links(pages_checked: list[tuple[str, str]]) -> list[str]:
    found: list[str] = []
    for _, page_html in pages_checked:
        soup = BeautifulSoup(page_html, "lxml")
        for a in soup.find_all("a", href=True):
            href = str(a["href"]).strip()
            if href.startswith(("http://", "https://")) and _is_external_job_board_link(href):
                if href not in found:
                    found.append(href)
    return found


class ATSDetectionService:
    """Identifies ATS provider, verified board identifier, and job source type."""

    def __init__(self, http_client: AsyncHttpClient) -> None:
        self.http = http_client

    async def detect(
        self,
        careers_url: str | None,
        html: str | None,
        xhr_urls: list[str] | None = None,
    ) -> ATSDetectionResult:
        if not careers_url or not html:
            return ATSDetectionResult(
                ats_provider="Unknown",
                ats_label="Unknown",
                job_source_type="Unknown",
                job_source_label="Unknown",
                needs_manual_review=True,
                notes="Cannot detect ATS without a verified careers page",
            )

        pages_checked: list[tuple[str, str]] = [(careers_url, html)]
        # Follow up to 2 high-signal secondary links (e.g. /all-jobs, /sites/CX_1/jobs, or a job detail page)
        for sec_url in extract_secondary_recruitment_links(careers_url, html)[:2]:
            sec_resp = await self.http.get(sec_url)
            if sec_resp.ok and sec_resp.text:
                pages_checked.append((sec_resp.final_url, sec_resp.text))

        searchable = _collect_searchable_text(pages_checked, xhr_urls)

        # 1. Public-API supported ATS providers
        gh_token = _first_valid_match(GREENHOUSE_PATTERNS, searchable)
        if gh_token:
            return await self._verify_public_api(
                provider="Greenhouse",
                label="Greenhouse",
                identifier=gh_token,
                api_url=f"https://boards-api.greenhouse.io/v1/boards/{gh_token}/jobs?content=true",
                source_url=careers_url,
            )

        lever_token = _first_valid_match(LEVER_PATTERNS, searchable)
        if lever_token:
            return await self._verify_public_api(
                provider="Lever",
                label="Lever",
                identifier=lever_token,
                api_url=f"https://api.lever.co/v0/postings/{lever_token}?mode=json",
                source_url=careers_url,
            )

        ashby_token = _first_valid_match(ASHBY_PATTERNS, searchable)
        if ashby_token:
            return await self._verify_public_api(
                provider="Ashby",
                label="Ashby",
                identifier=ashby_token,
                api_url=f"https://api.ashbyhq.com/posting-api/job-board/{ashby_token}",
                source_url=careers_url,
            )

        sr_token = _first_valid_match(SMARTRECRUITERS_PATTERNS, searchable)
        if sr_token:
            return await self._verify_public_api(
                provider="SmartRecruiters",
                label="SmartRecruiters",
                identifier=sr_token,
                api_url=f"https://api.smartrecruiters.com/v1/companies/{sr_token}/postings",
                source_url=careers_url,
            )

        recruitee_match = RECRUITEE_PATTERN.search(searchable)
        if recruitee_match:
            token = recruitee_match.group(1)
            return await self._verify_public_api(
                provider="Recruitee",
                label="Recruitee",
                identifier=token,
                api_url=f"https://{token}.recruitee.com/api/offers",
                source_url=careers_url,
            )

        # 2. Oracle Recruiting (e.g. oraclecloud.com + /sites/CX_1/jobs)
        oracle_cloud_match = ORACLE_CLOUD_PATTERN.search(searchable)
        oracle_site_match = ORACLE_SITE_PATTERN.search(searchable)
        if oracle_cloud_match or oracle_site_match:
            ident = (
                oracle_site_match.group(1)
                if oracle_site_match
                else (oracle_cloud_match.group(1) if oracle_cloud_match else None)
            )
            evidence_url = next(
                (u for u, _ in pages_checked if "/sites/" in u or "oraclecloud" in u),
                careers_url,
            )
            return self._build_detected_result(
                provider="Oracle",
                label="Oracle Recruiting",
                identifier=ident,
                job_source_type="HTML",
                job_source_label="HTML",
                source_url=evidence_url,
                confidence=ConfidenceLevel.HIGH,
                verification=VerificationStatus.VERIFIED,
                notes="Detected Oracle Recruiting Cloud portal markers",
            )

        # 3. Other enterprise ATS (Workday, Taleo, iCIMS)
        enterprise_checks: list[tuple[re.Pattern[str], str, str, str, str]] = [
            (WORKDAY_PATTERN, "Workday", "Workday", "Browser", "Browser automation"),
            (TALEO_PATTERN, "Taleo", "Taleo", "HTML", "HTML"),
            (ICIMS_PATTERN, "iCIMS", "iCIMS", "HTML", "HTML"),
        ]
        for pattern, db_enum, display_label, jst, jsl in enterprise_checks:
            matches = list(pattern.finditer(searchable))
            if matches:
                # Prefer APAC/India/global regional portals when multiple regional tenants appear
                chosen = next(
                    (
                        m
                        for m in matches
                        if any(reg in m.group(1).lower() for reg in ("apac", "india", "global"))
                    ),
                    matches[0],
                )
                ident = chosen.group(1)
                evidence_url = next((u for u, h in pages_checked if pattern.search(u + "\n" + h)), careers_url)
                return self._build_detected_result(
                    provider=db_enum,
                    label=display_label,
                    identifier=ident,
                    job_source_type=jst,
                    job_source_label=jsl,
                    source_url=evidence_url,
                    confidence=ConfidenceLevel.HIGH,
                    verification=VerificationStatus.VERIFIED,
                    notes=f"Detected {display_label} portal ({ident})",
                )

        # 4. Identified third-party ATS outside primary enum (e.g. Polymer, Eightfold, Keka, Workable)
        for label, pat in THIRD_PARTY_OTHER_ATS:
            m = pat.search(searchable)
            if m:
                ident = m.group(1)
                evidence_url = next((u for u, h in pages_checked if pat.search(u + "\n" + h)), careers_url)
                return self._build_detected_result(
                    provider="Other",
                    label=label,
                    identifier=ident,
                    job_source_type="HTML",
                    job_source_label="HTML",
                    source_url=evidence_url,
                    confidence=ConfidenceLevel.HIGH,
                    verification=VerificationStatus.VERIFIED,
                    notes=f"Identified third-party ATS '{label}' (board '{ident}'); mapped to DB enum 'Other'",
                )

        # 5. Verified Custom careers platform (only when real job listings/JSON-LD are present; NO fabricated identifier!)
        for page_url, page_html in pages_checked:
            if _has_job_posting_jsonld(page_html):
                return self._build_detected_result(
                    provider="Other",
                    label="Custom careers platform",
                    identifier=None,
                    job_source_type="JSON",
                    job_source_label="JSON",
                    source_url=page_url,
                    confidence=ConfidenceLevel.HIGH,
                    verification=VerificationStatus.VERIFIED,
                    notes="Verified custom careers platform exposing JobPosting JSON-LD (no third-party ATS)",
                )

        for page_url, page_html in pages_checked:
            if _has_verified_custom_job_listings(page_html):
                return self._build_detected_result(
                    provider="Other",
                    label="Custom careers platform",
                    identifier=None,
                    job_source_type="HTML",
                    job_source_label="HTML",
                    source_url=page_url,
                    confidence=ConfidenceLevel.MEDIUM,
                    verification=VerificationStatus.PARTIALLY_VERIFIED,
                    notes="Verified custom careers platform with HTML job postings (no third-party ATS detected)",
                )

        external_links = _find_external_job_board_links(pages_checked)
        unknown_note = (
            "Verified careers page did not expose identifiable on-site ATS markers or job listings; "
            f"outbound external job links detected ({external_links[0]})"
            if external_links
            else "Verified careers page did not expose identifiable ATS markers or active job listings"
        )
        return ATSDetectionResult(
            ats_provider="Unknown",
            ats_label="Unknown",
            ats_identifier=None,
            job_source_type="Unknown",
            job_source_label="Unknown",
            needs_manual_review=True,
            notes=unknown_note,
            evidence=[
                FieldEvidenceRecord(
                    field_name="ats_provider",
                    observed_value="Unknown",
                    source_url=careers_url,
                    extraction_method="html_inspection",
                    confidence_level=ConfidenceLevel.LOW,
                    verification_status=VerificationStatus.UNVERIFIED,
                    notes=unknown_note,
                )
            ],
        )

    async def _verify_public_api(
        self,
        provider: str,
        label: str,
        identifier: str,
        api_url: str,
        source_url: str,
    ) -> ATSDetectionResult:
        resp = await self.http.get(api_url)
        if resp.ok and resp.text:
            try:
                payload = json.loads(resp.text)
                return ATSDetectionResult(
                    ats_provider=provider,
                    ats_label=label,
                    ats_identifier=identifier,
                    job_source_type="API",
                    job_source_label="Public API",
                    endpoint_url=api_url,
                    endpoint_verified=True,
                    payload_sample=payload,
                    notes=f"Verified public {label} API endpoint",
                    evidence=[
                        FieldEvidenceRecord(
                            field_name="ats_provider",
                            observed_value=provider,
                            source_url=api_url,
                            extraction_method="public_api_probe",
                            confidence_level=ConfidenceLevel.HIGH,
                            verification_status=VerificationStatus.VERIFIED,
                            notes=f"HTTP {resp.status_code} valid JSON from {label}",
                        ),
                        FieldEvidenceRecord(
                            field_name="ats_identifier",
                            observed_value=identifier,
                            source_url=api_url,
                            extraction_method="public_api_probe",
                            confidence_level=ConfidenceLevel.HIGH,
                            verification_status=VerificationStatus.VERIFIED,
                        ),
                        FieldEvidenceRecord(
                            field_name="job_source_type",
                            observed_value="API",
                            source_url=api_url,
                            extraction_method="public_api_probe",
                            confidence_level=ConfidenceLevel.HIGH,
                            verification_status=VerificationStatus.VERIFIED,
                            notes="Public API",
                        ),
                    ],
                )
            except json.JSONDecodeError:
                pass

        return self._build_detected_result(
            provider=provider,
            label=label,
            identifier=identifier,
            job_source_type="HTML" if not resp.blocked_reason else "Unknown",
            job_source_label="HTML" if not resp.blocked_reason else "Unknown",
            source_url=source_url,
            confidence=ConfidenceLevel.MEDIUM,
            verification=VerificationStatus.PARTIALLY_VERIFIED,
            notes=resp.blocked_reason or f"Detected {label} token '{identifier}', public API probe did not return JSON",
        )

    @staticmethod
    def _build_detected_result(
        provider: str,
        label: str,
        identifier: str | None,
        job_source_type: str,
        job_source_label: str,
        source_url: str,
        confidence: ConfidenceLevel,
        verification: VerificationStatus,
        notes: str,
    ) -> ATSDetectionResult:
        evidence = [
            FieldEvidenceRecord(
                field_name="ats_provider",
                observed_value={"ats_provider": provider, "ats_label": label},
                source_url=source_url,
                extraction_method="html_inspection",
                confidence_level=confidence,
                verification_status=verification,
                notes=notes,
            ),
            FieldEvidenceRecord(
                field_name="job_source_type",
                observed_value={"job_source_type": job_source_type, "job_source_label": job_source_label},
                source_url=source_url,
                extraction_method="html_inspection",
                confidence_level=confidence,
                verification_status=verification,
            ),
        ]
        if identifier:
            evidence.append(
                FieldEvidenceRecord(
                    field_name="ats_identifier",
                    observed_value=identifier,
                    source_url=source_url,
                    extraction_method="html_inspection",
                    confidence_level=confidence,
                    verification_status=verification,
                )
            )
        return ATSDetectionResult(
            ats_provider=provider,
            ats_label=label,
            ats_identifier=identifier,
            job_source_type=job_source_type,
            job_source_label=job_source_label,
            endpoint_verified=False,
            needs_manual_review=(provider == "Unknown"),
            notes=notes,
            evidence=evidence,
        )
