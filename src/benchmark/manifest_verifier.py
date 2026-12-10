"""Official careers URL validation, same-bucket replacements, and review writer (read-only)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup

from benchmark.config import BENCHMARK_USER_AGENT, DEFAULT_MANIFEST_REVIEW_PATH
from benchmark.schemas import BenchmarkManifest

ALLOWED_VERIFICATION_STATUSES = frozenset(
    {
        "VERIFIED_OFFICIAL_CAREERS",
        "VERIFIED_OFFICIAL_JOB_BOARD",
        "UNVERIFIED",
        "NOT_FOUND",
        "BLOCKED",
        "MANUAL_REVIEW_REQUIRED",
    }
)

ATS_URL_DOMAINS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "Greenhouse",
        (
            "boards.greenhouse.io",
            "job-boards.greenhouse.io",
            "job-boards.eu.greenhouse.io",
            "boards-api.greenhouse.io",
        ),
    ),
    ("Lever", ("jobs.lever.co", "api.lever.co")),
    ("Ashby", ("jobs.ashbyhq.com", "api.ashbyhq.com")),
    ("Workday", ("myworkdayjobs.com", "myworkday.com")),
    ("Oracle", ("oraclecloud.com", "taleo.net")),
    ("iCIMS", ("icims.com",)),
    ("SmartRecruiters", ("jobs.smartrecruiters.com", "careers.smartrecruiters.com")),
    ("Polymer", ("jobs.polymer.co",)),
    ("Jobvite", ("jobs.jobvite.com",)),
    ("Gem", ("jobs.gem.com",)),
    ("SuccessFactors", ("successfactors.com", "successfactors.eu")),
    ("Eightfold", ("eightfold.ai",)),
    ("Phenom", ("phenompeople.com",)),
    ("Workable", ("apply.workable.com",)),
    ("Rippling", ("ats.rippling.com",)),
)

_NON_CAREER_PATH_HINTS = (
    "/about",
    "/what-we-do",
    "/investor",
    "/ir/",
    "/blog",
    "/press",
    "/news",
    "/product",
    "/pricing",
    "/contact",
    "/legal",
    "/privacy",
    "/terms",
    "/lander",
)
_CAREER_PATH_HINTS = (
    "career",
    "careers",
    "jobs",
    "join",
    "hiring",
    "work-with-us",
    "opportunities",
    "openings",
    "talent",
    "lifeat",
    "people",
)
_CAREER_TEXT_KEYWORDS = (
    "open positions",
    "open roles",
    "current openings",
    "view jobs",
    "search jobs",
    "join our team",
    "careers at",
    "life at",
    "work with us",
    "engineering",
    "intern",
    "full-time",
    "apply now",
    "job openings",
    "we're hiring",
    "we are hiring",
    "explore roles",
)
_BLOCK_MARKERS = (
    "captcha",
    "cf-chl",
    "cf-turnstile",
    "just a moment...",
    "verify you are human",
    "attention required",
    "vercel security checkpoint",
    "access denied",
)


@dataclass(frozen=True)
class CareersVerificationResult:
    """Structured result from official careers URL verification."""

    official_careers_url: str | None
    careers_url_final: str | None
    careers_url_verified: bool
    careers_url_verification_method: str
    careers_url_evidence: str
    careers_url_verification_status: str


def detect_ats_from_url(url: str | None) -> str | None:
    """Return canonical ATS name if the URL points directly to a known ATS host."""
    if not url:
        return None
    low = url.lower()
    for provider, domains in ATS_URL_DOMAINS:
        if any(dom in low for dom in domains):
            return provider
    return None


def is_generic_non_career_url(url: str | None, website: str | None = None) -> tuple[bool, str | None]:
    """Reject homepages, product/investor/blog/about pages masquerading as careers pages."""
    if not url:
        return True, "Missing URL"
    pu = urlparse(url)
    host = (pu.netloc or "").lower().split(":")[0].removeprefix("www.")
    path = (pu.path or "/").rstrip("/").lower()

    if detect_ats_from_url(url) or host.startswith(("careers.", "jobs.", "talent.", "recruit.")):
        return False, None

    if any(bad in path for bad in _NON_CAREER_PATH_HINTS) and not any(
        good in path for good in _CAREER_PATH_HINTS
    ):
        return True, f"Rejected non-careers path: {url}"

    if website:
        pw = urlparse(website if "://" in website else f"https://{website}")
        w_host = (pw.netloc or "").lower().split(":")[0].removeprefix("www.")
        if host == w_host and path in ("", "/en", "/en-us", "/en-in", "/in"):
            return True, f"Rejected generic company homepage: {url}"
    elif path == "":
        return True, f"Rejected root homepage without careers path/subdomain: {url}"

    return False, None


def assess_careers_page(
    *,
    requested_url: str,
    final_url: str,
    http_status: int | None,
    body_text: str,
    website: str | None = None,
    method: str = "http_get_redirect_check",
) -> CareersVerificationResult:
    """Classify an HTTP response as an official careers URL or reject it cleanly."""
    if http_status in (401, 403, 429):
        return CareersVerificationResult(
            official_careers_url=requested_url,
            careers_url_final=final_url,
            careers_url_verified=False,
            careers_url_verification_method=method,
            careers_url_evidence=f"HTTP {http_status} access restriction at {final_url}",
            careers_url_verification_status="BLOCKED",
        )
    if http_status is None or http_status >= 400:
        return CareersVerificationResult(
            official_careers_url=requested_url,
            careers_url_final=final_url,
            careers_url_verified=False,
            careers_url_verification_method=method,
            careers_url_evidence=f"HTTP {http_status or 'transport_error'} at {final_url}",
            careers_url_verification_status="NOT_FOUND",
        )

    low_head = (body_text or "")[:30000].lower()
    if any(marker in low_head for marker in _BLOCK_MARKERS) and len(body_text or "") < 35000:
        return CareersVerificationResult(
            official_careers_url=requested_url,
            careers_url_final=final_url,
            careers_url_verified=False,
            careers_url_verification_method=method,
            careers_url_evidence=f"Anti-bot/CAPTCHA challenge page at {final_url}",
            careers_url_verification_status="BLOCKED",
        )

    is_generic, reject_reason = is_generic_non_career_url(final_url, website=website)
    if is_generic:
        return CareersVerificationResult(
            official_careers_url=None,
            careers_url_final=final_url,
            careers_url_verified=False,
            careers_url_verification_method=method,
            careers_url_evidence=reject_reason or f"Non-careers destination: {final_url}",
            careers_url_verification_status="UNVERIFIED",
        )

    soup = BeautifulSoup((body_text or "")[:150000], "lxml")
    title = soup.title.get_text(" ", strip=True)[:120] if soup.title else ""
    visible = soup.get_text(" ", strip=True)[:15000].lower()
    title_low = title.lower()
    kw_hits = [k for k in _CAREER_TEXT_KEYWORDS if k in visible or k in title_low]

    if detect_ats_from_url(final_url):
        return CareersVerificationResult(
            official_careers_url=requested_url,
            careers_url_final=final_url,
            careers_url_verified=True,
            careers_url_verification_method=method,
            careers_url_evidence=f"HTTP {http_status} official job board ({final_url}, title={title!r})",
            careers_url_verification_status="VERIFIED_OFFICIAL_JOB_BOARD",
        )

    path_low = (urlparse(final_url).path or "").lower()
    host_low = (urlparse(final_url).netloc or "").lower()
    has_career_url = any(k in host_low or k in path_low for k in _CAREER_PATH_HINTS)
    has_career_title = any(
        k in title_low for k in ("career", "careers", "jobs", "hiring", "join", "work at", "life at")
    )

    if (has_career_url or has_career_title) and (kw_hits or has_career_title):
        return CareersVerificationResult(
            official_careers_url=requested_url,
            careers_url_final=final_url,
            careers_url_verified=True,
            careers_url_verification_method=method,
            careers_url_evidence=(
                f"HTTP {http_status} at {final_url}; title={title!r}; "
                f"signals={','.join(kw_hits[:4]) or 'title_match'}"
            ),
            careers_url_verification_status="VERIFIED_OFFICIAL_CAREERS",
        )

    if len(visible) < 120 or not title:
        return CareersVerificationResult(
            official_careers_url=requested_url,
            careers_url_final=final_url,
            careers_url_verified=False,
            careers_url_verification_method=method,
            careers_url_evidence=(
                f"HTTP {http_status} minimal/SPA HTML shell without static careers content at {final_url}"
            ),
            careers_url_verification_status="MANUAL_REVIEW_REQUIRED",
        )

    return CareersVerificationResult(
        official_careers_url=None,
        careers_url_final=final_url,
        careers_url_verified=False,
        careers_url_verification_method=method,
        careers_url_evidence=f"Insufficient careers evidence at {final_url} (title={title!r})",
        careers_url_verification_status="UNVERIFIED",
    )


def verify_careers_url_http(
    candidate_urls: list[str],
    *,
    website: str | None = None,
    transport: httpx.BaseTransport | None = None,
    timeout_seconds: float = 10.0,
) -> CareersVerificationResult:
    """Validate candidate official careers URLs with ordinary HTTP GET (no stealth/bypass)."""
    headers = {
        "User-Agent": BENCHMARK_USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
    }
    first_failure: CareersVerificationResult | None = None

    with httpx.Client(headers=headers, timeout=timeout_seconds, transport=transport) as client:
        for url in candidate_urls:
            is_bad, bad_msg = is_generic_non_career_url(url, website=website)
            if is_bad:
                res = CareersVerificationResult(
                    official_careers_url=None,
                    careers_url_final=url,
                    careers_url_verified=False,
                    careers_url_verification_method="rejected_generic_url",
                    careers_url_evidence=bad_msg or "Rejected generic URL",
                    careers_url_verification_status="UNVERIFIED",
                )
                first_failure = first_failure or res
                continue
            try:
                resp = client.get(url, follow_redirects=True)
            except Exception as exc:
                res = CareersVerificationResult(
                    official_careers_url=url,
                    careers_url_final=url,
                    careers_url_verified=False,
                    careers_url_verification_method="http_get_error",
                    careers_url_evidence=f"{type(exc).__name__}: {str(exc)[:140]}",
                    careers_url_verification_status="NOT_FOUND",
                )
                first_failure = first_failure or res
                continue

            assessed = assess_careers_page(
                requested_url=url,
                final_url=str(resp.url),
                http_status=resp.status_code,
                body_text=resp.text,
                website=website,
                method="live_http_get_validated",
            )
            if assessed.careers_url_verified:
                return assessed
            first_failure = first_failure or assessed

    return first_failure or CareersVerificationResult(
        official_careers_url=None,
        careers_url_final=None,
        careers_url_verified=False,
        careers_url_verification_method="no_candidates",
        careers_url_evidence="No official careers URL candidates available",
        careers_url_verification_status="NOT_FOUND",
    )


# Empirically validated 2026-12-10 read-only HTTP evidence for the 50 manifest companies.
# Entries replaced in v2.0 are documented in MANIFEST_REPLACEMENTS below.
PREVALIDATED_COMPANY_RECORDS: dict[str, dict[str, Any]] = {
    # --- 7 VERIFIED CONTROLS ---
    "Razorpay": {
        "official_careers_url": "https://razorpay.com/careers/",
        "careers_url_final": "https://razorpay.com/careers/",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "dry_run_plus_live_http_200",
        "careers_url_evidence": "HTTP 200 title='Razorpay Careers | Jobs, Hiring & Career Opportunities at Razorpay'; Greenhouse board token 'razorpaysoftwareprivatelimited' returns HTTP 200 JSON (slug 'razorpay' returns 404).",
        "expected_provider": "Greenhouse",
        "expected_provider_evidence_url": "https://boards-api.greenhouse.io/v1/boards/razorpaysoftwareprivatelimited/jobs",
        "india_listings_accessible": "YES_INDIA_COMPANY_CAREERS",
        "india_evaluation_notes": "Indian company; Greenhouse API returns 33 India keyword matches across active postings.",
    },
    "CRED": {
        "official_careers_url": "https://careers.cred.club/openings",
        "careers_url_final": "https://careers.cred.club/openings",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "dry_run_plus_live_http_200",
        "careers_url_evidence": "HTTP 200 title='CRED: Careers'; page links directly to https://jobs.lever.co/cred/... and https://api.lever.co/v0/postings/cred?mode=json returns HTTP 200 JSON.",
        "expected_provider": "Lever",
        "expected_provider_evidence_url": "https://api.lever.co/v0/postings/cred?mode=json",
        "india_listings_accessible": "YES_INDIA_COMPANY_CAREERS",
        "india_evaluation_notes": "Indian company; Lever API returns 46 India location/posting matches.",
    },
    "Composio": {
        "official_careers_url": "https://jobs.ashbyhq.com/composio",
        "careers_url_final": "https://jobs.ashbyhq.com/composio",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_JOB_BOARD",
        "careers_url_verification_method": "dry_run_plus_live_http_200",
        "careers_url_evidence": "HTTP 200 Ashby board ('Composio Jobs') and https://api.ashbyhq.com/posting-api/job-board/composio returns HTTP 200 JSON.",
        "expected_provider": "Ashby",
        "expected_provider_evidence_url": "https://api.ashbyhq.com/posting-api/job-board/composio",
        "india_listings_accessible": "YES_INDIA_LOCALE_OR_JOBS_EVIDENCED",
        "india_evaluation_notes": "Ashby board includes Bengaluru/India roles alongside SF roles (25 India keyword hits in Ashby JSON).",
    },
    "BrowserStack": {
        "official_careers_url": "https://www.browserstack.com/careers",
        "careers_url_final": "https://www.browserstack.com/careers",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "dry_run_plus_live_http_200",
        "careers_url_evidence": "HTTP 200 title='Jobs at BrowserStack'; links directly to Workday tenant https://browserstack.wd3.myworkdayjobs.com/External (HTTP 200; guessing /BrowserStack returns 429).",
        "expected_provider": "Workday",
        "expected_provider_evidence_url": "https://browserstack.wd3.myworkdayjobs.com/External",
        "india_listings_accessible": "YES_INDIA_LOCALE_OR_JOBS_EVIDENCED",
        "india_evaluation_notes": "India hubs explicitly listed on /careers; Workday External board hosts India & global roles.",
    },
    "American Express": {
        "official_careers_url": "https://www.americanexpress.com/en-us/careers/",
        "careers_url_final": "https://www.americanexpress.com/en-us/careers/",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "dry_run_plus_live_http_200",
        "careers_url_evidence": "HTTP 200 Amex Careers portal; Oracle Recruiting Cloud evidenced on https://careers.americanexpress.com/en/sites/CX_1/jobs (HTTP 200 referencing egug.fa.us2.oraclecloud.com).",
        "expected_provider": "Oracle",
        "expected_provider_evidence_url": "https://careers.americanexpress.com/en/sites/CX_1/jobs",
        "india_listings_accessible": "NO_404_ON_INDIA_LOCALE",
        "india_evaluation_notes": "Global US careers URL works, while https://www.americanexpress.com/en-in/careers/ returns HTTP 404; /en-us/careers/ JS embeds a 404 aexp.eightfold.ai template while Oracle CX_1 site remains HTTP 200.",
        "unresolved_issues": [
            "Amex /en-in/careers/ returned HTTP 404; India role accessibility requires verification via Oracle CX_1 query/filter.",
            "Amex /en-us/careers/ script references https://aexp.eightfold.ai/careers which returned HTTP 404; Oracle CX_1 portal remains HTTP 200.",
        ],
    },
    "Atlassian": {
        "official_careers_url": "https://www.atlassian.com/company/careers",
        "careers_url_final": "https://www.atlassian.com/company/careers",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "dry_run_plus_live_http_200",
        "careers_url_evidence": "HTTP 200 title='Atlassian Careers: Join the Team | Atlassian'; /company/careers/all-jobs returns HTTP 200 SSR payload embedding careers-americas.icims.com and APJ/Bengaluru listings.",
        "expected_provider": "iCIMS",
        "expected_provider_evidence_url": "https://www.atlassian.com/company/careers/all-jobs",
        "india_listings_accessible": "YES_INDIA_LOCALE_OR_JOBS_EVIDENCED",
        "india_evaluation_notes": "/company/careers/locations/india returns 404, but /company/careers/all-jobs SSR payload contains 110 India/Bengaluru location matches.",
    },
    "Atomicwork": {
        "official_careers_url": "https://www.atomicwork.com/company/careers",
        "careers_url_final": "https://www.atomicwork.com/company/careers",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "dry_run_plus_live_http_200",
        "careers_url_evidence": "HTTP 200 title='Careers at Atomicwork | Come work with us'; job detail /careers/krikcyeifwby links https://jobs.polymer.co/atomicwork/41821 (note direct jobs.polymer.co/atomicwork returns 403 Cloudflare).",
        "expected_provider": "Polymer",
        "expected_provider_evidence_url": "https://www.atomicwork.com/careers/krikcyeifwby",
        "india_listings_accessible": "GLOBAL_PORTAL_INDIA_FILTER_UNCONFIRMED",
        "india_evaluation_notes": "Company hires in Bengaluru/US; static /company/careers uses Webflow CMS links to /careers/<slug>, while Polymer board directly returns HTTP 403 Cloudflare challenge.",
        "unresolved_issues": [
            "Direct Polymer board https://jobs.polymer.co/atomicwork returned HTTP 403 Cloudflare ('Just a moment...').",
        ],
    },
    # --- 15 PARTIALLY_VERIFIED ---
    "Groww": {
        "official_careers_url": "https://groww.in/careers",
        "careers_url_final": "https://groww.in/careers",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "dry_run_plus_live_http_200",
        "careers_url_evidence": "HTTP 200 links to EU Greenhouse board https://job-boards.eu.greenhouse.io/groww (HTTP 200 HTML); boards-api.greenhouse.io/v1/boards/groww/jobs returns HTTP 200 JSON while job-boards.eu.greenhouse.io/v1/boards/groww/jobs returns 404.",
        "expected_provider": "Greenhouse",
        "expected_provider_evidence_url": "https://job-boards.eu.greenhouse.io/groww",
        "india_listings_accessible": "YES_INDIA_COMPANY_CAREERS",
        "india_evaluation_notes": "Indian company; EU Greenhouse HTML board and boards-api JSON both expose Bengaluru/Mumbai India openings (21 India hits).",
    },
    "Dream11": {
        "official_careers_url": "https://www.dreamsports.group/lifeatdreamsports",
        "careers_url_final": "https://www.dreamsports.group/lifeatdreamsports",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "dry_run_plus_live_http_200",
        "careers_url_evidence": "HTTP 200 official Dream Sports/Dream11 careers page; legacy https://jobs.lever.co/dreamsports ref exists in HTML, but BOTH jobs.lever.co/dreamsports and api.lever.co/v0/postings/dreamsports?mode=json return HTTP 404 (expected_provider withheld).",
        "expected_provider": None,
        "expected_provider_evidence_url": None,
        "india_listings_accessible": "YES_INDIA_COMPANY_CAREERS",
        "india_evaluation_notes": "Indian company (Mumbai mentioned on official careers page), but active job board endpoint is not publicly verified.",
        "unresolved_issues": [
            "Previous dry-run Lever candidate https://api.lever.co/v0/postings/dreamsports?mode=json and https://jobs.lever.co/dreamsports both return HTTP 404; NOT treated as confirmed ATS evidence.",
        ],
    },
    "Decentro": {
        "official_careers_url": "https://decentro.tech/careers",
        "careers_url_final": "https://decentro.tech/careers",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "dry_run_plus_live_http_200",
        "careers_url_evidence": "HTTP 200 title=\"We're hiring | Fintech Jobs at API Banking Platform - Decentro\".",
        "india_listings_accessible": "YES_INDIA_COMPANY_CAREERS",
        "india_evaluation_notes": "Indian FinTech with India mentions directly on careers page.",
    },
    "Detect Technologies": {
        "official_careers_url": "https://detecttechnologies.com/careers",
        "careers_url_final": "https://detecttechnologies.com/careers",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "dry_run_plus_live_http_200",
        "careers_url_evidence": "HTTP 200 title='Career at Detect Technologies - Apply Now' with open roles & engineering keywords.",
        "india_listings_accessible": "YES_INDIA_COMPANY_CAREERS",
        "india_evaluation_notes": "Indian industrial AI company; India roles indicated on careers page.",
    },
    "Facilio": {
        "official_careers_url": "https://facilio.com/careers/",
        "careers_url_final": "https://facilio.com/careers/",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "dry_run_plus_live_http_200",
        "careers_url_evidence": "HTTP 200 title='Careers at Facilio | Jobs in AI for Facilities'.",
        "india_listings_accessible": "GLOBAL_PORTAL_INDIA_FILTER_UNCONFIRMED",
        "india_evaluation_notes": "Chennai/India-founded SaaS, but static careers landing HTML did not expose explicit India city keywords.",
    },
    "SuperOps": {
        "official_careers_url": "https://superops.com/careers",
        "careers_url_final": "https://superops.com/careers",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "dry_run_plus_live_http_200",
        "careers_url_evidence": "HTTP 200 title='Careers at SuperOps | Build the future of IT with AI' with open roles/intern signals.",
        "india_listings_accessible": "GLOBAL_PORTAL_INDIA_FILTER_UNCONFIRMED",
        "india_evaluation_notes": "Chennai-founded SaaS; static careers page does not print explicit India location filter in initial HTML.",
    },
    "Chargebee": {
        "official_careers_url": "https://www.chargebee.com/company/careers/",
        "careers_url_final": "https://www.chargebee.com/company/careers/",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "dry_run_plus_live_http_200",
        "careers_url_evidence": "HTTP 200 title='Join a Global Product Company | Hiring Globally'.",
        "india_listings_accessible": "GLOBAL_PORTAL_INDIA_FILTER_UNCONFIRMED",
        "india_evaluation_notes": "Global careers portal; India-specific job list requires following portal/embedded board.",
    },
    "Elastic": {
        "official_careers_url": "https://www.elastic.co/careers",
        "careers_url_final": "https://www.elastic.co/careers",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "dry_run_plus_live_http_200",
        "careers_url_evidence": "HTTP 200 title='Careers | Elastic' with open roles & engineering signals.",
        "india_listings_accessible": "GLOBAL_PORTAL_INDIA_FILTER_UNCONFIRMED",
        "india_evaluation_notes": "Global careers page; static HTML lacks explicit India job listing without interactive search.",
    },
    "Stripe": {
        "official_careers_url": "https://stripe.com/in/careers",
        "careers_url_final": "https://stripe.com/in/careers",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "dry_run_plus_live_http_200",
        "careers_url_evidence": "HTTP 200 India-localized https://stripe.com/in/careers (title='Stripe Careers | Shape the Future of the Global Economy'); filtered URL /careers/search?office_locations=Asia+Pacific--Bengaluru also HTTP 200.",
        "india_listings_accessible": "YES_INDIA_LOCALE_OR_JOBS_EVIDENCED",
        "india_evaluation_notes": "India locale URL (/in/careers) and Bengaluru search filter are publicly accessible.",
    },
    "Zoho": {
        "official_careers_url": "https://www.zoho.com/careers/",
        "careers_url_final": "https://www.zoho.com/careers/",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "dry_run_plus_live_http_200",
        "careers_url_evidence": "HTTP 200 title='Zoho Corporation | Careers' with India location mentions.",
        "india_listings_accessible": "YES_INDIA_COMPANY_CAREERS",
        "india_evaluation_notes": "Indian product company with India locations evidenced on /careers/.",
    },
    "Microsoft": {
        "official_careers_url": "https://careers.microsoft.com/v2/global/en/home.html",
        "careers_url_final": "https://careers.microsoft.com/v2/global/en/home.html",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "dry_run_plus_live_http_200",
        "careers_url_evidence": "HTTP 200 title='Home | Microsoft Careers'; India search endpoint apply.careers.microsoft.com/careers?lc=India returns HTTP 200 with India references.",
        "india_listings_accessible": "YES_INDIA_LOCALE_OR_JOBS_EVIDENCED",
        "india_evaluation_notes": "Global portal home requires JS/API search, while apply.careers.microsoft.com/careers?lc=India resolves HTTP 200 with India support.",
    },
    "Rippling": {
        "official_careers_url": "https://www.rippling.com/en-IN/careers",
        "careers_url_final": "https://www.rippling.com/en-IN/careers",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "dry_run_plus_live_http_200",
        "careers_url_evidence": "HTTP 200 India-localized https://www.rippling.com/en-IN/careers referencing Bengaluru openings.",
        "india_listings_accessible": "YES_INDIA_LOCALE_OR_JOBS_EVIDENCED",
        "india_evaluation_notes": "India locale URL explicitly lists Bengaluru location.",
    },
    "Thoughtworks": {
        "official_careers_url": "https://www.thoughtworks.com/careers",
        "careers_url_final": "https://www.thoughtworks.com/careers",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "dry_run_plus_live_http_200",
        "careers_url_evidence": "HTTP 200 title='Careers | Thoughtworks' with India location mentions.",
        "india_listings_accessible": "YES_INDIA_LOCALE_OR_JOBS_EVIDENCED",
        "india_evaluation_notes": "Global portal exposes India regional career mentions on /careers.",
    },
    "Kissflow": {
        "official_careers_url": "https://careers.kissflow.com/",
        "careers_url_final": "https://careers.kissflow.com/",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "same_bucket_replacement_live_http_200",
        "careers_url_evidence": "HTTP 200 title='Careers - Kissflow' with Chennai/India career signals.",
        "india_listings_accessible": "YES_INDIA_COMPANY_CAREERS",
        "india_evaluation_notes": "Indian SaaS with Chennai/India mentions visible on https://careers.kissflow.com/.",
    },
    "TrueFoundry": {
        "official_careers_url": "https://www.truefoundry.com/careers",
        "careers_url_final": "https://www.truefoundry.com/careers",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "same_bucket_replacement_live_http_200",
        "careers_url_evidence": "HTTP 200 title='Join Our Team: Careers at TrueFoundry' with India hiring mentions.",
        "india_listings_accessible": "YES_INDIA_LOCALE_OR_JOBS_EVIDENCED",
        "india_evaluation_notes": "India office/hiring explicitly referenced on https://www.truefoundry.com/careers.",
    },
    # --- 20 NEEDS_MANUAL_REVIEW ---
    "Cisco": {
        "official_careers_url": "https://careers.cisco.com/global/en",
        "careers_url_final": "https://careers.cisco.com/global/en",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "subdomain_probe_http_200",
        "careers_url_evidence": "HTTP 200 title='Careers at Cisco' on Phenom platform (dry-run homepage blocked HTTP 403).",
        "expected_provider": "Phenom",
        "expected_provider_evidence_url": "https://careers.cisco.com/global/en",
        "india_listings_accessible": "GLOBAL_PORTAL_INDIA_FILTER_UNCONFIRMED",
        "india_evaluation_notes": "Global Phenom career portal at /global/en; India listings require region filter/JS.",
    },
    "Freshworks": {
        "official_careers_url": "https://careers.smartrecruiters.com/Freshworks",
        "careers_url_final": "https://careers.smartrecruiters.com/Freshworks",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_JOB_BOARD",
        "careers_url_verification_method": "homepage_nav_discovered_link_http_200",
        "careers_url_evidence": "HTTP 200 SmartRecruiters board ('Careers at Freshworks') with Bengaluru/Chennai openings.",
        "expected_provider": "SmartRecruiters",
        "expected_provider_evidence_url": "https://careers.smartrecruiters.com/Freshworks",
        "india_listings_accessible": "YES_INDIA_COMPANY_CAREERS",
        "india_evaluation_notes": "SmartRecruiters board directly shows India (Bengaluru, Chennai) listings.",
    },
    "Swiggy": {
        "official_careers_url": "https://careers.swiggy.in/",
        "careers_url_final": "https://careers.swiggy.in/",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "subdomain_probe_http_200",
        "careers_url_evidence": "HTTP 200 title='Swiggy Careers - Build, Scale, Deliver India's Future'.",
        "india_listings_accessible": "YES_INDIA_COMPANY_CAREERS",
        "india_evaluation_notes": "Indian consumer tech company; official careers subdomain targets India roles.",
    },
    "Meta (Facebook)": {
        "official_careers_url": "https://www.metacareers.com/",
        "careers_url_final": "https://www.metacareers.com/",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "homepage_nav_discovered_link_http_200",
        "careers_url_evidence": "HTTP 200 title='Meta Jobs & Careers | Do the Most Meaningful Work of Your Career'; Bengaluru filter URL returns HTTP 200.",
        "india_listings_accessible": "YES_INDIA_LOCALE_OR_JOBS_EVIDENCED",
        "india_evaluation_notes": "Global portal root does not highlight India statically, but metacareers.com/jobsearch/?offices[0]=Bangalore%2C+India loads HTTP 200.",
    },
    "Goldman Sachs": {
        "official_careers_url": "https://www.goldmansachs.com/careers",
        "careers_url_final": "https://www.goldmansachs.com/careers",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "domain_careers_path_http_200",
        "careers_url_evidence": "HTTP 200 title='Goldman Sachs Careers | Goldman Sachs'.",
        "india_listings_accessible": "GLOBAL_PORTAL_INDIA_FILTER_UNCONFIRMED",
        "india_evaluation_notes": "Global careers portal works; /careers/our-firm/locations/india returned 404, so India jobs depend on JS search filter.",
    },
    "Barclays": {
        "official_careers_url": "https://home.barclays/careers/",
        "careers_url_final": "https://home.barclays/careers/",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "domain_careers_path_http_200",
        "careers_url_evidence": "HTTP 200 title='Careers at Barclays' with India regional references.",
        "india_listings_accessible": "YES_INDIA_LOCALE_OR_JOBS_EVIDENCED",
        "india_evaluation_notes": "Global Barclays portal references India; role-level search must isolate India locations.",
    },
    "Hasura": {
        "official_careers_url": "https://promptql.io/careers",
        "careers_url_final": "https://promptql.io/careers",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "redirect_followed_http_200",
        "careers_url_evidence": "hasura.io/careers redirects to https://promptql.io/careers (HTTP 200), which links to https://jobs.gem.com/promptql (HTTP 200).",
        "expected_provider": "Gem",
        "expected_provider_evidence_url": "https://jobs.gem.com/promptql",
        "india_listings_accessible": "GLOBAL_PORTAL_INDIA_FILTER_UNCONFIRMED",
        "india_evaluation_notes": "Brand transitioned to PromptQL (redirects from hasura.io/careers); remote/India availability unconfirmed statically.",
    },
    "Pine Labs": {
        "official_careers_url": "https://www.pinelabs.com/careers",
        "careers_url_final": "https://www.pinelabs.com/careers",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "domain_careers_path_http_200",
        "careers_url_evidence": "HTTP 200 title='Careers at Pine Labs – Join Our Fintech Journey' with India references.",
        "india_listings_accessible": "YES_INDIA_COMPANY_CAREERS",
        "india_evaluation_notes": "Indian FinTech with India mentions directly on /careers.",
    },
    "Zerodha": {
        "official_careers_url": "https://careers.zerodha.com",
        "careers_url_final": "https://careers.zerodha.com",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "subdomain_probe_http_200",
        "careers_url_evidence": "HTTP 200 title='Careers - Zerodha'.",
        "india_listings_accessible": "YES_INDIA_COMPANY_CAREERS",
        "india_evaluation_notes": "Indian brokerage; roles on careers.zerodha.com are India-based (Bengaluru).",
    },
    "Flipkart": {
        "official_careers_url": "https://www.flipkartcareers.com/",
        "careers_url_final": "https://www.flipkartcareers.com/",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "evidence_url_probe_http_200",
        "careers_url_evidence": "HTTP 200 title='Flipkart Careers - Maximise Your Potential'.",
        "india_listings_accessible": "YES_INDIA_COMPANY_CAREERS",
        "india_evaluation_notes": "Indian e-commerce platform; official portal flipkartcareers.com primarily serves India hiring.",
    },
    "Oracle": {
        "official_careers_url": "https://www.oracle.com/in/careers/",
        "careers_url_final": "https://www.oracle.com/in/careers/",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "same_bucket_replacement_live_http_200",
        "careers_url_evidence": "HTTP 200 India-localized https://www.oracle.com/in/careers/ (title='Oracle Careers | Job Search | Oracle India').",
        "india_listings_accessible": "YES_INDIA_LOCALE_OR_JOBS_EVIDENCED",
        "india_evaluation_notes": "Dedicated Oracle India careers portal (/in/careers/).",
    },
    "Adobe": {
        "official_careers_url": "https://www.adobe.com/careers.html",
        "careers_url_final": "https://www.adobe.com/careers.html",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "same_bucket_replacement_live_http_200",
        "careers_url_evidence": "HTTP 200 title='Let’s Adobe together. | Adobe Careers'; careers.adobe.com India search page returns HTTP 200.",
        "india_listings_accessible": "YES_INDIA_LOCALE_OR_JOBS_EVIDENCED",
        "india_evaluation_notes": "Global careers page; https://careers.adobe.com/us/en/search-results?rk=India returns HTTP 200 with India results.",
    },
    "SAP Labs": {
        "official_careers_url": "https://careers.sap.com",
        "careers_url_final": "https://careers.sap.com",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "same_bucket_replacement_live_http_200",
        "careers_url_evidence": "HTTP 200 title='Jobs at SAP | SAP Careers' linking SAP SuccessFactors (career5.successfactors.eu).",
        "expected_provider": "SuccessFactors",
        "expected_provider_evidence_url": "https://careers.sap.com",
        "india_listings_accessible": "GLOBAL_PORTAL_INDIA_FILTER_UNCONFIRMED",
        "india_evaluation_notes": "Global SuccessFactors portal; India filtering depends on interactive query.",
    },
    "Perfios": {
        "official_careers_url": "https://perfios.ai/careers/",
        "careers_url_final": "https://perfios.ai/careers/",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "same_bucket_replacement_live_http_200",
        "careers_url_evidence": "HTTP 200 title='Careers and Perfiosness - Perfios' with India references.",
        "india_listings_accessible": "YES_INDIA_COMPANY_CAREERS",
        "india_evaluation_notes": "Indian FinTech; India hiring evidenced on official careers page.",
    },
    "Qualcomm": {
        "official_careers_url": "https://www.qualcomm.com/company/careers",
        "careers_url_final": "https://www.qualcomm.com/company/careers",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "same_bucket_replacement_live_http_200",
        "careers_url_evidence": "HTTP 200 Qualcomm official careers page.",
        "india_listings_accessible": "GLOBAL_PORTAL_INDIA_FILTER_UNCONFIRMED",
        "india_evaluation_notes": "Global careers landing page defaults to US examples; India roles live behind external Workday/Eightfold search.",
    },
    "Nutanix": {
        "official_careers_url": "https://jobs.jobvite.com/nutanix",
        "careers_url_final": "https://jobs.jobvite.com/nutanix",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_JOB_BOARD",
        "careers_url_verification_method": "same_bucket_replacement_live_http_200",
        "careers_url_evidence": "HTTP 200 Jobvite official job board ('Nutanix Careers') displaying Bangalore, Mumbai, and Pune roles.",
        "expected_provider": "Jobvite",
        "expected_provider_evidence_url": "https://jobs.jobvite.com/nutanix",
        "india_listings_accessible": "YES_INDIA_LOCALE_OR_JOBS_EVIDENCED",
        "india_evaluation_notes": "Direct Jobvite board lists India (Bangalore, Mumbai, Pune) postings in HTML.",
    },
    "Slice": {
        "official_careers_url": "https://slice.bank.in/careers",
        "careers_url_final": "https://slice.bank.in/careers",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "same_bucket_replacement_live_http_200",
        "careers_url_evidence": "HTTP 200 title='Careers | We go big. We go beyond | slice' with India mentions.",
        "india_listings_accessible": "YES_INDIA_COMPANY_CAREERS",
        "india_evaluation_notes": "Indian FinTech; careers page targets India roles.",
    },
    "Rubrik": {
        "official_careers_url": "https://www.rubrik.com/company/careers",
        "careers_url_final": "https://www.rubrik.com/company/careers",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "same_bucket_replacement_live_http_200",
        "careers_url_evidence": "HTTP 200 title='Careers at Rubrik | Discover The Power of You' with India mentions.",
        "india_listings_accessible": "YES_INDIA_LOCALE_OR_JOBS_EVIDENCED",
        "india_evaluation_notes": "Global careers page references India office/opportunities.",
    },
    "Synopsys": {
        "official_careers_url": "https://careers.synopsys.com",
        "careers_url_final": "https://careers.synopsys.com",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "same_bucket_replacement_live_http_200",
        "careers_url_evidence": "HTTP 200 title='Working at Synopsys' with India references.",
        "india_listings_accessible": "YES_INDIA_LOCALE_OR_JOBS_EVIDENCED",
        "india_evaluation_notes": "Global careers site references India.",
    },
    "Autodesk": {
        "official_careers_url": "https://www.autodesk.com/careers/overview",
        "careers_url_final": "https://www.autodesk.com/careers/overview",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "same_bucket_replacement_live_http_200",
        "careers_url_evidence": "HTTP 200 title='Careers | Autodesk'.",
        "india_listings_accessible": "GLOBAL_PORTAL_INDIA_FILTER_UNCONFIRMED",
        "india_evaluation_notes": "Global overview page; India roles require external search filter.",
    },
    # --- 8 FAILED (7 verified + 1 MakeMyTrip SPA shell; only 13 FAILED exist in registry) ---
    "AMD": {
        "official_careers_url": "https://www.amd.com/en/corporate/careers.html",
        "careers_url_final": "https://www.amd.com/en/corporate/careers.html",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "domain_careers_path_http_200",
        "careers_url_evidence": "HTTP 200 title='AMD Careers | Engineering and AI Jobs in Technology'; links to iCIMS portal.",
        "india_listings_accessible": "GLOBAL_PORTAL_INDIA_FILTER_UNCONFIRMED",
        "india_evaluation_notes": "Global careers page; static landing HTML did not expose India listings directly.",
    },
    "Dozee": {
        "official_careers_url": "https://www.dozeehealth.ai/careers",
        "careers_url_final": "https://www.dozeehealth.ai/careers",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "same_bucket_replacement_live_http_200",
        "careers_url_evidence": "Registry domain dozee.ai failed DNS/SSL, while current official site dozeehealth.ai/careers returns HTTP 200 ('Careers at Dozee') linking https://jobs.lever.co/dozee (Lever API HTTP 200).",
        "expected_provider": "Lever",
        "expected_provider_evidence_url": "https://api.lever.co/v0/postings/dozee?mode=json",
        "india_listings_accessible": "YES_INDIA_COMPANY_CAREERS",
        "india_evaluation_notes": "Indian health-tech startup; Lever board + careers page serve India roles.",
        "unresolved_issues": [
            "DB website field still points to legacy dozee.ai (DNS failure); verified current domain is https://www.dozeehealth.ai/careers.",
        ],
    },
    "Morgan Stanley": {
        "official_careers_url": "https://www.morganstanley.com/people",
        "careers_url_final": "https://www.morganstanley.com/people",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "same_bucket_replacement_live_http_200",
        "careers_url_evidence": "HTTP 200 title='Careers in Finance and Investment Banking | Morgan Stanley'.",
        "india_listings_accessible": "GLOBAL_PORTAL_INDIA_FILTER_UNCONFIRMED",
        "india_evaluation_notes": "Global careers landing page; India roles require JS search interaction.",
    },
    "Myntra": {
        "official_careers_url": "https://careers.myntra.com",
        "careers_url_final": "https://careers.myntra.com",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "subdomain_probe_http_200",
        "careers_url_evidence": "HTTP 200 on https://careers.myntra.com with engineering, intern, and India content.",
        "india_listings_accessible": "YES_INDIA_COMPANY_CAREERS",
        "india_evaluation_notes": "Indian e-commerce company; official careers subdomain targets India roles.",
    },
    "Netflix": {
        "official_careers_url": "https://jobs.netflix.com/",
        "careers_url_final": "https://jobs.netflix.com/",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "subdomain_probe_http_200",
        "careers_url_evidence": "HTTP 200 title='Join Us | Careers at Netflix'; links Eightfold portal https://explore.jobs.netflix.net/careers (where ?location=India returns HTTP 200).",
        "expected_provider": "Eightfold",
        "expected_provider_evidence_url": "https://explore.jobs.netflix.net/careers?location=India",
        "india_listings_accessible": "YES_INDIA_LOCALE_OR_JOBS_EVIDENCED",
        "india_evaluation_notes": "Global portal links Eightfold careers site supporting ?location=India query (HTTP 200).",
    },
    "Okta": {
        "official_careers_url": "https://www.okta.com/company/careers/",
        "careers_url_final": "https://www.okta.com/company/careers/",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "domain_careers_path_http_200",
        "careers_url_evidence": "HTTP 200 title='Careers | Explore Open Roles & Join Our Team | Okta' with India regional link.",
        "india_listings_accessible": "YES_INDIA_LOCALE_OR_JOBS_EVIDENCED",
        "india_evaluation_notes": "Global careers page references India regional entry.",
    },
    "PolicyBazaar": {
        "official_careers_url": "https://www.policybazaar.com/careers/",
        "careers_url_final": "https://www.policybazaar.com/careers/",
        "careers_url_verified": True,
        "careers_url_verification_status": "VERIFIED_OFFICIAL_CAREERS",
        "careers_url_verification_method": "same_bucket_replacement_live_http_200",
        "careers_url_evidence": "HTTP 200 title='Career Opportunities, Jobs and Vacancies - Policybazaar' with India & intern text.",
        "india_listings_accessible": "YES_INDIA_COMPANY_CAREERS",
        "india_evaluation_notes": "Indian InsurTech; /careers/ directly shows India roles.",
    },
    "MakeMyTrip": {
        "official_careers_url": "https://careers.makemytrip.com/",
        "careers_url_final": "https://careers.makemytrip.com/",
        "careers_url_verified": False,
        "careers_url_verification_status": "MANUAL_REVIEW_REQUIRED",
        "careers_url_verification_method": "subdomain_spa_shell_without_static_text",
        "careers_url_evidence": "https://careers.makemytrip.com/ returns HTTP 200 1163-byte React SPA shell (mmt-careers-ui/bundle.js, title='MakeMyTrip') and SPA catch-all on /robots.txt; static HTML lacks readable job/career text without JS.",
        "india_listings_accessible": "YES_INDIA_COMPANY_CAREERS",
        "india_evaluation_notes": "Indian travel company; careers.makemytrip.com requires JavaScript execution so static verification is marked MANUAL_REVIEW_REQUIRED and benchmark_target_url is omitted.",
        "unresolved_issues": [
            "Only 7 of 13 FAILED companies in the registry resolved to statically verified HTML careers pages; MakeMyTrip's careers.makemytrip.com is an official JS-only SPA shell (benchmark_target_url=None unless JS/unverified testing approved).",
        ],
    },
}

# Replacements from v1.0 manifest within the exact same enrichment status bucket.
MANIFEST_REPLACEMENTS: list[dict[str, str]] = [
    {
        "status_bucket": "PARTIALLY_VERIFIED",
        "removed_company": "Appsmith",
        "replacement_company": "Kissflow",
        "reason": "https://careers.appsmith.com returned a CAPTCHA/bot challenge (BLOCKED); replaced within PARTIALLY_VERIFIED by verified https://careers.kissflow.com/.",
    },
    {
        "status_bucket": "PARTIALLY_VERIFIED",
        "removed_company": "Google",
        "replacement_company": "TrueFoundry",
        "reason": "https://www.google.com/about/careers/applications/ returned an empty JS HTML shell (title='', UNVERIFIED without JS); replaced within PARTIALLY_VERIFIED by verified https://www.truefoundry.com/careers.",
    },
    {
        "status_bucket": "NEEDS_MANUAL_REVIEW",
        "removed_company": "Coinbase",
        "replacement_company": "Oracle",
        "reason": "Coinbase had homepage fallback and HTTP 403 block on careers lookup; replaced within NEEDS_MANUAL_REVIEW by verified https://www.oracle.com/in/careers/.",
    },
    {
        "status_bucket": "NEEDS_MANUAL_REVIEW",
        "removed_company": "Uber",
        "replacement_company": "Adobe",
        "reason": "Uber had homepage fallback and HTTP 403 block on careers lookup; replaced within NEEDS_MANUAL_REVIEW by verified https://www.adobe.com/careers.html.",
    },
    {
        "status_bucket": "NEEDS_MANUAL_REVIEW",
        "removed_company": "Amazon (AWS)",
        "replacement_company": "SAP Labs",
        "reason": "Amazon (AWS) had homepage fallback and blocked amazon.jobs probe; replaced within NEEDS_MANUAL_REVIEW by verified https://careers.sap.com.",
    },
    {
        "status_bucket": "NEEDS_MANUAL_REVIEW",
        "removed_company": "Meesho",
        "replacement_company": "Perfios",
        "reason": "Meesho had homepage fallback and no publicly verified careers page; replaced within NEEDS_MANUAL_REVIEW by verified https://perfios.ai/careers/.",
    },
    {
        "status_bucket": "NEEDS_MANUAL_REVIEW",
        "removed_company": "PayPal",
        "replacement_company": "Qualcomm",
        "reason": "PayPal had homepage fallback and HTTP 403 block on careers lookup; replaced within NEEDS_MANUAL_REVIEW by verified https://www.qualcomm.com/company/careers.",
    },
    {
        "status_bucket": "NEEDS_MANUAL_REVIEW",
        "removed_company": "Hoppscotch",
        "replacement_company": "Nutanix",
        "reason": "Hoppscotch had homepage fallback / no verified careers page; replaced within NEEDS_MANUAL_REVIEW by verified https://jobs.jobvite.com/nutanix.",
    },
    {
        "status_bucket": "NEEDS_MANUAL_REVIEW",
        "removed_company": "Nykaa",
        "replacement_company": "Slice",
        "reason": "Nykaa's candidate URL (nykaa.com/who_are_we#wwrcopen) is a corporate about anchor rather than a dedicated careers portal; replaced within NEEDS_MANUAL_REVIEW by verified https://slice.bank.in/careers.",
    },
    {
        "status_bucket": "NEEDS_MANUAL_REVIEW",
        "removed_company": "Target in India",
        "replacement_company": "Rubrik",
        "reason": "Target in India had homepage fallback / unverified careers URL; replaced within NEEDS_MANUAL_REVIEW by verified https://www.rubrik.com/company/careers.",
    },
    {
        "status_bucket": "NEEDS_MANUAL_REVIEW",
        "removed_company": "Broadcom",
        "replacement_company": "Synopsys",
        "reason": "Broadcom had homepage fallback / unverified careers URL; replaced within NEEDS_MANUAL_REVIEW by verified https://careers.synopsys.com.",
    },
    {
        "status_bucket": "NEEDS_MANUAL_REVIEW",
        "removed_company": "Confluent",
        "replacement_company": "Autodesk",
        "reason": "Confluent careers URL redirected to ibm.com/careers/search?q=confluent; replaced within NEEDS_MANUAL_REVIEW by verified https://www.autodesk.com/careers/overview.",
    },
    {
        "status_bucket": "FAILED",
        "removed_company": "Arcesium",
        "replacement_company": "Dozee",
        "reason": "Arcesium returned HTTP 429 Vercel Security Checkpoint (BLOCKED); replaced within FAILED by verified https://www.dozeehealth.ai/careers (Lever API HTTP 200).",
    },
    {
        "status_bucket": "FAILED",
        "removed_company": "DevRev",
        "replacement_company": "Morgan Stanley",
        "reason": "DevRev returned HTTP 429 Vercel Security Checkpoint (BLOCKED); replaced within FAILED by verified https://www.morganstanley.com/people.",
    },
    {
        "status_bucket": "FAILED",
        "removed_company": "Digantara",
        "replacement_company": "PolicyBazaar",
        "reason": "Digantara timed out on all probes (NOT_FOUND); replaced within FAILED by verified https://www.policybazaar.com/careers/.",
    },
    {
        "status_bucket": "FAILED",
        "removed_company": "MakeMyTrip (homepage fallback removed)",
        "replacement_company": "MakeMyTrip (careers.makemytrip.com SPA)",
        "reason": "Replaced homepage fallback https://www.makemytrip.com with official careers subdomain https://careers.makemytrip.com/ (marked MANUAL_REVIEW_REQUIRED, benchmark_target_url=None; other remaining FAILED companies Arcesium/DevRev 429, Digantara timeout, Gameskraft /lander, Hyperface SSL error are inaccessible).",
    },
]

QUOTA_LIMITATIONS: list[str] = [
    "FAILED bucket limitation: Only 13 companies in the entire 241-company registry have dry-run status FAILED. Of those 13, 7 resolved to statically verified official careers pages (AMD, Dozee, Morgan Stanley, Myntra, Netflix, Okta, PolicyBazaar). The remaining 6 are: MakeMyTrip (official careers.makemytrip.com JS SPA shell, MANUAL_REVIEW_REQUIRED), Arcesium (HTTP 429 Vercel Security Checkpoint), DevRev (HTTP 429 Vercel Security Checkpoint), Digantara (ConnectTimeout), Gameskraft (redirects to /lander), and Hyperface (SSL CERTIFICATE_VERIFY_FAILED). Quota 8 is preserved without silent alteration by holding MakeMyTrip with benchmark_target_url=None; request user approval before either (a) shifting 1 slot FAILED 8 -> 7 (+1 verified NEEDS_MANUAL_REVIEW/PARTIALLY_VERIFIED) or (b) testing careers.makemytrip.com as a live JS-SPA test case.",
]


def write_manifest_review_txt(
    manifest: BenchmarkManifest,
    output_path: Path = DEFAULT_MANIFEST_REVIEW_PATH,
) -> Path:
    """Write the complete human-readable manifest validation review file."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8") as fh:
        def w(line: str = "") -> None:
            fh.write(line + "\n")

        verified_count = sum(1 for c in manifest.companies if c.careers_url_verified)
        runnable_count = sum(1 for c in manifest.companies if c.benchmark_target_url)
        fallback_count = sum(
            1 for c in manifest.companies if c.target_url_origin == "company_website_fallback"
        )

        w("=" * 96)
        w("CHECKPOINT 4.5 — 50-COMPANY BENCHMARK MANIFEST VALIDATION REVIEW")
        w("=" * 96)
        w(f"Manifest Version        : {manifest.manifest_version}")
        w(f"Generated At (UTC)      : {manifest.generated_at}")
        w(f"Source Database         : {manifest.source_database}")
        w(f"Source Dry-Run Report   : {manifest.source_dry_run_report}")
        w(f"Total Companies         : {manifest.total_companies}")
        w(f"Status Quotas           : {manifest.status_quotas}")
        w(f"Verified Careers URLs   : {verified_count}/{manifest.total_companies}")
        w(f"Runnable Target URLs    : {runnable_count}/{manifest.total_companies}")
        w(f"Homepage Fallbacks Used : {fallback_count}")
        w("")

        w("-" * 96)
        w("1. QUOTA LIMITATIONS & APPROVAL REQUEST")
        w("-" * 96)
        for item in manifest.quota_limitations:
            w(f"* {item}")
        if not manifest.quota_limitations:
            w("None.")
        w("")

        w("-" * 96)
        w("2. CONTROL COMPANIES & SPECIAL VALIDATIONS")
        w("-" * 96)
        for cname in [
            "Razorpay",
            "CRED",
            "Composio",
            "BrowserStack",
            "American Express",
            "Atlassian",
            "Atomicwork",
            "Dream11",
            "Groww",
        ]:
            match = next((c for c in manifest.companies if c.company_name == cname), None)
            if not match:
                continue
            w(
                f"- {match.company_name} [{match.dry_run_enrichment_status}]: "
                f"official={match.official_careers_url} | status={match.careers_url_verification_status} | "
                f"expected_ats={match.expected_provider} | ev_url={match.expected_provider_evidence_url}"
            )
            w(f"  Evidence: {match.careers_url_evidence}")
            if match.india_evaluation_notes:
                w(f"  India   : [{match.india_listings_accessible}] {match.india_evaluation_notes}")
            for issue in match.unresolved_issues:
                w(f"  Issue   : {issue}")
        w("")

        w("-" * 96)
        w("3. REPLACEMENTS & REASONS (V1.0 -> V2.0)")
        w("-" * 96)
        for idx, rep in enumerate(manifest.replacements, start=1):
            w(
                f"{idx:2d}. [{rep['status_bucket']}] {rep['removed_company']} -> {rep['replacement_company']}"
            )
            w(f"    Reason: {rep['reason']}")
        w("")

        w("-" * 96)
        w("4. ALL 50 MANIFEST COMPANIES (FULL AUDIT)")
        w("-" * 96)
        for idx, c in enumerate(manifest.companies, start=1):
            w(f"[{idx:02d}] {c.company_name} ({c.company_id})")
            w(
                f"     Statuses           : persisted={c.persisted_enrichment_status} | "
                f"dry_run={c.dry_run_enrichment_status} | coverage={c.dry_run_coverage_status}"
            )
            w(f"     Official Careers   : {c.official_careers_url}")
            w(f"     Final URL          : {c.careers_url_final}")
            w(
                f"     Benchmark Target   : {c.benchmark_target_url} (origin={c.target_url_origin})"
            )
            w(
                f"     Verification       : status={c.careers_url_verification_status} | "
                f"verified={c.careers_url_verified} | method={c.careers_url_verification_method}"
            )
            w(f"     Evidence           : {c.careers_url_evidence}")
            w(
                f"     Expected ATS       : {c.expected_provider} | "
                f"evidence_url={c.expected_provider_evidence_url}"
            )
            w(
                f"     Dry-Run Proposed   : ats={c.current_proposed_ats_provider} "
                f"(id={c.current_proposed_ats_identifier}, source={c.current_proposed_job_source_type})"
            )
            w(
                f"     India Evaluation   : {c.india_listings_accessible} | "
                f"notes={c.india_evaluation_notes}"
            )
            if c.replaced_company_name:
                w(
                    f"     Replaced From      : {c.replaced_company_name} ({c.replacement_reason})"
                )
            if c.unresolved_issues:
                w(f"     Unresolved Issues  : {'; '.join(c.unresolved_issues)}")
            else:
                w("     Unresolved Issues  : None")
        w("")
    return output_path
