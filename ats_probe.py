#!/usr/bin/env python3
"""
ats_probe.py - detect the ATS behind official careers pages using OBSERVED evidence only.

Pipeline per company (all concurrent):
  1. Static fetch of careers_url (+ up to 4 "View jobs / Apply" links) -> regex ATS signatures
     over final URLs, redirects, HTML, script/iframe/anchor URLs.
  2. (--browser) Headless Chromium for JS-rendered boards: records every network request,
     frame URL and clicks one "jobs" CTA, then re-scans.
  3. Verify with the ATS's public job API when one exists (slug comes from evidence, never guessed).
  4. Emit your JSON schema + a blocked/unreachable report.

Setup (PowerShell):
  pip install httpx beautifulsoup4 playwright
  playwright install chromium
Run:
  python ats_probe.py --input companies.txt --browser --priority P0,P1,P2
Input lines:  P0 | Company Name | https://careers.url
"""
import argparse, asyncio, csv, json, re
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
AGGREGATORS = ("linkedin.com", "naukri.com", "glassdoor.", "unstop.com", "indeed.com")
IGNORE_SLUGS = {"www", "api", "careers", "jobs", "embed", "static", "cdn", "assets", "support", "help",
                "files", "file", "j", "job", "img", "images", "media", "resources", "app"}
NOISE = ("google", "gstatic", "doubleclick", "facebook", "fbcdn", "twitter", "x.com", "linkedin", "youtube",
         "cloudflare", "jsdelivr", "cdnjs", "googleapis", "w3.org", "schema.org", "hubspot", "hs-", "hotjar",
         "clarity.ms", "segment", "cookiebot", "onetrust", "wp.com", "wordpress", "gravatar", "bootstrapcdn",
         "fontawesome", "typekit", "adobe", "nr-data", "newrelic", "sentry", "intercom", "drift", "crisp",
         "tiktok", "instagram", "bing", "yahoo", "apple.com", "github", "unpkg", "jquery", "gtag", "optimizely")
CTA = re.compile(r"open (roles|positions)|view (all )?(jobs|openings|roles|positions)|current openings|"
                 r"search jobs|see (all )?(jobs|roles|openings)|apply|join us|explore opportunities|"
                 r"career portal", re.I)
INDIA = re.compile(r"india|chennai|bengaluru|bangalore|hyderabad|pune|mumbai|gurgaon|gurugram|noida|delhi", re.I)

# (provider, label, regex, identifier_fmt, source_url_fmt) - fmt gets regex groups + {host}
def S(prov, label, pat, ident, url):
    return (prov, label, re.compile(pat, re.I), ident, url)

