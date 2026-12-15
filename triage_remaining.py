#!/usr/bin/env python
"""
triage_remaining.py - stage 2 for PARTIALLY_VERIFIED companies the first probe could not match.

Self-contained (no other project file needed). Run from the repo root:

    python scripts\\triage_remaining.py --limit 5
    python scripts\\triage_remaining.py                  # all remaining (reads data/ats_probe_report.json)
    python scripts\\triage_remaining.py --browser        # also render JS-only careers pages (needs Playwright)
    python scripts\\triage_remaining.py --from-manual data\\ats_triage_manual.csv   # after you fill the manual sheet

Per company it: fetches the careers page + up to 3 same-site jobs/apply links, extracts references to
Greenhouse/Lever/Ashby/SmartRecruiters (probed with the live APIs), Workday (verified via the site's own
CXS jobs endpoint), Workable and Recruitee (public APIs), and notes other vendors (iCIMS, Oracle,
SuccessFactors, PyjamaHR, Darwinbox, ...).

Outcomes:
  CONFIRMED   live API verified a board the careers page itself references -> ats_triage_batch.json
  DETECTED    vendor seen on the page but no public API to verify -> manual sheet (check, then fill in)
  NO_SIGNAL   page loaded but nothing found (custom portal or JS-only)       -> manual sheet
  BLOCKED     page did not return 200 (403/429/robots/timeouts); NO bypass is attempted -> manual sheet
  PARKED      proprietary big-tech portal or non-careers URL

--browser only renders pages that already returned HTTP 200 and passed robots.txt; it never retries blocked pages.
Never writes to the database.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import re
import sys
from dataclasses import dataclass
from datetime import date
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx

USER_AGENT = "InternTrackerATSProbe/1.0 (personal, non-commercial research)"
ROBOT_UA = "InternTrackerATSProbe"

QUERY = """
SELECT co.priority, co.company_name, co.ats_provider, co.careers_url
FROM companies co JOIN company_enrichments e ON co.company_id = e.company_id
WHERE e.enrichment_status = 'PARTIALLY_VERIFIED'
ORDER BY co.priority, co.company_name
"""

# Big-tech proprietary portals / non-careers URLs: no public board API, skipped unless --no-skip
PROPRIETARY = {"google", "apple", "microsoft", "meta (facebook)", "amazon (aws)", "linkedin", "bank of india"}

BOARD_URLS = {
    "Greenhouse": "https://boards.greenhouse.io/{slug}",
    "Lever": "https://jobs.lever.co/{slug}",
    "Ashby": "https://jobs.ashbyhq.com/{slug}",
    "SmartRecruiters": "https://jobs.smartrecruiters.com/{slug}",
}

PAGE_SLUG_RX = {
    "Greenhouse": re.compile(r"greenhouse\.io/(?:embed/job_board(?:/js)?\?for=|v1/boards/)?([A-Za-z0-9_-]+)"),
    "Lever": re.compile(r"jobs(?:\.eu)?\.lever\.co/([A-Za-z0-9_.-]+)"),
    "Ashby": re.compile(r"jobs\.ashbyhq\.com/([A-Za-z0-9_.%-]+)"),
    "SmartRecruiters": re.compile(r"smartrecruiters\.com/([A-Za-z0-9_.-]+)"),
}
JUNK_SLUGS = {"embed", "jobs", "job_board", "careers", "api", "v1", "boards", "assets", "static",
              "js", "company", "oneclick-ui", "posting-api", "favicon.ico"}

HINT_RX = {
    "Workday": re.compile(r"[\w.-]+\.myworkdayjobs\.com(?:/[\w./%-]*)?"),
    "iCIMS": re.compile(r"[\w.-]+\.icims\.com"),
    "Oracle": re.compile(r"[\w.-]+\.oraclecloud\.com/hcmUI[\w./%-]*"),
    "SuccessFactors": re.compile(r"[\w.-]*successfactors\.(?:com|eu)[\w./%-]*"),
    "Workable": re.compile(r"apply\.workable\.com/[\w-]+"),
    "PyjamaHR": re.compile(r"pyjamahr\.com/[\w-]+"),
    "Darwinbox": re.compile(r"[\w.-]+\.darwinbox\.in"),
    "Zoho Recruit": re.compile(r"[\w.-]+\.zohorecruit\.(?:com|in)"),
    "Keka": re.compile(r"[\w.-]+\.keka\.com/careers"),
    "Eightfold": re.compile(r"[\w.-]+\.eightfold\.ai"),
    "Recruitee": re.compile(r"[\w-]+\.recruitee\.com"),
    "BambooHR": re.compile(r"[\w-]+\.bamboohr\.com"),
    "Gem": re.compile(r"jobs\.gem\.com/[\w-]+"),
}

INDIA_RE = re.compile(r"\b(india|bengaluru|bangalore|chennai|hyderabad|mumbai|pune|gurgaon|gurugram|"
                      r"noida|delhi|kolkata|ahmedabad)\b", re.I)

STOP = {"inc", "ltd", "limited", "llc", "pvt", "private", "technologies", "technology", "systems",
        "labs", "group", "global", "corp", "corporation", "company", "co", "india", "the",
        "solutions", "services"}
SKIP_LABELS = {"pyjamahr", "linkedin", "myworkdayjobs", "icims", "smartrecruiters", "lever",
               "greenhouse", "ashbyhq", "workable", "gem", "group"}


@dataclass
class Company:
    priority: str
    name: str
    ats: str
    url: str


@dataclass
class Resp:
    status: int
    text: str = ""
    url: str = ""
    error: str | None = None

    def json(self):
        try:
            return json.loads(self.text)
        except ValueError:
            return None


# --------------------------------------------------------------------------- HTTP

class Fetcher:
    """Per-host rate limiting, robots.txt checks, retry with exponential backoff."""

    def __init__(self, client: httpx.AsyncClient, interval: float):
        self.client = client
        self.interval = interval
        self.requests = 0
        self._next: dict[str, float] = {}
        self._host_locks: dict[str, asyncio.Lock] = {}
        self._robots: dict[str, RobotFileParser | None | bool] = {}
        self._robots_locks: dict[str, asyncio.Lock] = {}

    async def _wait(self, host: str) -> None:
        lock = self._host_locks.setdefault(host, asyncio.Lock())
        async with lock:
            loop = asyncio.get_running_loop()
            delay = self._next.get(host, 0.0) - loop.time()
            if delay > 0:
                await asyncio.sleep(delay)
            self._next[host] = loop.time() + self.interval

    async def _raw_get(self, url: str, retries: int = 3) -> Resp:
        host = urlparse(url).netloc
        for attempt in range(retries + 1):
            await self._wait(host)
            self.requests += 1
            try:
                r = await self.client.get(url)
            except httpx.HTTPError as exc:
                if attempt == retries:
                    return Resp(0, error=type(exc).__name__, url=url)
                await asyncio.sleep(2 ** attempt)
                continue
            if r.status_code in (429, 500, 502, 503, 504) and attempt < retries:
                ra = r.headers.get("retry-after", "")
                await asyncio.sleep(min(float(ra), 60) if ra.isdigit() else 2 ** (attempt + 1))
                continue
            return Resp(r.status_code, r.text[:2_000_000], str(r.url))
        return Resp(0, error="exhausted", url=url)

    async def allowed(self, url: str) -> bool:
        p = urlparse(url)
        origin = f"{p.scheme}://{p.netloc}"
        lock = self._robots_locks.setdefault(origin, asyncio.Lock())
        async with lock:
            if origin not in self._robots:
                r = await self._raw_get(origin + "/robots.txt")
                if r.status == 200:
                    rp = RobotFileParser()
                    rp.parse(r.text.splitlines())
                    self._robots[origin] = rp
                elif 400 <= r.status < 500:
                    self._robots[origin] = None      # no robots.txt -> allowed
                else:
                    self._robots[origin] = False     # unreachable/5xx -> be conservative
        rp = self._robots[origin]
        if rp is None:
            return True
        if rp is False:
            return False
        return rp.can_fetch(ROBOT_UA, url)

    async def get(self, url: str) -> Resp:
        if not await self.allowed(url):
            return Resp(0, error="robots_disallowed", url=url)
        return await self._raw_get(url)


# --------------------------------------------------------------------------- names / slugs

def tokens(s: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", s.lower().replace("&", " and "))


def norm(s: str) -> str:
    toks = tokens(s)
    kept = [t for t in toks if t not in STOP] or toks
    return "".join(kept)


def name_variants(name: str) -> set[str]:
    base = re.sub(r"\([^)]*\)", "", name)
    parens = re.findall(r"\(([^)]*)\)", name)
    return {n for n in (norm(base), *(norm(p) for p in parens)) if n}


def names_match(seen: str, variants: set[str]) -> bool:
    n = norm(seen)
    if not n:
        return False
    for v in variants:
        if n == v:
            return True
        short, long_ = sorted((n, v), key=len)
        if len(short) >= 4 and short in long_ and len(short) / len(long_) >= 0.6:
            return True
        if SequenceMatcher(None, n, v).ratio() >= 0.88:
            return True
    return False


def domain_label(url: str) -> str | None:
    host = urlparse(url).netloc.lower().split(":")[0]
    parts = [p for p in host.split(".") if p]
    if len(parts) < 2:
        return None
    label = parts[-3] if len(parts) >= 3 and parts[-2] in {"co", "com", "org", "net", "gov"} else parts[-2]
    return None if label in SKIP_LABELS or len(label) < 3 else label


def slug_candidates(c: Company, page_slugs: list[str], provider: str) -> list[str]:
    base = re.sub(r"\([^)]*\)", "", c.name)
    toks = tokens(base)
    core = [t for t in toks if t not in STOP] or toks
    out = list(page_slugs)
    others = ["".join(core), "-".join(core), "".join(toks), "-".join(toks)]
    for p in re.findall(r"\(([^)]*)\)", c.name):
        others.append("".join(tokens(p)))
    dl = domain_label(c.url)
    if dl:
        others.append(dl)
    if provider == "SmartRecruiters":
        others.append("".join(re.findall(r"[A-Za-z0-9]+", base)))   # case-preserving, e.g. AgniKulCosmos
    seen: set[str] = set()
    res: list[str] = []
    for s in out + others:
        if s and re.fullmatch(r"[A-Za-z0-9._%-]+", s) and s not in seen:
            seen.add(s)
            res.append(s)
    return res[: len(page_slugs) + 6]


# --------------------------------------------------------------------------- provider probes

def make_hit(provider, slug, api_url, titles, urls, locs, name_seen=None) -> dict:
    return {
        "provider": provider,
        "slug": slug,
        "api_url": api_url,
        "board_url": BOARD_URLS[provider].format(slug=slug),
        "job_count": len(titles),
        "india_jobs": sum(1 for loc in locs if loc and INDIA_RE.search(loc)),
        "name_seen": name_seen,
        "sample_titles": titles[:3],
        "sample_urls": urls[:2],
    }


async def probe_greenhouse(f: Fetcher, slug: str) -> dict | None:
    api = f"https://boards-api.greenhouse.io/v1/boards/{slug}"
    r = await f.get(api)
    meta = r.json() if r.status == 200 else None
    if not isinstance(meta, dict):
        return None
    jr = await f.get(api + "/jobs")
    data = jr.json() if jr.status == 200 else None
    jobs = data.get("jobs", []) if isinstance(data, dict) else []
    return make_hit("Greenhouse", slug, api,
                    [j.get("title", "") for j in jobs],
                    [j.get("absolute_url", "") for j in jobs],
                    [(j.get("location") or {}).get("name", "") for j in jobs],
                    meta.get("name"))


async def probe_lever(f: Fetcher, slug: str) -> dict | None:
    api = f"https://api.lever.co/v0/postings/{slug}?mode=json"
    r = await f.get(api)
    data = r.json() if r.status == 200 else None
    if not isinstance(data, list):
        return None
    return make_hit("Lever", slug, api,
                    [p.get("text", "") for p in data],
                    [p.get("hostedUrl", "") for p in data],
                    [(p.get("categories") or {}).get("location", "") or "" for p in data])


async def probe_ashby(f: Fetcher, slug: str) -> dict | None:
    api = f"https://api.ashbyhq.com/posting-api/job-board/{slug}"
    r = await f.get(api)
    data = r.json() if r.status == 200 else None
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
        return None
    jobs = data["jobs"]
    locs = []
    for j in jobs:
        country = ((j.get("address") or {}).get("postalAddress") or {}).get("addressCountry") or ""
        locs.append(f"{j.get('location') or ''} {country}")
    return make_hit("Ashby", slug, api,
                    [j.get("title", "") for j in jobs],
                    [j.get("jobUrl", "") for j in jobs], locs)


async def probe_smartrecruiters(f: Fetcher, slug: str) -> dict | None:
    api = f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=100"
    r = await f.get(api)
    data = r.json() if r.status == 200 else None
    if not isinstance(data, dict) or not data.get("content"):
        return None          # SmartRecruiters answers 200 for unknown ids; empty content = no board
    posts = data["content"]
    name = (posts[0].get("company") or {}).get("name")
    locs = []
    for p in posts:
        loc = p.get("location") or {}
        locs.append(f"{loc.get('city', '')} {'India' if str(loc.get('country', '')).lower() == 'in' else ''}")
    return make_hit("SmartRecruiters", slug, api,
                    [p.get("name", "") for p in posts],
                    [f"https://jobs.smartrecruiters.com/{slug}/{p.get('id', '')}" for p in posts],
                    locs, name)


PROBES = {
    "Greenhouse": probe_greenhouse,
    "Lever": probe_lever,
    "Ashby": probe_ashby,
    "SmartRecruiters": probe_smartrecruiters,
}


# --------------------------------------------------------------------------- classification

def classify(hit: dict, variants: set[str], dlabel: str | None, page_slugs: list[str]) -> None:
    ev: list[str] = []
    slug = hit["slug"]
    if slug.lower() in {s.lower() for s in page_slugs}:
        ev.append("careers_page_reference")
    name_ok = None
    if hit.get("name_seen"):
        name_ok = names_match(hit["name_seen"], variants)
        ev.append("api_name_match" if name_ok else "api_name_mismatch")
    if norm(slug) in variants or (dlabel and slug.lower() == dlabel):
        ev.append("slug_matches_company")
    hit["evidence"] = ev
    if "careers_page_reference" in ev or name_ok:
        hit["confidence"] = "HIGH"
    elif name_ok is False:
        hit["confidence"] = "REJECTED"
    elif "slug_matches_company" in ev and hit["job_count"] > 0:
        hit["confidence"] = "MEDIUM"
    else:
        hit["confidence"] = "REJECTED"




def build_batch_entry(res: dict, best: dict) -> dict:
    """ADAPT THIS to the exact schema that `enrich_companies.py manual-verify --input` expects."""
    return {
        "company_name": res["company"],
        "careers_url": res["careers_url"],
        "ats_provider": best["provider"],
        "ats_identifier": best["slug"],
        "ats_board_url": best["board_url"],
        "evidence_url": best["api_url"],
        "evidence_note": (f"Live API probe {date.today().isoformat()}: {best['confidence']} "
                          f"({', '.join(best['evidence'])}); {best['job_count']} open jobs, "
                          f"{best['india_jobs']} India-located"),
    }



def run_async(coro) -> None:
    """asyncio.run() that also works inside Jupyter/Colab, where an event loop is already running."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        asyncio.run(coro)
        return
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=1) as ex:
        ex.submit(asyncio.run, coro).result()





