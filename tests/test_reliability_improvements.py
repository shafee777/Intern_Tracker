"""Offline tests for persisted host circuit breaker, Workday detail budget, JSON-LD crawler, and watchlist tools."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import httpx
import pytest

from intern_tracker.connectors import (
    CompanyBoardTarget,
    DiscoveryStatus,
    WorkdayConnector,
    crawl_jsonld_careers,
    extract_jobpostings,
    normalize_jsonld_job,
)
from intern_tracker.db import Company, CompanyEnrichment, Job, JobDiscoveryRun
from intern_tracker.http import AsyncHttpClient, HostCircuitStore, extract_rate_limit_host
from intern_tracker.services.seed_loader import load_companies_from_json
from scripts.export_watchlist import export_manual_watchlist
from scripts.resolve_boards import find_coords, resolve_seed_csv


def test_host_circuit_store_shared_wd_family_and_persistence(tmp_path: Path) -> None:
    now_box = [1_000_000.0]

    def clock() -> float:
        return now_box[0]

    state_file = tmp_path / "host_state.json"
    assert extract_rate_limit_host("https://cisco.wd5.myworkdayjobs.com/x") == "wd5.myworkdayjobs.com"
    assert extract_rate_limit_host("https://visa.wd5.myworkdayjobs.com/y") == "wd5.myworkdayjobs.com"
    assert extract_rate_limit_host("https://fmr.wd1.myworkdayjobs.com/z") == "wd1.myworkdayjobs.com"

    store = HostCircuitStore(state_file, now_fn=clock)
    assert store.record_rate_limit_step("wd5.myworkdayjobs.com") == 5.0
    tripped1, _ = store.record_exhausted_429("wd5.myworkdayjobs.com", cooldown_seconds_override=900.0)
    assert not tripped1
    tripped2, until = store.record_exhausted_429("wd5.myworkdayjobs.com", cooldown_seconds_override=900.0)
    assert tripped2 and until == 1_000_900.0

    # Shared wd5 family cooling down; wd1 unaffected
    assert store.check_cooldown("wd5.myworkdayjobs.com") == 1_000_900.0
    assert store.check_cooldown("wd1.myworkdayjobs.com") is None

    # Persisted across restart
    reloaded = HostCircuitStore(state_file, now_fn=clock)
    assert reloaded.check_cooldown("wd5.myworkdayjobs.com") == 1_000_900.0

    now_box[0] += 901.0
    assert reloaded.check_cooldown("wd5.myworkdayjobs.com") is None


@pytest.mark.anyio
async def test_async_http_client_circuit_retry_after_and_gated_detection(
    fast_settings, tmp_path: Path
) -> None:
    calls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(str(req.url))
        u = str(req.url)
        if "retry-long" in u:
            return httpx.Response(429, headers={"retry-after": "300"})
        if "cf-gate" in u:
            return httpx.Response(403, headers={"cf-mitigated": "challenge"})
        if "empty-202" in u:
            return httpx.Response(202, content=b"")
        return httpx.Response(200, json={"ok": True})

    store = HostCircuitStore(tmp_path / "client_host_state.json")
    async with AsyncHttpClient(
        fast_settings,
        transport=httpx.MockTransport(handler),
        host_circuit_store=store,
    ) as client:
        # Retry-After > http_backoff_max_seconds parks the host immediately instead of sleeping 300s
        r_park = await client.get("https://cisco.wd5.myworkdayjobs.com/retry-long")
        assert r_park.status_code == 429
        assert r_park.blocked_reason is not None and "Retry-After" in r_park.blocked_reason

        # Second tenant on same wd5 shard makes 0 network calls while circuit is open
        before = len(calls)
        r_skip = await client.get("https://visa.wd5.myworkdayjobs.com/jobs")
        assert len(calls) == before
        assert r_skip.blocked_reason is not None and "cooling down" in r_skip.blocked_reason

        # Hard blocks never retried
        before_gate = len(calls)
        r_cf = await client.get("https://example.com/cf-gate")
        r_202 = await client.get("https://example.org/empty-202")
        assert len(calls) == before_gate + 2
        assert r_cf.blocked_reason is not None
        assert r_202.blocked_reason is not None and "202" in r_202.blocked_reason


@pytest.mark.anyio
async def test_workday_detail_budget_known_paths_and_detail_429_preservation(
    fast_settings,
) -> None:
    detail_calls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "POST":
            return httpx.Response(
                200,
                json={
                    "total": 3,
                    "jobPostings": [
                        {
                            "title": "Software Engineer Intern",
                            "externalPath": "/job/Bengaluru/SE-Intern-A/R1",
                            "locationsText": "Bengaluru, India",
                            "postedOn": "Posted Today",
                            "bulletFields": ["R1"],
                        },
                        {
                            "title": "Data Science Intern",
                            "externalPath": "/job/Pune/DS-Intern-B/R2",
                            "locationsText": "Pune, India",
                            "postedOn": "Posted Today",
                            "bulletFields": ["R2"],
                        },
                        {
                            "title": "ML Engineer Intern",
                            "externalPath": "/job/Hyderabad/ML-Intern-C/R3",
                            "locationsText": "Hyderabad, India",
                            "postedOn": "Posted Today",
                            "bulletFields": ["R3"],
                        },
                    ],
                },
            )
        detail_calls.append(str(req.url))
        if "R2" in str(req.url):
            return httpx.Response(429)
        return httpx.Response(
            200,
            json={
                "jobPostingInfo": {
                    "title": "ML Engineer Intern",
                    "jobDescription": "<p>Python and PyTorch</p>",
                    "location": "Hyderabad, India",
                }
            },
        )

    target = CompanyBoardTarget(
        company_id=uuid.uuid4(),
        company_name="Barclays",
        ats_provider="Workday",
        ats_identifier="barclays",
        source_scope="workday:barclays",
        enrichment_status="VERIFIED",
        board_host="barclays.wd3.myworkdayjobs.com",
        board_site="External",
        india_first=True,
    )
    conn = WorkdayConnector(
        detail_budget=2,
        known_paths={"/job/Bengaluru/SE-Intern-A/R1"},
    )
    async with AsyncHttpClient(fast_settings, transport=httpx.MockTransport(handler)) as client:
        res = await conn.fetch_jobs(target, client)

    # R1 skipped detail (known_paths), R2 hit 429 on detail (with 1 retry), R3 stopped hitting detail after 429 —
    # yet ALL 3 listing jobs are preserved cleanly and status reflects PARTIAL detail coverage!
    assert res.discovery_status == DiscoveryStatus.PARTIAL
    assert len(res.raw_jobs) == 3
    assert len(detail_calls) >= 1 and all("R2" in u for u in detail_calls)
    assert any("kept listing-only rows" in w for w in res.warnings)


@pytest.mark.anyio
async def test_jsonld_crawler_robots_and_normalization(fast_settings) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        u = str(req.url)
        if u.endswith("/robots.txt"):
            return httpx.Response(200, text="User-agent: *\nDisallow: /careers/private\n")
        if u.endswith("/careers/private"):
            return httpx.Response(200, text="should not be fetched")
        if u.endswith("/careers"):
            return httpx.Response(
                200,
                text='<a href="/jobs/se-intern">Intern</a><a href="/careers/private">Private</a>',
                headers={"content-type": "text/html"},
            )
        if u.endswith("/jobs/se-intern"):
            ld = json.dumps(
                {
                    "@graph": [
                        {
                            "@type": "JobPosting",
                            "title": "Software Engineer Intern",
                            "hiringOrganization": {"name": "AcmeIndia"},
                            "datePosted": "2026-12-18",
                            "employmentType": "INTERN",
                            "description": "<p>Python APIs</p>",
                            "jobLocation": {
                                "address": {
                                    "addressLocality": "Chennai",
                                    "addressCountry": "IN",
                                }
                            },
                        }
                    ]
                }
            )
            return httpx.Response(
                200,
                text=f'<script type="application/ld+json">{ld}</script>',
                headers={"content-type": "text/html"},
            )
        return httpx.Response(404)

    async with AsyncHttpClient(fast_settings, transport=httpx.MockTransport(handler)) as client:
        out = await crawl_jsonld_careers(client, "https://acme.example.com/careers")
    assert out["structured"] is True
    assert len(out["jobs"]) == 1
    assert out["jobs"][0]["title"] == "Software Engineer Intern"
    assert out["jobs"][0]["location"] == "Chennai, IN"
    assert extract_jobpostings('<script type="application/ld+json">{"@type":"JobPosting","title":"X"}</script>')
    norm = normalize_jsonld_job({"title": "X"}, "https://acme.example.com/x")
    assert norm["url"] == "https://acme.example.com/x"


def test_resolve_boards_and_export_watchlist(
    session_factory, fast_settings, tmp_path: Path
) -> None:
    assert find_coords("https://nvidia.wd5.myworkdayjobs.com/en-US/NVIDIAExternalCareerSite/job/x") == {
        "ats": "workday",
        "tenant": "nvidia",
        "wd": "wd5",
        "site": "NVIDIAExternalCareerSite",
    }
    assert find_coords("https://x.wd5.myworkdayjobs.com/wday/cxs/x/y/jobs") is None

    seed_csv = tmp_path / "seed.csv"
    seed_csv.write_text(
        "company,careers_url\nNVIDIA,https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite\nHCL,\n",
        encoding="utf-8",
    )
    out_json = tmp_path / "resolved.json"
    res = resolve_seed_csv(seed_csv, out_json, probe=False)
    assert res[0]["status"] == "RESOLVED" and res[0]["wd"] == "wd5"
    assert res[1]["status"] == "NEEDS_COORDINATES"

    with session_factory() as session:
        load_companies_from_json(session, mode="insert-only")
        c = session.query(Company).first()
        assert c is not None
        session.add(
            JobDiscoveryRun(
                run_id=uuid.uuid4(),
                batch_run_id=uuid.uuid4(),
                company_id=c.company_id,
                source_provider="Workday",
                connector_name="workday_cxs_api",
                source_scope="workday:test",
                discovery_status="BLOCKED",
                http_status=429,
                error_message="Deferred cooldown",
            )
        )
        session.commit()

    watch_csv = tmp_path / "watchlist.csv"
    cnt = export_manual_watchlist(watch_csv, database_url=fast_settings.database_url)
    assert cnt == 1
    assert "COOLDOWN_DEFERRED" in watch_csv.read_text(encoding="utf-8")
