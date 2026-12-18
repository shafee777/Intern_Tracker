"""Polite, robots.txt-respecting schema.org JobPosting JSON-LD crawler adapter."""

from __future__ import annotations

import json
import re
from typing import Any, Iterator
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

from intern_tracker.http import AsyncHttpClient

_LD_RX = re.compile(
    r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
    re.IGNORECASE | re.DOTALL,
)
_HREF_RX = re.compile(r'href=["\']([^"\'#]+)["\']', re.IGNORECASE)
_LOC_RX = re.compile(r"<loc>\s*([^<\s]+)\s*</loc>", re.IGNORECASE)
_JOBISH_RX = re.compile(
    r"/(jobs?|careers?|openings?|positions?|vacanc\w+|internships?)(/|$|\?|-)",
    re.IGNORECASE,
)


def _iter_jsonld_nodes(obj: Any) -> Iterator[dict[str, Any]]:
    if isinstance(obj, list):
        for item in obj:
            yield from _iter_jsonld_nodes(item)
    elif isinstance(obj, dict):
        yield obj
        for key in ("@graph", "itemListElement", "item"):
            if key in obj:
                yield from _iter_jsonld_nodes(obj[key])


def extract_jobpostings(html: str) -> list[dict[str, Any]]:
    """Extract all schema.org JobPosting dicts recursively from HTML JSON-LD blocks."""
    out: list[dict[str, Any]] = []
    for blob in _LD_RX.findall(html or ""):
        try:
            data = json.loads(blob.strip(), strict=False)
        except ValueError:
            continue
        for node in _iter_jsonld_nodes(data):
            typ = node.get("@type")
            if typ == "JobPosting" or (isinstance(typ, list) and "JobPosting" in typ):
                out.append(node)
    return out


def normalize_jsonld_job(node: dict[str, Any], page_url: str) -> dict[str, Any]:
    """Normalize a schema.org JobPosting object into uniform fields."""
    loc = node.get("jobLocation")
    if isinstance(loc, list):
        loc = loc[0] if loc else None
    addr = loc.get("address", {}) if isinstance(loc, dict) else {}
    parts: list[str] = []
    if isinstance(addr, dict):
        for key in ("addressLocality", "addressRegion", "addressCountry"):
            val = addr.get(key)
            if isinstance(val, dict):
                val = val.get("name")
            if val is not None and str(val).strip():
                parts.append(str(val).strip())
    org = node.get("hiringOrganization")
    company_name = org.get("name") if isinstance(org, dict) else org
    return {
        "title": node.get("title"),
        "company": company_name,
        "location": ", ".join(parts),
        "date_posted": node.get("datePosted"),
        "valid_through": node.get("validThrough"),
        "employment_type": node.get("employmentType"),
        "description": node.get("description"),
        "url": node.get("url") or page_url,
    }


class AsyncRobotsCache:
    """Async per-origin robots.txt cache honoring RFC 9309 status semantics."""

    def __init__(self, client: AsyncHttpClient, user_agent: str | None = None) -> None:
        self._client = client
        self._user_agent = user_agent or client.settings.user_agent
        self._parsers: dict[str, RobotFileParser] = {}

    async def allowed(self, url: str) -> bool:
        parsed = urlparse(url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        if origin not in self._parsers:
            rp = RobotFileParser()
            res = await self._client.get(
                f"{origin}/robots.txt",
                headers={"Accept": "text/plain,*/*"},
            )
            if res.status_code == 200:
                rp.parse(res.text.splitlines())
            elif res.status_code is not None and 400 <= res.status_code < 500:
                # 4xx / blocked robots.txt means no rules published
                rp.parse([])
            elif res.blocked_reason:
                rp.parse([])
            else:
                rp.disallow_all = True
            self._parsers[origin] = rp
        return self._parsers[origin].can_fetch(self._user_agent, url)


async def crawl_jsonld_careers(
    client: AsyncHttpClient,
    start_url: str,
    *,
    max_pages: int = 40,
) -> dict[str, Any]:
    """Politely crawl same-host job URLs + sitemap.xml for schema.org JobPosting JSON-LD."""
    robots = AsyncRobotsCache(client)
    if not await robots.allowed(start_url):
        return {"jobs": [], "error": "robots.txt disallows this path", "structured": False}

    host = urlparse(start_url).netloc
    jobs: list[dict[str, Any]] = []
    visited: set[str] = set()
    queue: list[str] = [start_url]
    last_error: str | None = None

    while queue and len(visited) < max_pages:
        url = queue.pop(0)
        if url in visited or not await robots.allowed(url):
            continue
        visited.add(url)
        res = await client.get(url, headers={"Accept": "text/html,application/xhtml+xml"})
        if res.blocked_reason:
            last_error = res.blocked_reason
            break
        if res.error:
            last_error = res.error
            break
        if not res.ok:
            continue
        for node in extract_jobpostings(res.text):
            jobs.append(normalize_jsonld_job(node, url))
        if url == start_url or len(visited) < 3:
            for href in _HREF_RX.findall(res.text):
                link = urljoin(url, href)
                if urlparse(link).netloc == host and _JOBISH_RX.search(link) and link not in visited:
                    queue.append(link)

    if not jobs and last_error is None:
        sm_url = urljoin(start_url, "/sitemap.xml")
        if await robots.allowed(sm_url):
            sm_res = await client.get(sm_url, headers={"Accept": "application/xml,text/xml"})
            if sm_res.ok:
                urls = [u for u in _LOC_RX.findall(sm_res.text) if _JOBISH_RX.search(u)][:max_pages]
                for url in urls:
                    if url in visited or not await robots.allowed(url):
                        continue
                    visited.add(url)
                    res = await client.get(url, headers={"Accept": "text/html,application/xhtml+xml"})
                    if res.blocked_reason or res.error:
                        last_error = res.blocked_reason or res.error
                        break
                    if res.ok:
                        jobs.extend(normalize_jsonld_job(node, url) for node in extract_jobpostings(res.text))

    seen: set[tuple[str | None, str | None]] = set()
    unique: list[dict[str, Any]] = []
    for job in jobs:
        key = (job.get("url"), job.get("title"))
        if key not in seen:
            seen.add(key)
            unique.append(job)

    return {
        "jobs": unique,
        "error": last_error,
        "structured": bool(unique),
        "pages_visited": len(visited),
    }