WORKDAY_RX = re.compile(r"https?://([\w-]+)\.(wd\d+)\.myworkdayjobs\.com(?:/[a-z]{2}-[A-Z]{2})?/([\w%-]+)", re.I)
WD_JUNK = {"login", "wday", "assets", "favicon.ico", "robots.txt"}
WORKABLE_RX = re.compile(r"apply\.workable\.com/([\w-]+)")
RECRUITEE_RX = re.compile(r"https?://([\w-]+)\.recruitee\.com")
VENDOR_JUNK = {"api", "j", "widget", "www", "careers", "app"}
LINK_RX = re.compile(r"""(?:href|src)\s*=\s*["']([^"']+)["']""", re.I)
JOBLINK_RX = re.compile(r"(job|opening|position|vacanc|apply|search|join|career|opportunit)", re.I)
ASSET_RX = re.compile(r"\.(css|js|png|jpe?g|gif|svg|woff2?|ico|pdf|xml)(\?|$)", re.I)


class Fetcher2(Fetcher):
    """Fetcher + robots-checked JSON POST (needed for Workday's CXS endpoint)."""

    async def post_json(self, url: str, payload: dict) -> Resp:
        if not await self.allowed(url):
            return Resp(0, error="robots_disallowed", url=url)
        host = urlparse(url).netloc
        for attempt in range(3):
            await self._wait(host)
            self.requests += 1
            try:
                r = await self.client.post(url, json=payload)
            except httpx.HTTPError:
                await asyncio.sleep(2 ** attempt)
                continue
            if r.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                await asyncio.sleep(2 ** (attempt + 1))
                continue
            return Resp(r.status_code, r.text[:2_000_000], str(r.url))
        return Resp(0, error="post_failed", url=url)