SIGS = [
    S("Greenhouse", "Greenhouse", r"greenhouse\.io/embed/job_board(?:/js)?\?for=([\w-]+)", "{0}", "https://boards.greenhouse.io/{0}"),
    S("Greenhouse", "Greenhouse", r"boards-api\.greenhouse\.io/v1/boards/([\w-]+)", "{0}", "https://boards.greenhouse.io/{0}"),
    S("Greenhouse", "Greenhouse", r"(?:job-)?boards(?:\.eu)?\.greenhouse\.io/(?!embed)([\w-]+)", "{0}", "https://boards.greenhouse.io/{0}"),
    S("Lever", "Lever", r"api\.lever\.co/v0/postings/([\w.-]+)", "{0}", "https://jobs.lever.co/{0}"),
    S("Lever", "Lever", r"jobs(?:\.eu)?\.lever\.co/([\w.-]+)", "{0}", "https://jobs.lever.co/{0}"),
    S("Ashby", "Ashby", r"api\.ashbyhq\.com/posting-api/job-board/([\w%.-]+)", "{0}", "https://jobs.ashbyhq.com/{0}"),
    S("Ashby", "Ashby", r"jobs\.ashbyhq\.com/([\w%.-]+)", "{0}", "https://jobs.ashbyhq.com/{0}"),
    S("SmartRecruiters", "SmartRecruiters", r"api\.smartrecruiters\.com/v1/companies/([\w-]+)", "{0}", "https://careers.smartrecruiters.com/{0}"),
    S("SmartRecruiters", "SmartRecruiters", r"(?:careers|jobs)\.smartrecruiters\.com/([\w-]+)", "{0}", "https://careers.smartrecruiters.com/{0}"),
    S("Recruitee", "Recruitee", r"([\w-]+)\.recruitee\.com", "{0}", "https://{0}.recruitee.com"),
    S("Workday", "Workday", r"([\w-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:wday/cxs/[\w-]+/)?(?:[a-z]{2}-[A-Za-z]{2}/)?([\w-]+)",
      "{0}/{1}/{2}", "https://{0}.{1}.myworkdayjobs.com/{2}"),
    S("Oracle", "Oracle HCM", r"([\w-]+\.fa\.[\w-]+\.oraclecloud\.com)/hcmUI/CandidateExperience/[a-z]{2}/sites/([\w-]+)",
      "{0}/{1}", "https://{0}/hcmUI/CandidateExperience/en/sites/{1}"),
    S("Taleo", "Taleo", r"([\w-]+)\.taleo\.net", "{0}", "https://{0}.taleo.net"),
    S("iCIMS", "iCIMS", r"([\w-]+)\.icims\.com", "{0}", "https://{0}.icims.com"),
    S("Other", "Workable", r"apply\.workable\.com/([\w-]+)", "{0}", "https://apply.workable.com/{0}"),
    S("Other", "SAP SuccessFactors", r"career\d*\.successfactors\.(?:com|eu)|rmkcdn\.successfactors\.com", "{host}", "https://{host}/"),
    S("Other", "Eightfold", r"([\w-]+)\.eightfold\.ai", "{0}", "https://{0}.eightfold.ai"),
    S("Other", "Darwinbox", r"([\w-]+)\.darwinbox\.(?:in|com)", "{0}", "https://{0}.darwinbox.in"),
    S("Other", "Keka", r"([\w-]+)\.keka(?:hire)?\.com", "{0}", "https://{0}.keka.com"),
    S("Other", "Freshteam", r"([\w-]+)\.freshteam\.com", "{0}", "https://{0}.freshteam.com"),
    S("Other", "Zoho Recruit", r"([\w-]+)\.zohorecruit\.(?:com|in)", "{0}", "https://{0}.zohorecruit.com"),
    S("Other", "Jobvite", r"jobs\.jobvite\.com/([\w-]+)", "{0}", "https://jobs.jobvite.com/{0}"),
    S("Other", "BambooHR", r"([\w-]+)\.bamboohr\.com/(?:careers|jobs)", "{0}", "https://{0}.bamboohr.com/careers"),
    S("Other", "Teamtailor", r"([\w-]+)\.teamtailor\.com", "{0}", "https://{0}.teamtailor.com"),
    S("Other", "Pinpoint", r"([\w-]+)\.pinpointhq\.com", "{0}", "https://{0}.pinpointhq.com"),
    S("Other", "Rippling ATS", r"ats\.(?:[a-z0-9]+\.)?rippling\.com/([\w-]+)", "{0}", "https://ats.rippling.com/{0}"),
    S("Other", "Gem", r"jobs\.gem\.com/([\w-]+)", "{0}", "https://jobs.gem.com/{0}"),
    S("Other", "RippleHire", r"([\w-]+)\.ripplehire\.com", "{0}", "https://{0}.ripplehire.com"),
    S("Other", "MyNextHire", r"([\w-]+)\.mynexthire\.com", "{0}", "https://{0}.mynexthire.com"),
    S("Other", "Trakstar Hire", r"([\w-]+)\.hire\.trakstar\.com", "{0}", "https://{0}.hire.trakstar.com"),
    S("Other", "TurboHire", r"([\w-]+)\.turbohire\.co", "{0}", "https://{0}.turbohire.co"),
    S("Other", "JazzHR", r"([\w-]+)\.applytojob\.com", "{0}", "https://{0}.applytojob.com"),
    S("Other", "Kula", r"careers\.kula\.ai/([\w-]+)", "{0}", "https://careers.kula.ai/{0}"),
    S("Other", "Reczee", r"jobs\.reczee\.com/([\w-]+)", "{0}", "https://jobs.reczee.com/{0}"),
]


def scan(blob, host):
    for prov, label, pat, idf, uf in SIGS:
        for m in pat.finditer(blob):
            g = m.groups()
            if g and g[0].split(".")[0].lower() in IGNORE_SLUGS:
                continue
            return dict(provider=prov, label=label, ident=idf.format(*g, host=host),
                        src=uf.format(*g, host=host), evidence=m.group(0)[:120])
    return None


