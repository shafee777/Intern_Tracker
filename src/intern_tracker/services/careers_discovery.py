"""Official careers page discovery and ownership verification service."""

from __future__ import annotations

import re
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from intern_tracker.config import Settings, get_settings
from intern_tracker.http import (
    AsyncHttpClient,
    OptionalPlaywrightAdapter,
    PlaywrightUnavailableError,
)
from intern_tracker.logging_config import get_logger
from intern_tracker.schemas.enrichment import (
    CareersDiscoveryResult,
    ConfidenceLevel,
    FieldEvidenceRecord,
    VerificationStatus,
)

logger = get_logger("careers_discovery")

NON_CAREER_PATH_SEGMENTS = (
    "/case-studies",
    "/case-study",
    "/customers",
    "/customer-story",
    "/customer-stories",
    "/blog",
    "/news",
    "/press",
    "/resources",
    "/docs",
    "/documentation",
    "/pricing",
    "/integrations",
    "/solutions",
    "/events",
    "/webinars",
    "/privacy",
    "/terms",
    "/legal",
    "/whitepaper",
    "/podcast",
)

CAREER_PATH_REGEX = re.compile(
    r"/(?:careers?|jobs?|join-us|join|hiring|open-roles|open-positions|openings|opportunities)(?:/|$)",
    re.I,
)
CAREER_TEXT_REGEX = re.compile(
    r"\b(?:careers?|jobs?|join us|join our team|open roles|open positions|work with us|we'?re hiring|internships?)\b",
    re.I,
)
SECONDARY_PORTAL_TEXT_REGEX = re.compile(
    r"\b(?:browse jobs|all jobs|view open roles|see open roles|open positions|search jobs|view jobs|jobs|students?|campus|internships?)\b",
    re.I,
)

KNOWN_ATS_HOST_FRAGMENTS = (
    "greenhouse.io",
    "lever.co",
    "ashbyhq.com",
    "smartrecruiters.com",
    "recruitee.com",
    "myworkdayjobs.com",
    "oraclecloud.com",
    "taleo.net",
    "icims.com",
    "polymer.co",
    "eightfold.ai",
    "workable.com",
    "keka.com",
    "freshteam.com",
    "darwinbox.in",
    "bamboohr.com",
)

CANDIDATE_CAREER_PATHS = (
    "/careers",
    "/jobs",
    "/company/careers",
    "/about/careers",
    "/join-us",
)

SPA_SHELL_MARKERS = ('id="root"', 'id="__next"', 'id="app"', "data-reactroot")
NON_INDIA_LOCALE_REGEX = re.compile(r"^/(?:en-us|en-gb|en-au|fr-fr|de-de|es-es|ja-jp)(?:/|$)", re.I)


def _registrable_domain(netloc: str) -> str:
    host = netloc.lower().split(":")[0]
    if host.startswith("www."):
        host = host[4:]
    parts = host.split(".")
    if len(parts) >= 3 and parts[-2] in {"co", "com", "org", "net", "ac", "gov"} and len(parts[-1]) == 2:
        return ".".join(parts[-3:])
    if len(parts) >= 2:
        return ".".join(parts[-2:])
    return host


def is_excluded_non_career_url(url: str) -> bool:
    """Return True for case studies, blogs, docs, customer stories, and legal/marketing URLs."""
    path_l = urlparse(url).path.lower()
    return any(seg in path_l for seg in NON_CAREER_PATH_SEGMENTS)


def is_non_india_locale_url(url: str) -> bool:
    """Return True if URL explicitly targets a non-India country/locale path like /en-us/."""
    return bool(NON_INDIA_LOCALE_REGEX.search(urlparse(url).path))


def _looks_like_spa_shell(html: str) -> bool:
    soup = BeautifulSoup(html, "lxml")
    visible_text = " ".join(soup.get_text(" ").split())
    lower = html.lower()
    has_marker = any(m in lower for m in SPA_SHELL_MARKERS)
    return has_marker and len(visible_text) < 250