# --------------------------------------------------------------------------- page collection

async def collect(f: Fetcher2, url: str) -> tuple[object, str]:
    r = await f.get(url)
    if r.status != 200:
        return (r.status or r.error), ""
    blob = r.text + " " + r.url
    host = urlparse(r.url).netloc
    links: list[str] = []
    for m in LINK_RX.finditer(r.text):
        u = urljoin(r.url, m.group(1)).split("#")[0]
        if (urlparse(u).netloc == host and JOBLINK_RX.search(urlparse(u).path + "?" + urlparse(u).query)
                and not ASSET_RX.search(u) and u != r.url and u not in links):
            links.append(u)
    for u in links[:3]:
        rr = await f.get(u)
        if rr.status == 200:
            blob += "\n" + rr.text + " " + rr.url
    return 200, blob


async def render(browser, url: str) -> str:
    """Headless render; also captures every network request URL (SPAs call their ATS from JS)."""
    ctx = await browser.new_context(user_agent=USER_AGENT)
    page = await ctx.new_page()
    seen: list[str] = []
    page.on("request", lambda req: seen.append(req.url))
    try:
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=25000)
            await page.wait_for_timeout(6000)      # let the SPA fire its job-board XHRs (networkidle often never fires)
        except Exception:
            pass                                    # keep whatever was captured so far
        try:
            html = await page.content()
            frames = [fr.url for fr in page.frames]
        except Exception:
            html, frames = "", []
    finally:
        await ctx.close()
    return " ".join([html, *frames, *seen])