async def api_jobs(c, label, ident):
    """Public job-board API. Returns [(title, location)] or None if unavailable. Never raises."""
    try:
        if label == "Greenhouse":
            r = await c.get(f"https://boards-api.greenhouse.io/v1/boards/{ident}/jobs")
            return [(j["title"], (j.get("location") or {}).get("name", "")) for j in r.json()["jobs"]] if r.status_code == 200 else None
        if label == "Lever":
            for host in ("api.lever.co", "api.eu.lever.co"):
                r = await c.get(f"https://{host}/v0/postings/{ident}?mode=json")
                if r.status_code == 200:
                    return [(p["text"], (p.get("categories") or {}).get("location", "")) for p in r.json()]
            return None
        if label == "Ashby":
            r = await c.get(f"https://api.ashbyhq.com/posting-api/job-board/{ident}")
            return [(j["title"], j.get("location", "")) for j in r.json()["jobs"]] if r.status_code == 200 else None
        if label == "SmartRecruiters":
            r = await c.get(f"https://api.smartrecruiters.com/v1/companies/{ident}/postings?limit=100")
            return [(j["name"], f'{(j.get("location") or {}).get("city","")} {(j.get("location") or {}).get("country","")}')
                    for j in r.json()["content"]] if r.status_code == 200 else None
        if label == "Recruitee":
            r = await c.get(f"https://{ident}.recruitee.com/api/offers/")
            return [(o["title"], o.get("location", "")) for o in r.json()["offers"]] if r.status_code == 200 else None
        if label == "Workday":
            tenant, wd, site = ident.split("/")
            r = await c.post(f"https://{tenant}.{wd}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs",
                             json={"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": "intern"},
                             headers={"Accept": "application/json", "Content-Type": "application/json",
                                      "Accept-Language": "en-US", "Origin": f"https://{tenant}.{wd}.myworkdayjobs.com",
                                      "Referer": f"https://{tenant}.{wd}.myworkdayjobs.com/{site}"})
            return [(j["title"], j.get("locationsText", "")) for j in r.json()["jobPostings"]] if r.status_code == 200 else None
        if label == "Workable":
            r = await c.post(f"https://apply.workable.com/api/v3/accounts/{ident}/jobs",
                             json={"query": "", "location": [], "department": [], "worktype": [], "remote": []})
            return [(j["title"], (j.get("location") or {}).get("city", "")) for j in r.json()["results"]] if r.status_code == 200 else None
    except Exception:
        return None
    return None


def intern_flag(jobs):
    # Only ever "Yes" or "Unknown": absence from a live snapshot is not proof of "No".
    if not jobs:
        return "Unknown"
    hits = [j for j in jobs if re.search(r"\bintern(ship)?s?\b|trainee|apprentice", j[0], re.I)]
    return "Yes" if any(INDIA.search(j[1] or "") for j in hits) else "Unknown"


def cta_links(html, base):
    out = []
    for a in BeautifulSoup(html, "html.parser").find_all("a", href=True):
        if CTA.search(a.get_text(" ", strip=True)) or CTA.search(a["href"]):
            u = urljoin(base, a["href"])
            if u.startswith("http") and not any(b in u for b in AGGREGATORS) and u not in out:
                out.append(u)
    return out[:4]


async def get(c, url):
    try:
        return await c.get(url, follow_redirects=True)
    except Exception as e:
        return e


def top_hosts(blobs, url):
    own = ".".join((urlparse(url).hostname or "").split(".")[-2:])
    cnt = {}
    for b in blobs:
        for h in re.findall(r"https?://([a-z0-9][a-z0-9.-]+\.[a-z]{2,})", b, re.I):
            cnt[h.lower()] = cnt.get(h.lower(), 0) + 1
    hosts = sorted(cnt, key=lambda h: -cnt[h])
    return [h for h in hosts if not (own and own in h) and not any(n in h for n in NOISE)][:12]


WATCH = ("rippling", "gem.com", "ripplehire", "mynexthire", "trakstar", "turbohire", "zwayam", "applytojob",
         "kula.ai", "reczee", "greenhouse", "workday", "smartrecruiters", "workable", "phenom", "paradox",
         "taleo", "oraclecloud", "successfactors", "ashby", "lever", "icims", "beamery", "findem", "zohorecruit",
         "darwinbox", "keka", "freshteam", "eightfold", "jobvite", "talentnet")


def watch_urls(blobs):
    seen = []
    for b in blobs:
        for u in re.findall(r"https?://[^\s\"'<>)\\]+", b):
            u = u.split("?")[0].split("#")[0].rstrip("/,;")
            if any(w in u.lower() for w in WATCH) and u not in seen:
                seen.append(u)
    return seen[:15]


def blob_of(r):
    return "\n".join([str(h.url) for h in r.history] + [str(r.url), r.text])


async def browser_scan(browser, url):
    ctx = await browser.new_context(user_agent=UA)
    page = await ctx.new_page()
    seen = []
    page.on("request", lambda rq: seen.append(rq.url))
    html = ""
    try:
        await page.goto(url, wait_until="networkidle", timeout=45000)
        link = page.get_by_role("link", name=CTA).first
        if await link.count():
            await link.click(timeout=5000)
            await page.wait_for_load_state("networkidle", timeout=20000)
    except Exception:
        pass
    try:
        html = await page.content()
    except Exception:
        pass
    blob = "\n".join(seen + [f.url for f in page.frames] + [page.url, html])
    final = page.url
    await ctx.close()
    return final, blob


