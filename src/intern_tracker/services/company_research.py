"""Company research enrichment service (funding, headcount, India internship eligibility, locations)."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from intern_tracker.http import AsyncHttpClient
from intern_tracker.schemas.enrichment import (
    ATSDetectionResult,
    CareersDiscoveryResult,
    ConfidenceLevel,
    FieldEvidenceRecord,
    ResearchEnrichmentResult,
    VerificationStatus,
)
from intern_tracker.services.careers_discovery import (
    extract_secondary_recruitment_links,
    is_excluded_non_career_url,
    is_non_india_locale_url,
)

INTERN_TITLE_REGEX = re.compile(
    r"\b(intern|internship|co-op|apprentice|apprenticeship|summer analyst)\b", re.I
)
EXPLICIT_NO_INTERN_REGEX = re.compile(
    r"(not currently hiring interns|no internship openings|do not offer internships)", re.I
)
REMOTE_INDIA_REGEX = re.compile(
    r"(remote[\s\-–/,:()]+india|india[\s\-–/,:()]+remote|work from home[\s\-–/,:()]+india)",
    re.I,
)
INDIA_CONTEXT_REGEX = re.compile(
    r"\b(india|bengaluru|bangalore|chennai|hyderabad|mumbai|pune|gurugram|gurgaon|noida|new delhi|kolkata)\b",
    re.I,
)
INDIAN_CITY_ALIASES: dict[str, tuple[str, ...]] = {
    "Bengaluru": ("bengaluru", "bangalore"),
    "Chennai": ("chennai",),
    "Hyderabad": ("hyderabad",),
    "Mumbai": ("mumbai",),
    "Pune": ("pune",),
    "Gurugram": ("gurugram", "gurgaon"),
    "Noida": ("noida",),
    "New Delhi": ("new delhi",),
    "Kolkata": ("kolkata",),
    "Coimbatore": ("coimbatore",),
    "Surat": ("surat",),
    "Vadodara": ("vadodara",),
}

EMPLOYEE_COUNT_REGEX = re.compile(
    r"\b(\d{1,3}(?:,\d{3})*|\d+)\+?\s*(?:employees|team members|people|engineers)\b", re.I
)


def _bucket_employee_count(count: int) -> str:
    if count <= 10:
        return "1–10"
    if count <= 50:
        return "11–50"
    if count <= 200:
        return "51–200"
    if count <= 500:
        return "201–500"
    if count <= 1000:
        return "501–1,000"
    if count <= 5000:
        return "1,001–5,000"
    if count <= 10000:
        return "5,001–10,000"
    return "10,001+"


def _extract_funding_from_text(text: str) -> str:
    if re.search(r"\b(?:nyse|nasdaq|nse|bse):\s*[A-Z]{2,6}\b|\bpublicly traded\b", text, re.I):
        return "Public"
    if re.search(r"\bseries\s*d\b|\bseries\s*e\b|\bseries\s*f\b", text, re.I):
        return "Series D+"
    if re.search(r"\bseries\s*c\b", text, re.I):
        return "Series C"
    if re.search(r"\bseries\s*b\b", text, re.I):
        return "Series B"
    if re.search(r"\bseries\s*a\b", text, re.I):
        return "Series A"
    if re.search(r"\bseed\s+(?:round|funded|funding|stage)\b|\bpre-seed\b", text, re.I):
        return "Seed"
    if re.search(r"\bbootstrapped\b|\bself-funded\b", text, re.I):
        return "Bootstrapped"
    return "Unknown"


def _has_india_internship_evidence(source_url: str, text: str) -> tuple[bool, str | None]:
    """Require explicit internship evidence applicable to India (not US-only or graduate-only)."""
    if not INTERN_TITLE_REGEX.search(text):
        return False, None

    # Check sentence-by-sentence / clause co-occurrence so a US internship sentence followed
    # by a separate 'offices in Bengaluru' sentence does not falsely trigger India eligibility.
    sentences = re.split(r"(?<=[.!?])\s+|\n+", text)
    for idx, sent in enumerate(sentences):
        if not INTERN_TITLE_REGEX.search(sent):
            continue
        if INDIA_CONTEXT_REGEX.search(sent):
            grad_year_note = (
                "2027 graduation year stated"
                if re.search(r"\b2027\b", sent)
                else "2027 graduation year not stated"
            )
            snippet = " ".join(sent.split())[:140]
            return True, f"India-scoped internship mention observed ({grad_year_note}): '{snippet}'"
        # Handle headings like "India ... Undergraduate Internship Program. Our 3-month internship..."
        if idx > 0 and "india" in sentences[idx - 1].lower() and len(sentences[idx - 1]) < 120:
            combined = f"{sentences[idx - 1]} {sent}"
            grad_year_note = (
                "2027 graduation year stated"
                if re.search(r"\b2027\b", combined)
                else "2027 graduation year not stated"
            )
            snippet = " ".join(combined.split())[:140]
            return True, f"India-scoped internship mention observed ({grad_year_note}): '{snippet}'"

    if not is_non_india_locale_url(source_url) and INDIA_CONTEXT_REGEX.search(text) and len(text) < 4000:
        return True, "India-based official page explicitly mentions internship opportunities"

    return False, None


def _extract_jobs_from_ats_payload(provider: str, payload: Any) -> list[dict[str, str]]:
    """Normalize job title + location pairs from verified public ATS JSON payloads."""
    items: list[dict[str, str]] = []
    if provider == "Greenhouse" and isinstance(payload, dict):
        for job in payload.get("jobs", []) or []:
            loc = job.get("location", {})
            loc_name = loc.get("name", "") if isinstance(loc, dict) else str(loc or "")
            items.append({"title": str(job.get("title", "")), "location": loc_name})
    elif provider == "Lever" and isinstance(payload, list):
        for job in payload:
            cats = job.get("categories", {}) or {}
            loc = cats.get("location", "") if isinstance(cats, dict) else ""
            items.append({"title": str(job.get("text", "")), "location": str(loc)})
    elif provider == "Ashby" and isinstance(payload, dict):
        for job in payload.get("jobs", []) or []:
            items.append(
                {
                    "title": str(job.get("title", "")),
                    "location": str(job.get("location", "") or ""),
                }
            )
    elif provider == "SmartRecruiters" and isinstance(payload, dict):
        for job in payload.get("content", []) or []:
            loc = job.get("location", {}) or {}
            city = loc.get("city", "") if isinstance(loc, dict) else ""
            country = loc.get("country", "") if isinstance(loc, dict) else ""
            items.append({"title": str(job.get("name", "")), "location": f"{city} {country}".strip()})
    elif provider == "Recruitee" and isinstance(payload, dict):
        for job in payload.get("offers", []) or []:
            items.append(
                {
                    "title": str(job.get("title", "")),
                    "location": str(job.get("location", "") or ""),
                }
            )
    return items


class CompanyResearchService:
    """Researches public official pages and ATS payloads for verified company attributes."""

    def __init__(self, http_client: AsyncHttpClient) -> None:
        self.http = http_client

    async def enrich(
        self,
        website: str | None,
        careers: CareersDiscoveryResult,
        ats: ATSDetectionResult,
    ) -> ResearchEnrichmentResult:
        evidence: list[FieldEvidenceRecord] = []
        funding_stage = "Unknown"
        employee_range = "Unknown"
        internship_eligible = "Unknown"
        found_locations: list[str] = []
        remote_india_verified: bool | None = None

        text_sources: list[tuple[str, str]] = []
        if careers.verified and careers.careers_url and careers.html_content:
            visible = " ".join(BeautifulSoup(careers.html_content, "lxml").get_text(" ").split())
            text_sources.append((careers.careers_url, visible))

            # Inspect student/program or secondary career subpages (e.g. global-students-page.html)
            for sec_url in extract_secondary_recruitment_links(careers.careers_url, careers.html_content):
                if any(k in sec_url.lower() for k in ("student", "intern", "campus", "india")):
                    sec_resp = await self.http.get(sec_url)
                    if sec_resp.ok and sec_resp.text:
                        sec_txt = " ".join(BeautifulSoup(sec_resp.text, "lxml").get_text(" ").split())
                        text_sources.append((sec_resp.final_url, sec_txt))

        if website:
            origin = f"{urlparse(website).scheme}://{urlparse(website).netloc}"
            about_resp = await self.http.get(urljoin(origin, "/about"))
            if about_resp.ok and about_resp.text and not is_excluded_non_career_url(about_resp.final_url):
                about_text = " ".join(BeautifulSoup(about_resp.text, "lxml").get_text(" ").split())
                text_sources.append((about_resp.final_url, about_text))

        # 1. Inspect verified ATS job payload first
        if ats.endpoint_verified and ats.payload_sample is not None and ats.endpoint_url:
            jobs = _extract_jobs_from_ats_payload(ats.ats_provider, ats.payload_sample)
            india_intern_titles = [
                j["title"]
                for j in jobs
                if INTERN_TITLE_REGEX.search(j["title"])
                and (
                    INDIA_CONTEXT_REGEX.search(j["location"])
                    or REMOTE_INDIA_REGEX.search(j["location"])
                    or not j["location"].strip()
                )
            ]
            if india_intern_titles:
                internship_eligible = "Yes"
                evidence.append(
                    FieldEvidenceRecord(
                        field_name="internship_eligible",
                        observed_value="Yes",
                        source_url=ats.endpoint_url,
                        extraction_method="ats_public_api",
                        confidence_level=ConfidenceLevel.HIGH,
                        verification_status=VerificationStatus.VERIFIED,
                        notes=f"Explicit India/open intern posting(s): {', '.join(india_intern_titles[:3])}",
                    )
                )

            for job in jobs:
                loc_text = f"{job['title']} {job['location']}".lower()
                for city, aliases in INDIAN_CITY_ALIASES.items():
                    if any(a in loc_text for a in aliases) and city not in found_locations:
                        found_locations.append(city)
                if REMOTE_INDIA_REGEX.search(loc_text):
                    remote_india_verified = True
                    if "Remote-India" not in found_locations:
                        found_locations.append("Remote-India")

            if found_locations:
                evidence.append(
                    FieldEvidenceRecord(
                        field_name="india_locations",
                        observed_value=list(found_locations),
                        source_url=ats.endpoint_url,
                        extraction_method="ats_public_api",
                        confidence_level=ConfidenceLevel.HIGH,
                        verification_status=VerificationStatus.VERIFIED,
                        notes="Extracted from active ATS job locations",
                    )
                )

        # 2. Inspect verified HTML text sources strictly
        for src_url, text in text_sources:
            if internship_eligible == "Unknown":
                if EXPLICIT_NO_INTERN_REGEX.search(text):
                    internship_eligible = "No"
                    evidence.append(
                        FieldEvidenceRecord(
                            field_name="internship_eligible",
                            observed_value="No",
                            source_url=src_url,
                            extraction_method="html_text",
                            confidence_level=ConfidenceLevel.HIGH,
                            verification_status=VerificationStatus.VERIFIED,
                            notes="Official page explicitly states no internship openings",
                        )
                    )
                else:
                    ok_intern, intern_note = _has_india_internship_evidence(src_url, text)
                    if ok_intern:
                        internship_eligible = "Yes"
                        evidence.append(
                            FieldEvidenceRecord(
                                field_name="internship_eligible",
                                observed_value="Yes",
                                source_url=src_url,
                                extraction_method="html_text",
                                confidence_level=ConfidenceLevel.MEDIUM,
                                verification_status=VerificationStatus.PARTIALLY_VERIFIED,
                                notes=intern_note,
                            )
                        )

            if funding_stage == "Unknown":
                detected_funding = _extract_funding_from_text(text)
                if detected_funding != "Unknown":
                    funding_stage = detected_funding
                    evidence.append(
                        FieldEvidenceRecord(
                            field_name="funding_stage",
                            observed_value=funding_stage,
                            source_url=src_url,
                            extraction_method="html_text",
                            confidence_level=ConfidenceLevel.MEDIUM,
                            verification_status=VerificationStatus.PARTIALLY_VERIFIED,
                            notes="Explicit funding/listing reference on official site",
                        )
                    )

            if employee_range == "Unknown":
                m = EMPLOYEE_COUNT_REGEX.search(text)
                if m:
                    raw_num = int(m.group(1).replace(",", ""))
                    if raw_num > 0:
                        employee_range = _bucket_employee_count(raw_num)
                        evidence.append(
                            FieldEvidenceRecord(
                                field_name="employee_range",
                                observed_value=employee_range,
                                source_url=src_url,
                                extraction_method="html_text",
                                confidence_level=ConfidenceLevel.MEDIUM,
                                verification_status=VerificationStatus.PARTIALLY_VERIFIED,
                                notes=f"Observed headcount reference '{m.group(0)}' on official page",
                            )
                        )

            lower_text = text.lower()
            newly_found_locs: list[str] = []
            for city, aliases in INDIAN_CITY_ALIASES.items():
                if any(re.search(rf"\b{re.escape(a)}\b", lower_text) for a in aliases):
                    if city not in found_locations:
                        found_locations.append(city)
                        newly_found_locs.append(city)
            if REMOTE_INDIA_REGEX.search(text) and "Remote-India" not in found_locations:
                found_locations.append("Remote-India")
                newly_found_locs.append("Remote-India")
                remote_india_verified = True

            if newly_found_locs:
                evidence.append(
                    FieldEvidenceRecord(
                        field_name="india_locations",
                        observed_value=list(found_locations),
                        source_url=src_url,
                        extraction_method="html_text",
                        confidence_level=ConfidenceLevel.MEDIUM,
                        verification_status=VerificationStatus.PARTIALLY_VERIFIED,
                        notes=f"Observed India location(s) in official page text: {', '.join(newly_found_locs)}",
                    )
                )

        return ResearchEnrichmentResult(
            funding_stage=funding_stage,
            employee_range=employee_range,
            internship_eligible=internship_eligible,
            india_locations=found_locations,
            remote_india_verified=remote_india_verified,
            evidence=evidence,
        )