def extract(blob: str) -> dict:
    blob = blob.replace("\\/", "/")
    slugs: dict[str, list[str]] = {}
    for provider, rx in PAGE_SLUG_RX.items():
        found: list[str] = []
        for m in rx.finditer(blob):
            s = m.group(1).rstrip("/.")
            if s and s.lower() not in JUNK_SLUGS and s not in found:
                found.append(s)
        if found:
            slugs[provider] = found[:3]
    workday: list[tuple[str, str, str]] = []
    for m in WORKDAY_RX.finditer(blob):
        tenant, dc, site = m.groups()
        t = (f"{tenant}.{dc}.myworkdayjobs.com", tenant, site)
        if site.lower() not in WD_JUNK and t not in workday:
            workday.append(t)
    workable = [s for s in dict.fromkeys(WORKABLE_RX.findall(blob)) if s.lower() not in VENDOR_JUNK][:2]
    recruitee = [s for s in dict.fromkeys(RECRUITEE_RX.findall(blob)) if s.lower() not in VENDOR_JUNK][:2]
    hints = {}
    for name, rx in HINT_RX.items():
        m = rx.search(blob)
        if m:
            hints[name] = m.group(0)[:120]
    return {"slugs": slugs, "workday": workday[:2], "workable": workable, "recruitee": recruitee, "hints": hints}