def _has_careers_page_evidence(url: str, html: str) -> tuple[bool, str]:
    """Require actual recruitment/careers evidence; reject case studies, blogs, and generic pages."""
    if is_excluded_non_career_url(url):
        return False, "URL path belongs to excluded non-career content (blog/case-study/marketing)"

    soup = BeautifulSoup(html, "lxml")
    title = " ".join(soup.title.get_text(" ").split()).lower() if soup.title else ""
    h1_text = " ".join(
        " ".join(h.get_text(" ").split()) for h in soup.find_all(["h1", "h2"])[:5]
    ).lower()
    visible = " ".join(soup.get_text(" ").split()).lower()

    if any(bad in title for bad in ("case study", "customer story", "blog post", "pricing")):
        return False, f"Page title '{title[:60]}' indicates non-career content"

    has_ats_marker = any(frag in (url + "\n" + html).lower() for frag in KNOWN_ATS_HOST_FRAGMENTS)
    if has_ats_marker:
        return True, "Page references known ATS/recruitment portal"

    if '"JobPosting"' in html or "'JobPosting'" in html:
        return True, "Page contains JobPosting structured data"

    job_detail_links = sum(
        1
        for a in soup.find_all("a", href=True)
        if re.search(r"/(?:jobs|careers|positions|openings|roles)/[A-Za-z0-9_-]+", str(a["href"]).lower())
    )
    if job_detail_links >= 2 and CAREER_PATH_REGEX.search(urlparse(url).path):
        return True, "Confirmed careers path with multiple job posting links"

    has_career_title = any(
        kw in title for kw in ("career", "careers", "jobs", "join ", "hiring", "work with us")
    )
    has_recruitment_copy = any(
        kw in visible
        for kw in (
            "open positions",
            "open roles",
            "no open roles",
            "browse jobs",
            "search jobs",
            "apply now",
            "join our team",
            "view all open roles",
            "hiring",
            "job openings",
        )
    ) or any(kw in h1_text for kw in ("career", "careers", "jobs", "join our team", "open roles"))

    if has_career_title and has_recruitment_copy:
        return True, "Confirmed official careers title and recruitment content"
    if has_recruitment_copy and CAREER_PATH_REGEX.search(urlparse(url).path):
        return True, "Confirmed careers path with explicit recruitment content"

    return False, "Page lacks sufficient recruitment/careers evidence"


def _verify_page_belongs_to_company(
    company_name: str,
    official_website: str,
    candidate_url: str,
    html: str,
) -> tuple[bool, str]:
    """Verify the discovered careers URL genuinely belongs to the target company."""
    orig_domain = _registrable_domain(urlparse(official_website).netloc)
    cand_host = urlparse(candidate_url).netloc.lower()
    cand_domain = _registrable_domain(cand_host)

    if orig_domain and cand_domain == orig_domain:
        return True, f"Same registrable domain ({orig_domain})"

    if any(frag in cand_host for frag in KNOWN_ATS_HOST_FRAGMENTS):
        lower_html = html.lower()
        name_tokens = [
            tok for tok in re.split(r"[\s()/-]+", company_name.lower()) if len(tok) >= 3
        ]
        if orig_domain and orig_domain in lower_html:
            return True, f"ATS board references official domain ({orig_domain})"
        if any(tok in lower_html for tok in name_tokens):
            return True, "ATS board references company name"
        slug = urlparse(candidate_url).path.strip("/").split("/")[0].lower()
        if slug and any(tok in slug for tok in name_tokens):
            return True, f"ATS board slug matches company ({slug})"
        return False, "ATS board found but company identity could not be confirmed"

    return False, f"External domain ({cand_domain}) does not match {orig_domain}"


def _extract_career_links(base_url: str, html: str) -> list[tuple[int, str]]:
    """Return prioritized (score, url) pairs from HTML anchor tags, rejecting non-career paths."""
    soup = BeautifulSoup(html, "lxml")
    orig_domain = _registrable_domain(urlparse(base_url).netloc)
    scored: dict[str, int] = {}

    for a in soup.find_all("a", href=True):
        href = str(a.get("href", "")).strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        abs_url = urljoin(base_url, href)
        parsed = urlparse(abs_url)
        if parsed.scheme not in {"http", "https"} or is_excluded_non_career_url(abs_url):
            continue

        text = " ".join(a.get_text(" ").split())
        if len(text) > 80:
            continue
        text_l = text.lower()
        host_l = parsed.netloc.lower()
        path_l = parsed.path.lower()

        score = 0
        if any(frag in host_l for frag in KNOWN_ATS_HOST_FRAGMENTS):
            score += 95
        if CAREER_TEXT_REGEX.search(text_l):
            score += 65
        if CAREER_PATH_REGEX.search(path_l):
            score += 60
        if host_l.startswith(("careers.", "jobs.")):
            score += 50
        if _registrable_domain(host_l) == orig_domain:
            score += 15
        if text_l in {"careers", "jobs", "join us"}:
            score += 20

        if score >= 60:
            scored[abs_url] = max(scored.get(abs_url, 0), score)

    return sorted(((s, u) for u, s in scored.items()), key=lambda x: -x[0])


