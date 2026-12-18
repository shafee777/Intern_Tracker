"""Radancy / TalentBrew careers search-jobs/results + JSON-LD JobPosting connector."""

from __future__ import annotations

import html
import json
import re
import time
from typing import Any
from urllib.parse import urlencode

from bs4 import BeautifulSoup

from intern_tracker.connectors.base import (
    JobBoardConnector,
    build_discovery_result,
    build_non_fetch_result,
    is_india_or_remote_india,
    join_unique_locations,
    parse_json_api_response,
    utcnow,
)
from intern_tracker.connectors.schemas import (
    CompanyBoardTarget,
    ConnectorDiscoveryResult,
    DiscoveredRawJob,
    DiscoveryStatus,
    SourceCoverage,
)
from intern_tracker.http import AsyncHttpClient

_JSON_LD_RX = re.compile(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', re.DOTALL | re.I)
_RADANCY_SKIP_DETAIL_TITLE_RX = re.compile(
    r"(?<![a-z0-9])(?:"
    r"director|vice\s+president|\bvp\b|\bsvp\b|\bevp\b|\bavp\b|chief\b|"
    r"principal\b|distinguished|fellow|sr\.?\s+manager|senior\s+manager|"
    r"staff\s+(?:software|engineer|scientist|data|sre|security|product|quality)|"
    r"recruiter|legal\s+counsel|audit\s+manager|marketing\s+manager|account\s+executive"
    r")(?![a-z0-9])",
    re.I,
)


def _extract_jobposting_ld(html_text: str) -> dict[str, Any] | None:
    for match in _JSON_LD_RX.finditer(html_text):
        try:
            obj = json.loads(match.group(1))
        except Exception:
            continue
        if isinstance(obj, dict) and obj.get("@type") == "JobPosting":
            return obj
    return None


def _parse_radancy_cards(fragment_html: str) -> list[dict[str, str]]:
    soup = BeautifulSoup(fragment_html, "lxml")
    cards: list[dict[str, str]] = []
    seen_hrefs: set[str] = set()
    for a in soup.select('a[href*="/job/"]'):
        href = str(a.get("href") or "").strip()
        if not href or href in seen_hrefs:
            continue
        seen_hrefs.add(href)
        li = a.find_parent("li")
        title_el = a.find(["h2", "h3"])
        title = html.unescape(
            (title_el.get_text(" ", strip=True) if title_el else None)
            or str(a.get("data-title") or "")
            or a.get_text(" ", strip=True)
        ).strip()
        loc_el = (li.select_one("span.job-location, span.location, .job-location") if li else None)
        loc_text = loc_el.get_text(" ", strip=True) if loc_el else ""
        if not loc_text:
            # Fallback to URL slug segment `/job/<city>/...` or `/<lang>/job/<city>/...`
            parts = [p for p in href.strip("/").split("/") if p]
            job_idx = next((i for i, p in enumerate(parts) if p.lower() == "job"), -1)
            if job_idx >= 0 and len(parts) > job_idx + 1:
                loc_text = parts[job_idx + 1].replace("-", " ").title()
        job_id = str(a.get("data-job-id") or (li.get("data-intuit-jobid") if li else None) or "").strip()
        if not job_id:
            parts = [p for p in href.strip("/").split("/") if p]
            job_id = parts[-1] if parts else href
        category = str(li.get("data-category") or "").strip() if li else ""
        cards.append(
            {
                "href": href,
                "title": title,
                "location": loc_text,
                "job_id": job_id,
                "category": category,
            }
        )
    return cards


class RadancyConnector(JobBoardConnector):
    """Connector for Radancy / TalentBrew career sites using /search-jobs/results."""

    provider_name = "Radancy"
    connector_name = "radancy_talentbrew"

    def __init__(
        self,
        *,
        max_pages: int = 15,
        max_jobs: int = 250,
        fetch_details: bool = True,
        detail_budget: int = 40,
    ) -> None:
        self.max_pages = max_pages
        self.max_jobs = max_jobs
        self.fetch_details = fetch_details
        self.detail_budget = detail_budget

    async def fetch_jobs(
        self,
        target: CompanyBoardTarget,
        client: AsyncHttpClient,
    ) -> ConnectorDiscoveryResult:
        host = (target.board_host or "").strip()
        raw_site = (target.board_site or "").strip()
        if not host or not raw_site:
            return build_non_fetch_result(
                target,
                connector_name=self.connector_name,
                status=DiscoveryStatus.UNSUPPORTED,
                error_details=f"Missing verified Radancy host/orgId for '{target.company_name}'",
            )

        # Support either numeric OrganizationIds (`27595`) or custom path spec (`/en/search-jobs|5|Section 29 - Search Results`)
        search_path = "/search-jobs/results"
        org_id: str | None = raw_site
        search_type: str | int = 1
        module_name = "Search Results"
        per_page = 15
        strict_local_india = False
        if "|" in raw_site:
            parts = raw_site.split("|", 2)
            base_prefix = parts[0].strip().rstrip("/") or "/search-jobs"
            search_path = f"{base_prefix}/results"
            search_type = int(parts[1]) if len(parts) > 1 and parts[1].strip().isdigit() else 5
            module_name = parts[2].strip() if len(parts) > 2 and parts[2].strip() else "Section 29 - Search Results"
            org_id = None
            per_page = 100
            strict_local_india = True

        started_at = utcnow()
        t0 = time.monotonic()
        base_results = f"https://{host}{search_path}"

        raw_jobs: list[DiscoveredRawJob] = []
        warnings: list[str] = []
        seen_ids: set[str] = set()
        pages_fetched = 0
        page_num = 1
        last_status: int | None = None
        partial_reason: str | None = None
        first_endpoint = ""
        detail_budget_left = self.detail_budget

        while pages_fetched < self.max_pages:
            params: dict[str, Any] = {
                "ActiveFacetID": "0",
                "CurrentPage": page_num,
                "RecordsPerPage": per_page,
                "Distance": 50,
                "RadiusUnitType": 0,
                "Keywords": "",
                "ShowRadius": "False",
                "IsPagination": "True" if page_num > 1 else "False",
                "SearchResultsModuleName": module_name,
                "SearchFiltersModuleName": "Search Filters",
            }
            if org_id is not None:
                params["OrganizationIds"] = org_id
            if target.india_first:
                params.update(
                    {
                        "Location": "India",
                        "SearchType": search_type,
                        "LocationType": 2,
                        "LocationPath": "1269750",
                        "Latitude": "22",
                        "Longitude": "79",
                    }
                )
            endpoint = f"{base_results}?{urlencode(params)}"
            if not first_endpoint:
                first_endpoint = endpoint

            res = await client.get(
                endpoint,
                headers={"Accept": "application/json", "X-Requested-With": "XMLHttpRequest"},
            )
            last_status = res.status_code
            parsed, err_status, err_msg = parse_json_api_response(res)
            if err_status is not None:
                if pages_fetched == 0:
                    return build_discovery_result(
                        target,
                        connector_name=self.connector_name,
                        source_endpoint=endpoint,
                        status=err_status,
                        raw_jobs=[],
                        started_at=started_at,
                        duration_ms=int((time.monotonic() - t0) * 1000),
                        pages_fetched=0,
                        http_status=last_status,
                        error_details=err_msg,
                        source_coverage=SourceCoverage.NONE,
                    )
                partial_reason = f"Radancy pagination interrupted at page={page_num}: {err_msg}"
                break

            frag_html = parsed.get("results") if isinstance(parsed, dict) else None
            if not isinstance(frag_html, str):
                msg = f"Unexpected Radancy JSON structure on page={page_num}"
                if pages_fetched == 0:
                    return build_discovery_result(
                        target,
                        connector_name=self.connector_name,
                        source_endpoint=endpoint,
                        status=DiscoveryStatus.FAILED,
                        raw_jobs=[],
                        started_at=started_at,
                        duration_ms=int((time.monotonic() - t0) * 1000),
                        pages_fetched=0,
                        http_status=last_status,
                        error_details=msg,
                        source_coverage=SourceCoverage.NONE,
                    )
                partial_reason = msg
                break

            pages_fetched += 1
            cards = _parse_radancy_cards(frag_html)
            if not cards:
                break

            new_on_page = 0
            for card in cards:
                ext_id = card["job_id"] or card["href"]
                if ext_id in seen_ids:
                    continue
                seen_ids.add(ext_id)
                new_on_page += 1
                if len(raw_jobs) >= self.max_jobs:
                    partial_reason = f"Stopped at configured max_jobs={self.max_jobs} cap"
                    break

                loc_text = card["location"]
                if strict_local_india:
                    if target.india_first and not is_india_or_remote_india(
                        locations=[loc_text] if loc_text else [],
                        workplace_text=loc_text,
                    ):
                        continue
                    loc_formatted = loc_text
                else:
                    loc_formatted = (
                        f"{loc_text}, India"
                        if target.india_first and loc_text and "india" not in loc_text.lower()
                        else loc_text
                    )
                    if target.india_first and loc_formatted and not is_india_or_remote_india(
                        country_code="India" if loc_formatted.endswith("India") else None,
                        locations=[loc_formatted],
                        workplace_text=loc_formatted,
                    ):
                        continue

                job_url = card["href"] if card["href"].startswith("http") else f"https://{host}{card['href']}"
                desc: str | None = None
                published_at: str | None = None
                emp_type: str | None = None

                skip_detail = bool(card["title"] and _RADANCY_SKIP_DETAIL_TITLE_RX.search(card["title"]))
                if self.fetch_details and not skip_detail and detail_budget_left > 0:
                    detail_budget_left -= 1
                    dres = await client.get(job_url, headers={"Accept": "text/html,application/xhtml+xml"})
                    if not dres.error and dres.status_code == 200:
                        posting = _extract_jobposting_ld(dres.text)
                        if posting:
                            if isinstance(posting.get("description"), str):
                                desc = posting["description"]
                            if isinstance(posting.get("datePosted"), str):
                                published_at = posting["datePosted"]
                            if isinstance(posting.get("employmentType"), str):
                                emp_type = posting["employmentType"]

                raw_jobs.append(
                    DiscoveredRawJob(
                        company_id=target.company_id,
                        source_provider="Radancy",
                        connector_name="radancy_talentbrew",
                        source_board_identifier=target.ats_identifier or org_id or host,
                        source_scope=target.source_scope,
                        external_job_id=ext_id,
                        original_title=card["title"] or None,
                        original_description=desc,
                        original_location=join_unique_locations(loc_formatted) if loc_formatted else None,
                        department=card["category"] or None,
                        category=card["category"] or None,
                        employment_type_raw=emp_type,
                        published_at=published_at,
                        original_job_url=job_url,
                        application_url=job_url,
                        source_url=endpoint,
                        raw_payload=dict(card),
                        extraction_metadata={
                            "radancy_host": host,
                            "radancy_org_id": org_id,
                            "detail_fetched": desc is not None,
                        },
                    )
                )

            if partial_reason or new_on_page == 0 or len(cards) < per_page:
                break
            page_num += 1

        if partial_reason:
            status = DiscoveryStatus.PARTIAL
            coverage = SourceCoverage.PARTIAL
            pagination_complete = False
            warnings.append(partial_reason)
        elif not raw_jobs:
            status = DiscoveryStatus.EMPTY_SUCCESS
            coverage = SourceCoverage.FULL
            pagination_complete = True
        else:
            status = DiscoveryStatus.SUCCESS
            coverage = SourceCoverage.FULL
            pagination_complete = True

        return build_discovery_result(
            target,
            connector_name=self.connector_name,
            source_endpoint=first_endpoint or base_results,
            status=status,
            raw_jobs=raw_jobs,
            started_at=started_at,
            duration_ms=int((time.monotonic() - t0) * 1000),
            pages_fetched=pages_fetched,
            http_status=last_status,
            error_details=partial_reason,
            warnings=warnings,
            is_full_sync=(not partial_reason and not target.india_first),
            pagination_complete=pagination_complete,
            source_coverage=coverage,
        )