# --------------------------------------------------------------------------- verifiers

async def verify_workday(f: Fetcher2, host: str, tenant: str, site: str) -> dict | None:
    api = f"https://{host}/wday/cxs/{tenant}/{site}/jobs"
    body = {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": ""}
    r = await f.post_json(api, body)
    d = r.json() if r.status == 200 else None
    if not isinstance(d, dict) or "jobPostings" not in d:
        return None
    ri = await f.post_json(api, {**body, "limit": 1, "searchText": "India"})
    di = ri.json() if ri.status == 200 else None
    india = di.get("total", 0) if isinstance(di, dict) else 0
    posts = d["jobPostings"]
    return {"provider": "Workday", "slug": f"{tenant}/{site}", "api_url": api,
            "board_url": f"https://{host}/{site}", "job_count": d.get("total", len(posts)),
            "india_jobs": india, "name_seen": None,
            "sample_titles": [p.get("title", "") for p in posts[:3]], "sample_urls": [],
            "evidence": ["careers_page_reference", "workday_cxs_api_ok"], "confidence": "HIGH"}


async def verify_workable(f: Fetcher2, slug: str) -> dict | None:
    api = f"https://apply.workable.com/api/v1/widget/accounts/{slug}"
    r = await f.get(api)
    d = r.json() if r.status == 200 else None
    if not isinstance(d, dict) or "jobs" not in d:
        return None
    jobs = d["jobs"]
    return {"provider": "Workable", "slug": slug, "api_url": api,
            "board_url": f"https://apply.workable.com/{slug}/", "job_count": len(jobs),
            "india_jobs": sum(1 for j in jobs if INDIA_RE.search(f"{j.get('city', '')} {j.get('country', '')}")),
            "name_seen": d.get("name"), "sample_titles": [j.get("title", "") for j in jobs[:3]],
            "sample_urls": [j.get("url", "") for j in jobs[:2]]}


async def verify_recruitee(f: Fetcher2, slug: str) -> dict | None:
    api = f"https://{slug}.recruitee.com/api/offers/"
    r = await f.get(api)
    d = r.json() if r.status == 200 else None
    if not isinstance(d, dict) or not isinstance(d.get("offers"), list):
        return None
    offers = d["offers"]
    return {"provider": "Recruitee", "slug": slug, "api_url": api, "board_url": f"https://{slug}.recruitee.com/",
            "job_count": len(offers),
            "india_jobs": sum(1 for o in offers if INDIA_RE.search(f"{o.get('city', '')} {o.get('country', '')}")),
            "name_seen": offers[0].get("company_name") if offers else None,
            "sample_titles": [o.get("title", "") for o in offers[:3]],
            "sample_urls": [o.get("careers_url", "") for o in offers[:2]]}


# --------------------------------------------------------------------------- per company

async def triage(f: Fetcher2, browser, bsem: asyncio.Semaphore, c: Company) -> dict:
    status, blob = await collect(f, c.url)
    mode = "static"
    found = extract(blob) if blob else extract("")
    nothing = not (found["slugs"] or found["workday"] or found["workable"] or found["recruitee"] or found["hints"])
    if browser and status == 200 and nothing:
        async with bsem:
            blob += " " + await render(browser, c.url)
        found = extract(blob)
        mode = "browser"

    variants, dlabel = name_variants(c.name), domain_label(c.url)
    hits: list[dict] = []
    for provider, slugs in found["slugs"].items():
        for slug in slugs:
            hit = await PROBES[provider](f, slug)
            if hit:
                classify(hit, variants, dlabel, [slug])      # page-referenced -> HIGH
                hits.append(hit)
    for host, tenant, site in found["workday"]:
        hit = await verify_workday(f, host, tenant, site)
        if hit:
            hits.append(hit)
    for slug in found["workable"]:
        hit = await verify_workable(f, slug)
        if hit:
            classify(hit, variants, dlabel, [slug])
            hits.append(hit)
    for slug in found["recruitee"]:
        hit = await verify_recruitee(f, slug)
        if hit:
            classify(hit, variants, dlabel, [slug])
            hits.append(hit)

    good = sorted((h for h in hits if h["confidence"] == "HIGH"), key=lambda h: -h["job_count"])
    hints = dict(found["hints"])
    for host, tenant, site in found["workday"]:
        hints.setdefault("Workday", f"https://{host}/{site}")
    if good:
        outcome = "CONFIRMED"
    elif hints or found["slugs"] or found["workable"] or found["recruitee"]:
        outcome = "DETECTED"
    elif status != 200:
        outcome = "BLOCKED"
    else:
        outcome = "NO_SIGNAL"
    return {"priority": c.priority, "company": c.name, "careers_url": c.url, "page_status": status,
            "mode": mode, "outcome": outcome, "best": good[0] if good else None, "hints": hints,
            "unverified_refs": {k: v for k, v in found["slugs"].items() if not any(h["provider"] == k for h in good)}}


ACTIONS = {
    "DETECTED": "Open the hinted URL, confirm it is this company's job board, then fill the blank columns",
    "NO_SIGNAL": "Open careers page, click a job's Apply button, note the domain it lands on (custom portal if same site)",
    "BLOCKED": "Page refused automated fetch - open it in a normal browser and check where jobs/Apply links go",
    "PARKED": "Proprietary portal / non-careers URL - fix careers_url or leave as is",
}


def write_outputs(results: list[dict], out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "ats_triage_report.json").write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")

    with (out_dir / "ats_triage_report.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["priority", "company", "outcome", "provider", "identifier", "jobs", "india_jobs",
                    "page_status", "mode", "hints", "careers_url"])
        for r in results:
            b = r["best"] or {}
            w.writerow([r["priority"], r["company"], r["outcome"], b.get("provider", ""), b.get("slug", ""),
                        b.get("job_count", ""), b.get("india_jobs", ""), r["page_status"], r["mode"],
                        "; ".join(f"{k}={v}" for k, v in r["hints"].items()), r["careers_url"]])

    batch = [build_batch_entry(r, r["best"]) for r in results if r["outcome"] == "CONFIRMED"]
    (out_dir / "ats_triage_batch.json").write_text(json.dumps(batch, indent=2, ensure_ascii=False), encoding="utf-8")

    with (out_dir / "ats_triage_manual.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["priority", "company", "careers_url", "outcome", "detected_hints", "what_to_do",
                    "ats_provider", "ats_identifier", "evidence_url", "evidence_note"])   # last 4: fill in by hand
        for r in results:
            if r["outcome"] != "CONFIRMED":
                w.writerow([r["priority"], r["company"], r["careers_url"], r["outcome"],
                            "; ".join(f"{k}={v}" for k, v in {**r['hints'], **{k: ','.join(v) for k, v in r['unverified_refs'].items()}}.items()),
                            ACTIONS.get(r["outcome"], ""), "", "", "", ""])