def extract_secondary_recruitment_links(careers_url: str, html: str) -> list[str]:
    """Find secondary job-portal, all-jobs, individual job detail, or student-program URLs."""
    soup = BeautifulSoup(html, "lxml")
    base_domain = _registrable_domain(urlparse(careers_url).netloc)
    candidates: list[tuple[int, str]] = []
    seen: set[str] = {careers_url}

    for a in soup.find_all("a", href=True):
        href = str(a.get("href", "")).strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        abs_url = urljoin(careers_url, href)
        parsed = urlparse(abs_url)
        if parsed.scheme not in {"http", "https"} or abs_url in seen or is_excluded_non_career_url(abs_url):
            continue
        seen.add(abs_url)

        host_l = parsed.netloc.lower()
        path_l = parsed.path.lower()
        text_l = " ".join(a.get_text(" ").split()).lower()

        score = 0
        if any(frag in host_l for frag in KNOWN_ATS_HOST_FRAGMENTS):
            score += 100
        elif host_l.startswith(("careers.", "jobs.")) and _registrable_domain(host_l) == base_domain:
            score += 90
        elif any(p in path_l for p in ("/student", "/intern", "/campus")):
            score += 85
        elif any(p in path_l for p in ("/all-jobs", "/jobs", "/open-roles", "/careers/")):
            score += 75
        elif SECONDARY_PORTAL_TEXT_REGEX.search(text_l) and _registrable_domain(host_l) == base_domain:
            score += 60

        if score >= 60:
            candidates.append((score, abs_url))

    candidates.sort(key=lambda x: -x[0])
    return [u for _, u in candidates[:10]]