async def probe(c, browser, sem, row):
    prio, name, url = row
    async with sem:
        base = dict(company_name=name, careers_url=url)
        r = await get(c, url)
        if isinstance(r, Exception) or r.status_code >= 400:
            reason = repr(r)[:80] if isinstance(r, Exception) else f"HTTP {r.status_code}"
            if browser is None:
                return ("blocked", base, f"static fetch failed: {reason}")
        hit, how, live = None, "HTML", False
        blobs = []
        if not isinstance(r, Exception) and r.status_code < 400:
            live = True
            blobs.append(blob_of(r))
            hit = scan(blobs[-1], urlparse(str(r.url)).hostname or "")
            if not hit:
                for u in cta_links(r.text, str(r.url)):
                    r2 = await get(c, u)
                    if not isinstance(r2, Exception) and r2.status_code < 400:
                        blobs.append(blob_of(r2))
                        hit = scan(blobs[-1], urlparse(str(r2.url)).hostname or "")
                        if hit:
                            break
        if not hit and browser is not None:
            try:
                final, blob = await browser_scan(browser, url)
                live = live or bool(blob.strip())
                blobs.append(blob)
                hit, how = scan(blob, urlparse(final).hostname or ""), "Browser"
            except Exception as e:
                return ("blocked", base, f"browser failed: {e!r}"[:100])
        if not live:
            return ("blocked", base, "unreachable (static + browser)")
        if not hit:
            return ("ok", {**base, "ats_provider": "Unknown", "ats_label": "Unknown", "ats_identifier": "",
                           "ats_source_url": url, "job_source_type": "Unknown", "ats_verified": False,
                           "internship_eligible": "Unknown", "hosts_seen": {"hosts": top_hosts(blobs, url), "ats_urls": watch_urls(blobs)},
                           "notes": "Careers URL live; no ATS signature in HTML/network (likely custom or login-gated)."}, "")
        jobs = await api_jobs(c, hit["label"], hit["ident"])
        verified = jobs is not None
        return ("ok", {**base, "ats_provider": hit["provider"], "ats_label": hit["label"],
                       "ats_identifier": hit["ident"], "ats_source_url": hit["src"],
                       "job_source_type": "API" if verified else how, "ats_verified": verified,
                       "internship_eligible": intern_flag(jobs),
                       "notes": (f"Observed '{hit['evidence']}'; public API returned {len(jobs)} jobs."
                                 if verified else f"Observed '{hit['evidence']}'; no public API check passed.")}, "")


def parse(path, priorities):
    rows = []
    for line in open(path, encoding="utf-8"):
        p = [x.strip() for x in line.split("|")]
        if len(p) == 3 and re.fullmatch(r"P\d", p[0]) and p[0] in priorities and p[2].startswith("http"):
            rows.append(tuple(p))
    return rows


async def main(a):
    rows = parse(a.input, set(a.priority.split(",")))
    sem = asyncio.Semaphore(a.workers)
    browser = pw = None
    if a.browser:
        from playwright.async_api import async_playwright
        pw = await async_playwright().start()
        browser = await pw.chromium.launch()
    async with httpx.AsyncClient(headers={"User-Agent": UA}, timeout=25) as c:
        res = await asyncio.gather(*(probe(c, browser, sem, r) for r in rows))
    if browser:
        await browser.close()
        await pw.stop()
    ok = [x[1] for x in res if x[0] == "ok"]
    hosts = {o["company_name"]: o.pop("hosts_seen") for o in ok if "hosts_seen" in o}
    json.dump(hosts, open("ats_unknown_hosts.json", "w", encoding="utf-8"), indent=2)
    blocked = [(x[1]["company_name"], x[1]["careers_url"], x[2]) for x in res if x[0] == "blocked"]
    json.dump(ok, open("ats_results.json", "w", encoding="utf-8"), indent=2, ensure_ascii=False)
    with open("ats_blocked.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["company_name", "careers_url", "reason"])
        w.writerows(blocked)
    print(f"{len(ok)} live ({sum(1 for o in ok if o['ats_verified'])} ATS-verified), {len(blocked)} blocked")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", default="companies.txt")
    ap.add_argument("--priority", default="P0,P1,P2")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--browser", action="store_true", help="use headless Chromium for JS-rendered pages")
    asyncio.run(main(ap.parse_args()))