def from_manual(path: Path, out: Path) -> None:
    batch = []
    with path.open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            if row.get("ats_provider", "").strip() and row.get("evidence_url", "").strip():
                batch.append({
                    "company_name": row["company"], "careers_url": row["careers_url"],
                    "ats_provider": row["ats_provider"].strip(), "ats_identifier": row.get("ats_identifier", "").strip(),
                    "ats_board_url": row["evidence_url"].strip(), "evidence_url": row["evidence_url"].strip(),
                    "evidence_note": row.get("evidence_note", "").strip() or "Manually verified from careers page",
                })
    out.write_text(json.dumps(batch, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"{len(batch)} filled rows -> {out}")


# --------------------------------------------------------------------------- main

async def main_async(args) -> None:
    if not Path(args.report).exists():
        sys.exit(f"Stage-1 report not found: {args.report}. Run probe_ats_boards.py first, or pass --report PATH.")
    rows = json.loads(Path(args.report).read_text(encoding="utf-8"))
    also = {n.lower() for n in args.also}
    todo = [r for r in rows if r["best"] is None or r["best"]["confidence"] != "HIGH" or r["company"].lower() in also]
    if args.only:
        todo = [r for r in todo if args.only.lower() in r["company"].lower()]
    if args.limit:
        todo = todo[: args.limit]
    total = len(todo)
    print(f"Triaging {total} companies")

    pw = browser = None
    if args.browser:
        try:
            from playwright.async_api import async_playwright
        except ImportError:
            sys.exit("Playwright missing: pip install playwright && python -m playwright install chromium")
        pw = await async_playwright().start()
        browser = await pw.chromium.launch()

    results: list[dict] = []
    done = 0
    async with httpx.AsyncClient(
        headers={"User-Agent": USER_AGENT, "Accept": "application/json, text/html;q=0.9, */*;q=0.5"},
        timeout=httpx.Timeout(20.0), follow_redirects=True, limits=httpx.Limits(max_connections=20),
    ) as client:
        f = Fetcher2(client, args.rate)
        sem, bsem = asyncio.Semaphore(args.concurrency), asyncio.Semaphore(2)

        async def worker(r: dict) -> None:
            nonlocal done
            c = Company(r["priority"], r["company"], r["current_ats"], r["careers_url"])
            if c.name.lower() in PROPRIETARY:
                res = {"priority": c.priority, "company": c.name, "careers_url": c.url, "page_status": None,
                       "mode": "-", "outcome": "PARKED", "best": None, "hints": {}, "unverified_refs": {}}
            else:
                async with sem:
                    try:
                        res = await triage(f, browser, bsem, c)
                    except Exception as exc:
                        res = {"priority": c.priority, "company": c.name, "careers_url": c.url,
                               "page_status": repr(exc), "mode": "-", "outcome": "BLOCKED", "best": None,
                               "hints": {}, "unverified_refs": {}}
            done += 1
            b = res["best"]
            detail = f"{b['provider']}:{b['slug']} jobs={b['job_count']} india={b['india_jobs']}" if b else ",".join(res["hints"]) or "-"
            print(f"[{done:3}/{total}] {c.priority} {c.name:<26} {res['outcome']:<9} {detail}", flush=True)
            results.append(res)

        await asyncio.gather(*(worker(r) for r in todo))
        print(f"\nHTTP requests made: {f.requests}")

    if browser:
        await browser.close()
        await pw.stop()

    results.sort(key=lambda r: (r["priority"], r["company"]))
    write_outputs(results, Path(args.out_dir))
    tally: dict[str, int] = {}
    for r in results:
        tally[r["outcome"]] = tally.get(r["outcome"], 0) + 1
    print(f"Outcomes: {tally}")
    print(f"Wrote ats_triage_report.csv/json, ats_triage_batch.json, ats_triage_manual.csv to {args.out_dir}")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--report", default="data/ats_probe_report.json")
    ap.add_argument("--out-dir", default="data")
    ap.add_argument("--also", nargs="*", default=["Pine Labs"], help="HIGH-but-excluded companies to re-triage")
    ap.add_argument("--rate", type=float, default=1.0)
    ap.add_argument("--concurrency", type=int, default=6)
    ap.add_argument("--limit", type=int)
    ap.add_argument("--only")
    ap.add_argument("--browser", action="store_true", help="render JS-only pages (HTTP 200 only) with Playwright")
    ap.add_argument("--from-manual", help="convert a filled ats_triage_manual.csv into ats_triage_manual_batch.json")
    args, _ = ap.parse_known_args(argv)
    if args.from_manual:
        src = Path(args.from_manual)
        from_manual(src, src.with_name("ats_triage_manual_batch.json"))
        return
    try:
        run_async(main_async(args))
    except KeyboardInterrupt:
        sys.exit("Interrupted")


if __name__ == "__main__":
    main()