"""Public contact discovery service (strictly no fabricated names or guessed emails)."""

from __future__ import annotations

import re
from urllib.parse import unquote, urljoin, urlparse

from bs4 import BeautifulSoup

from intern_tracker.http import AsyncHttpClient
from intern_tracker.schemas.enrichment import (
    ConfidenceLevel,
    ContactDiscoveryResult,
    ContactRecord,
    FieldEvidenceRecord,
    VerificationStatus,
)
from intern_tracker.services.careers_discovery import extract_secondary_recruitment_links

RELEVANT_ROLE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("University / Early-Career Recruiter", re.compile(r"\b(university|campus|early[- ]career)\s+recruit", re.I)),
    ("Technical Recruiter / Talent Acquisition", re.compile(r"\b(technical recruiter|talent acquisition|recruiting lead|people ops)\b", re.I)),
    ("Engineering Manager", re.compile(r"\b(engineering manager|head of engineering|vp engineering|vp of engineering)\b", re.I)),
    ("CTO", re.compile(r"\b(cto|chief technology officer)\b", re.I)),
    ("Technical Founder", re.compile(r"\b(technical co-?founder|co-?founder|founder)\b", re.I)),
]

EMAIL_REGEX = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
PUBLIC_TEAM_PATHS = ("/about", "/team", "/company", "/leadership", "/contact")


def _registrable_root(host: str) -> str:
    parts = host.lower().removeprefix("www.").split(".")
    return ".".join(parts[-2:]) if len(parts) >= 2 else host.lower()


def _extract_public_contacts_from_html(
    source_url: str, html: str, official_domain: str
) -> list[ContactRecord]:
    soup = BeautifulSoup(html, "lxml")
    found: list[ContactRecord] = []
    seen_keys: set[tuple[str, str | None]] = set()
    root_dom = _registrable_root(official_domain)

    # 1. Inspect mailto links explicitly published on official domain
    for a in soup.find_all("a", href=True):
        href = unquote(str(a["href"])).strip()
        if href.lower().startswith("mailto:"):
            email = href[7:].split("?")[0].strip().lower()
            if EMAIL_REGEX.fullmatch(email):
                email_domain = email.split("@")[-1]
                local = email.split("@")[0]
                is_official_page = "career" in source_url.lower() or "student" in source_url.lower()
                is_official_mail = root_dom in email_domain or is_official_page
                is_non_india_regional = any(
                    reg in local
                    for reg in (
                        "americas",
                        "emea",
                        "hongkong",
                        "japan",
                        "latam",
                        "uk",
                        "canada",
                        "singapore",
                        "australia",
                        "europe",
                        "apac",
                    )
                )
                if (
                    is_official_mail
                    and not is_non_india_regional
                    and any(
                        k in local
                        for k in ("career", "jobs", "recruit", "talent", "intern", "hr", "humancapital", "campus")
                    )
                ):
                    key = ("Careers / Recruiting Inbox", email)
                    if key not in seen_keys:
                        seen_keys.add(key)
                        found.append(
                            ContactRecord(
                                contact_type="Careers / Recruiting Inbox",
                                email=email,
                                source_url=source_url,
                                verified=True,
                            )
                        )

    # 2. Inspect innermost team/leadership cards (skip multi-person wrapper containers)
    for card in soup.find_all(["div", "li", "article", "section"]):
        if len(card.find_all(["h2", "h3", "h4"])) > 1:
            continue
        text = " ".join(card.get_text(" | ").split())
        if len(text) > 150 or "|" not in text:
            continue
        for role_label, role_rx in RELEVANT_ROLE_PATTERNS:
            if role_rx.search(text):
                heading = card.find(["h2", "h3", "h4", "strong"])
                name_val = " ".join(heading.get_text(" ").split()) if heading else None
                if name_val and (len(name_val.split()) > 5 or role_rx.search(name_val)):
                    name_val = None
                if name_val:
                    key = (role_label, name_val)
                    if key not in seen_keys:
                        seen_keys.add(key)
                        found.append(
                            ContactRecord(
                                contact_type=role_label,
                                name=name_val,
                                title=role_label,
                                source_url=source_url,
                                verified=True,
                            )
                        )
                break
    return found


class ContactDiscoveryService:
    """Discovers publicly available engineering/recruiting contacts from official pages."""

    def __init__(self, http_client: AsyncHttpClient) -> None:
        self.http = http_client

    async def discover(
        self,
        website: str | None,
        careers_url: str | None = None,
        careers_html: str | None = None,
    ) -> ContactDiscoveryResult:
        if not website:
            return ContactDiscoveryResult()

        parsed = urlparse(website)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        domain = parsed.netloc.lower().removeprefix("www.")
        contacts: list[ContactRecord] = []

        if careers_url and careers_html:
            contacts.extend(_extract_public_contacts_from_html(careers_url, careers_html, domain))
            for sec_url in extract_secondary_recruitment_links(careers_url, careers_html):
                if any(k in sec_url.lower() for k in ("student", "campus")):
                    sec_resp = await self.http.get(sec_url)
                    if sec_resp.ok and sec_resp.text:
                        contacts.extend(
                            _extract_public_contacts_from_html(sec_resp.final_url, sec_resp.text, domain)
                        )

        for path in PUBLIC_TEAM_PATHS:
            url = urljoin(origin, path)
            resp = await self.http.get(url)
            if resp.ok and resp.text:
                contacts.extend(_extract_public_contacts_from_html(resp.final_url, resp.text, domain))

        deduped: list[ContactRecord] = []
        seen: set[tuple[str, str | None, str | None]] = set()
        for c in contacts:
            k = (c.contact_type, c.name, c.email)
            if k not in seen:
                seen.add(k)
                deduped.append(c)

        evidence: list[FieldEvidenceRecord] = []
        if deduped:
            evidence.append(
                FieldEvidenceRecord(
                    field_name="contact_source",
                    observed_value=[c.model_dump() for c in deduped],
                    source_url=deduped[0].source_url,
                    extraction_method="official_public_page",
                    confidence_level=ConfidenceLevel.HIGH,
                    verification_status=VerificationStatus.VERIFIED,
                    notes=f"Found {len(deduped)} publicly listed contact/inbox record(s) on official pages",
                )
            )
        return ContactDiscoveryResult(contacts=deduped, evidence=evidence)
