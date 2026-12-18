"""Resolve careers-page URLs into verified ATS coordinates politely (optional cooldown-guarded --probe)."""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from intern_tracker.config import DATA_DIR, get_settings
from intern_tracker.http import HostCircuitStore, extract_rate_limit_host

WORKDAY_RX = re.compile(
    r"https?://([a-z0-9-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[a-z]{2}/)?([A-Za-z0-9_\-]+)",
    re.IGNORECASE,
)
SF_RX = re.compile(
    r"https?://([a-z0-9.\-]+\.(?:successfactors\.(?:com|eu)|sapsf\.(?:com|eu)))",
    re.IGNORECASE,
)
PYJAMA_RX = re.compile(r"https?://jobs\.pyjamahr\.com/([a-z0-9._-]+)", re.IGNORECASE)
PHENOM_RX = re.compile(
    r"https?://(careers\.[a-z0-9.-]+)(/(?:[a-z]{2}/[a-z]{2}|global/[a-z]{2}))",
    re.IGNORECASE,
)
NOT_A_SITE = {"wday", "login", "en-us", "assets", "static"}


def find_coords(text: str) -> dict[str, str] | None:
    """Extract verified Workday, SuccessFactors, PyjamaHR, or Phenom coordinates without guessing."""
    for m in WORKDAY_RX.finditer(text or ""):
        tenant, wd, site = m.groups()
        if site.lower() not in NOT_A_SITE:
            return {"ats": "workday", "tenant": tenant, "wd": wd, "site": site}
    if m := SF_RX.search(text or ""):
        return {"ats": "successfactors", "host": m.group(1)}
    if m := PYJAMA_RX.search(text or ""):
        return {"ats": "pyjamahr", "slug": m.group(1)}
    if m := PHENOM_RX.search(text or ""):
        return {"ats": "phenom", "host": m.group(1), "path_prefix": m.group(2)}
    return None


def probe_workday_board(
    coords: dict[str, str],
    *,
    circuit: HostCircuitStore,
    user_agent: str,
) -> tuple[int | None, str | None]:
    host = f"{coords['tenant']}.{coords['wd']}.myworkdayjobs.com"
    family = extract_rate_limit_host(f"https://{host}")
    if (open_until := circuit.check_cooldown(family)) is not None:
        when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(open_until))
        return None, f"Host family '{family}' cooling down until {when}"

    url = f"https://{host}/wday/cxs/{coords['tenant']}/{coords['site']}/jobs"
    with httpx.Client(
        timeout=20.0,
        headers={
            "User-Agent": user_agent,
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Accept-Encoding": "gzip, deflate",
        },
    ) as client:
        try:
            resp = client.post(url, json={"appliedFacets": {}, "limit": 1, "offset": 0, "searchText": ""})
        except httpx.HTTPError as exc:
            return None, f"{type(exc).__name__}: {exc}"
    if resp.status_code == 429:
        circuit.open_circuit(family, 1800.0)
        return None, f"HTTP 429 rate-limited on {family}; cooldown persisted"
    if resp.status_code != 200:
        return None, f"HTTP {resp.status_code} from {url}"
    try:
        return resp.json().get("total"), None
    except ValueError as exc:
        return None, f"Invalid JSON response: {exc}"


def resolve_seed_csv(
    inp: Path,
    out: Path,
    *,
    probe: bool = False,
    fetch_missing: bool = False,
    state_file: Path | None = None,
) -> list[dict]:
    settings = get_settings()
    circuit = HostCircuitStore(state_file or (DATA_DIR / "host_state.json"))
    results: list[dict] = []

    with httpx.Client(
        timeout=20.0,
        follow_redirects=True,
        headers={"User-Agent": settings.user_agent, "Accept-Encoding": "gzip, deflate"},
    ) as page_client:
        with inp.open(newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                company = (row.get("company") or "").strip()
                url = (row.get("careers_url") or "").strip()
                rec: dict = {"company": company, "careers_url": url, "status": "NEEDS_COORDINATES"}
                if url:
                    coords = find_coords(url)
                    if coords is None and fetch_missing:
                        try:
                            resp = page_client.get(url)
                            coords = find_coords(str(resp.url)) or find_coords(resp.text[:400_000])
                        except httpx.HTTPError as exc:
                            rec["reason"] = f"fetch failed: {exc}"
                        time.sleep(1.0)
                    if coords:
                        rec.update(coords, status="RESOLVED")
                        if probe and coords.get("ats") == "workday":
                            total, err = probe_workday_board(
                                coords, circuit=circuit, user_agent=settings.user_agent
                            )
                            if total is not None:
                                rec["total_jobs"] = total
                                rec["status"] = "VERIFIED"
                            elif err:
                                rec["reason"] = err
                else:
                    rec["reason"] = "no careers_url in CSV; paste it from the official careers page"
                results.append(rec)

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(results, indent=2), encoding="utf-8")
    return results


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Resolve ATS board coordinates from seed CSV.")
    ap.add_argument("--in", dest="inp", default="data/board_urls_seed.csv")
    ap.add_argument("--out", default="reports/resolved_boards.json")
    ap.add_argument("--probe", action="store_true", help="One cooldown-guarded POST per resolved Workday board.")
    ap.add_argument("--fetch", action="store_true", help="Fetch HTML when URL itself has no embedded coords.")
    args = ap.parse_args(argv)

    results = resolve_seed_csv(Path(args.inp), Path(args.out), probe=args.probe, fetch_missing=args.fetch)
    for rec in results:
        print(f"{rec['company']:<22} {rec['status']:<18} {rec.get('ats', '')} {rec.get('reason', '')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