class CareersDiscoveryService:
    """Discovers and verifies official company careers pages."""

    def __init__(
        self,
        http_client: AsyncHttpClient,
        settings: Settings | None = None,
        browser_adapter: OptionalPlaywrightAdapter | None = None,
    ) -> None:
        self.http = http_client
        self.settings = settings or get_settings()
        self.browser = browser_adapter or OptionalPlaywrightAdapter(
            timeout_ms=self.settings.browser_timeout_ms
        )

    async def discover(self, company_name: str, website: str | None) -> CareersDiscoveryResult:
        if not website:
            return CareersDiscoveryResult(
                verified=False,
                needs_manual_review=True,
                blocked_reason="Company website is missing",
            )

        home = await self.http.get(website)
        if home.blocked_reason:
            return CareersDiscoveryResult(
                verified=False,
                status_code=home.status_code,
                final_url=home.final_url,
                blocked_reason=home.blocked_reason,
                needs_manual_review=True,
            )

        if not home.ok or not home.text:
            return CareersDiscoveryResult(
                verified=False,
                status_code=home.status_code,
                final_url=home.final_url,
                blocked_reason=home.error or "Failed to fetch official homepage",
                needs_manual_review=False,
            )

        candidates = _extract_career_links(home.final_url, home.text)
        used_browser = False

        if not candidates and _looks_like_spa_shell(home.text) and self.settings.enable_browser_fallback:
            try:
                rendered = await self.browser.render_page(home.final_url)
                used_browser = True
                if rendered.blocked_reason:
                    return CareersDiscoveryResult(
                        verified=False,
                        final_url=rendered.final_url,
                        browser_fallback_used=True,
                        blocked_reason=rendered.blocked_reason,
                        needs_manual_review=True,
                    )
                candidates = _extract_career_links(rendered.final_url, rendered.html)
            except PlaywrightUnavailableError as exc:
                logger.warning(
                    "Browser fallback unavailable for JS-rendered homepage",
                    extra={"company_name": company_name, "website": website, "reason": str(exc)},
                )
                return CareersDiscoveryResult(
                    verified=False,
                    final_url=home.final_url,
                    status_code=home.status_code,
                    browser_fallback_used=False,
                    blocked_reason=str(exc),
                    needs_manual_review=True,
                )

        if not candidates:
            candidates = await self._discover_from_sitemaps(home.final_url)

        for _, cand_url in candidates[:6]:
            res = await self._validate_candidate(
                company_name=company_name,
                official_website=website,
                source_url=home.final_url,
                cand_url=cand_url,
                method="browser_rendered_nav" if used_browser else "html_nav_or_sitemap",
                used_browser=used_browser,
            )
            if res is not None:
                return res

        base_origin = f"{urlparse(home.final_url).scheme}://{urlparse(home.final_url).netloc}"
        for path in CANDIDATE_CAREER_PATHS:
            probe_url = urljoin(base_origin, path)
            res = await self._validate_candidate(
                company_name=company_name,
                official_website=website,
                source_url=probe_url,
                cand_url=probe_url,
                method="official_path_probe",
                used_browser=used_browser,
            )
            if res is not None:
                return res

        return CareersDiscoveryResult(
            verified=False,
            final_url=home.final_url,
            status_code=home.status_code,
            browser_fallback_used=used_browser,
            needs_manual_review=True,
            blocked_reason="No verified careers page with recruitment evidence found",
        )

    async def _validate_candidate(
        self,
        *,
        company_name: str,
        official_website: str,
        source_url: str,
        cand_url: str,
        method: str,
        used_browser: bool,
    ) -> CareersDiscoveryResult | None:
        if is_excluded_non_career_url(cand_url):
            return None
        page = await self.http.get(cand_url)
        if page.blocked_reason:
            return CareersDiscoveryResult(
                careers_url=cand_url,
                verified=False,
                belongs_to_company=False,
                discovery_method=method,
                final_url=page.final_url,
                status_code=page.status_code,
                browser_fallback_used=used_browser,
                blocked_reason=page.blocked_reason,
                needs_manual_review=True,
            )
        if not page.ok or not page.text:
            return None

        belongs, owner_reason = _verify_page_belongs_to_company(
            company_name, official_website, page.final_url, page.text
        )
        if not belongs:
            return None

        has_evidence, evidence_reason = _has_careers_page_evidence(page.final_url, page.text)
        if not has_evidence:
            logger.info(
                "Rejected candidate URL lacking recruitment evidence",
                extra={"company_name": company_name, "url": page.final_url, "reason": evidence_reason},
            )
            return None

        notes = f"{owner_reason}; {evidence_reason}"
        if is_non_india_locale_url(page.final_url):
            notes += "; non-India locale path observed (India recruitment must be verified separately)"

        return CareersDiscoveryResult(
            careers_url=page.final_url,
            verified=True,
            belongs_to_company=True,
            discovery_method=method,
            html_content=page.text,
            final_url=page.final_url,
            status_code=page.status_code,
            browser_fallback_used=used_browser,
            evidence=[
                FieldEvidenceRecord(
                    field_name="careers_url",
                    observed_value=page.final_url,
                    source_url=source_url,
                    extraction_method=method,
                    confidence_level=ConfidenceLevel.HIGH,
                    verification_status=VerificationStatus.VERIFIED,
                    notes=notes,
                )
            ],
        )

    async def _discover_from_sitemaps(self, base_url: str) -> list[tuple[int, str]]:
        origin = f"{urlparse(base_url).scheme}://{urlparse(base_url).netloc}"
        sitemap_urls = [urljoin(origin, "/sitemap.xml")]
        robots = await self.http.get(urljoin(origin, "/robots.txt"))
        if robots.ok and robots.text:
            for line in robots.text.splitlines():
                if line.lower().startswith("sitemap:"):
                    sm = line.split(":", 1)[1].strip()
                    if sm and sm not in sitemap_urls:
                        sitemap_urls.append(sm)

        found: list[tuple[int, str]] = []
        for sm_url in sitemap_urls[:2]:
            resp = await self.http.get(sm_url)
            if not resp.ok or not resp.text:
                continue
            locs = re.findall(r"<loc>\s*(https?://[^<\s]+)\s*</loc>", resp.text, flags=re.I)
            for loc in locs:
                if is_excluded_non_career_url(loc):
                    continue
                if CAREER_PATH_REGEX.search(urlparse(loc).path):
                    found.append((70, loc))
        return sorted(found, key=lambda x: -x[0])
