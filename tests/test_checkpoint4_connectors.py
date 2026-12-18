"""Checkpoint 4 tests: Greenhouse & Lever connectors, reliability, normalization, and safe persistence."""

from __future__ import annotations

import json
import sqlite3
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import httpx
import pytest
from sqlalchemy import func, select

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scripts.discover_jobs import main as discover_cli_main

from intern_tracker.connectors import (
    CompanyBoardTarget,
    ConnectorRegistry,
    DiscoveryStatus,
    GreenhouseConnector,
    LeverConnector,
    SourceCoverage,
)
from intern_tracker.db import (
    Company,
    CompanyEnrichment,
    Job,
    JobDiscoveryRun,
    JobStatusHistory,
)
from intern_tracker.http import AsyncHttpClient
from intern_tracker.services import JobDiscoveryService
from intern_tracker.services.seed_loader import load_companies_from_json


def _make_mock_transport(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


def _seed_verified_ats_company(
    session_factory,
    *,
    company_name: str,
    ats_provider: str,
    ats_identifier: str | None,
    enrichment_status: str = "VERIFIED",
) -> uuid.UUID:
    with session_factory() as session:
        load_companies_from_json(session, mode="insert-only")
        company = session.scalar(select(Company).where(Company.company_name == company_name))
        assert company is not None
        company.ats_provider = ats_provider
        company.ats_identifier = ats_identifier
        enr = session.scalar(
            select(CompanyEnrichment).where(CompanyEnrichment.company_id == company.company_id)
        )
        assert enr is not None
        enr.enrichment_status = enrichment_status
        session.commit()
        return company.company_id


# ---------------------------------------------------------------------------
# Greenhouse & Lever connector unit tests (mocked HTTP)
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_greenhouse_successful_discovery_and_metadata(fast_settings) -> None:
    target = CompanyBoardTarget(
        company_id=uuid.UUID("77f19926-3322-5602-871d-febea455b335"),
        company_name="Acme Corp",
        ats_provider="Greenhouse",
        ats_identifier="acme",
        source_scope="greenhouse:acme",
        enrichment_status="VERIFIED",
    )
    payload = {
        "jobs": [
            {
                "id": 9001,
                "internal_job_id": 5501,
                "title": "Software Engineering Intern",
                "location": {"name": "Bengaluru, India"},
                "absolute_url": "https://boards.greenhouse.io/acme/jobs/9001?utm_source=careers",
                "content": "&lt;p&gt;6-month internship building Python REST API services.&lt;/p&gt;",
                "departments": [{"id": 1, "name": "Platform Engineering"}],
                "offices": [{"id": 2, "name": "Bengaluru"}],
                "updated_at": "2026-10-01T10:00:00Z",
                "metadata": [{"id": 10, "name": "Employment Type", "value": "Internship"}],
            }
        ],
        "meta": {"total": 1},
    }

    transport = _make_mock_transport(
        lambda req: httpx.Response(200, json=payload)
    )
    connector = GreenhouseConnector()
    async with AsyncHttpClient(settings=fast_settings, transport=transport) as client:
        res = await connector.fetch_jobs(target, client)

    assert res.discovery_status == DiscoveryStatus.SUCCESS
    assert res.is_full_sync is True
    assert res.pagination_complete is True
    assert res.source_coverage == SourceCoverage.FULL
    assert res.fetched_count == 1
    raw = res.raw_jobs[0]
    assert raw.external_job_id == "9001"
    assert raw.department == "Platform Engineering"
    assert raw.team == "Bengaluru"
    assert raw.employment_type_raw == "Internship"
    assert "<p>6-month internship" in (raw.original_description or "")
    assert raw.raw_payload["internal_job_id"] == 5501


@pytest.mark.anyio
async def test_lever_successful_discovery_and_workplace_fields(fast_settings) -> None:
    target = CompanyBoardTarget(
        company_id=uuid.UUID("41c2aad3-404e-5b77-a4b0-e1617c7f2e1c"),
        company_name="Lever Labs",
        ats_provider="Lever",
        ats_identifier="leverlabs",
        source_scope="lever:leverlabs",
        enrichment_status="VERIFIED",
    )
    payload = [
        {
            "id": "lev-abc-123",
            "text": "Graduate Software Engineer",
            "categories": {
                "location": "Remote - India",
                "department": "Engineering",
                "team": "Core API",
                "commitment": "Full-time",
            },
            "workplaceType": "remote",
            "hostedUrl": "https://jobs.lever.co/leverlabs/lev-abc-123",
            "applyUrl": "https://jobs.lever.co/leverlabs/lev-abc-123/apply",
            "createdAt": 1750000000000,
            "description": "<p>New Graduate program for 2027.</p>",
            "lists": [{"text": "Responsibilities", "content": "<li>Write Python APIs</li>"}],
        }
    ]
    transport = _make_mock_transport(lambda req: httpx.Response(200, json=payload))
    connector = LeverConnector()
    async with AsyncHttpClient(settings=fast_settings, transport=transport) as client:
        res = await connector.fetch_jobs(target, client)

    assert res.discovery_status == DiscoveryStatus.SUCCESS
    assert res.is_full_sync is True
    assert res.pagination_complete is True
    assert res.fetched_count == 1
    raw = res.raw_jobs[0]
    assert raw.external_job_id == "lev-abc-123"
    assert raw.original_location == "Remote - India"
    assert raw.workplace_raw == "remote"
    assert raw.employment_type_raw == "Full-time"
    assert raw.department == "Engineering"
    assert raw.team == "Core API"
    assert "Responsibilities" in (raw.original_description or "")
    assert raw.raw_payload["workplaceType"] == "remote"


@pytest.mark.anyio
async def test_empty_boards_return_empty_success(fast_settings) -> None:
    gh_target = CompanyBoardTarget(
        company_id=uuid.uuid4(),
        company_name="EmptyGH",
        ats_provider="Greenhouse",
        ats_identifier="emptygh",
        source_scope="greenhouse:emptygh",
        enrichment_status="VERIFIED",
    )
    lv_target = CompanyBoardTarget(
        company_id=uuid.uuid4(),
        company_name="EmptyLV",
        ats_provider="Lever",
        ats_identifier="emptylv",
        source_scope="lever:emptylv",
        enrichment_status="VERIFIED",
    )

    def handler(req: httpx.Request) -> httpx.Response:
        if "greenhouse" in str(req.url):
            return httpx.Response(200, json={"jobs": [], "meta": {"total": 0}})
        return httpx.Response(200, json=[])

    async with AsyncHttpClient(settings=fast_settings, transport=_make_mock_transport(handler)) as client:
        gh_res = await GreenhouseConnector().fetch_jobs(gh_target, client)
        lv_res = await LeverConnector().fetch_jobs(lv_target, client)

    for res in (gh_res, lv_res):
        assert res.discovery_status == DiscoveryStatus.EMPTY_SUCCESS
        assert res.is_full_sync is True
        assert res.pagination_complete is True
        assert res.source_coverage == SourceCoverage.FULL
        assert res.fetched_count == 0


@pytest.mark.anyio
async def test_pagination_for_greenhouse_and_lever(fast_settings) -> None:
    gh_target = CompanyBoardTarget(
        company_id=uuid.uuid4(),
        company_name="PagedGH",
        ats_provider="Greenhouse",
        ats_identifier="pagedgh",
        source_scope="greenhouse:pagedgh",
    )
    lv_target = CompanyBoardTarget(
        company_id=uuid.uuid4(),
        company_name="PagedLV",
        ats_provider="Lever",
        ats_identifier="pagedlv",
        source_scope="lever:pagedlv",
    )

    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if "boards-api.greenhouse.io" in url:
            if "page=2" in url:
                return httpx.Response(
                    200,
                    json={"jobs": [{"id": 2, "title": "Data Engineer", "absolute_url": "https://boards.greenhouse.io/pagedgh/jobs/2"}], "meta": {"total": 2}},
                )
            return httpx.Response(
                200,
                json={"jobs": [{"id": 1, "title": "Backend Intern", "absolute_url": "https://boards.greenhouse.io/pagedgh/jobs/1"}], "meta": {"total": 2, "next_page": 2}},
            )
        if "skip=2" in url:
            return httpx.Response(
                200,
                json=[{"id": "l3", "text": "ML Intern", "hostedUrl": "https://jobs.lever.co/pagedlv/l3"}],
            )
        return httpx.Response(
            200,
            json=[
                {"id": "l1", "text": "SDE-1", "hostedUrl": "https://jobs.lever.co/pagedlv/l1"},
                {"id": "l2", "text": "QA Engineer", "hostedUrl": "https://jobs.lever.co/pagedlv/l2"},
            ],
        )

    async with AsyncHttpClient(settings=fast_settings, transport=_make_mock_transport(handler)) as client:
        gh_res = await GreenhouseConnector().fetch_jobs(gh_target, client)
        lv_res = await LeverConnector(page_size=2).fetch_jobs(lv_target, client)

    assert gh_res.discovery_status == DiscoveryStatus.SUCCESS
    assert gh_res.pages_fetched == 2
    assert gh_res.fetched_count == 2
    assert gh_res.pagination_complete is True

    assert lv_res.discovery_status == DiscoveryStatus.SUCCESS
    assert lv_res.pages_fetched == 2
    assert lv_res.fetched_count == 3
    assert lv_res.pagination_complete is True


@pytest.mark.anyio
async def test_partial_pagination_on_second_page_failure(fast_settings) -> None:
    target = CompanyBoardTarget(
        company_id=uuid.uuid4(),
        company_name="PartialGH",
        ats_provider="Greenhouse",
        ats_identifier="partialgh",
        source_scope="greenhouse:partialgh",
    )

    def handler(req: httpx.Request) -> httpx.Response:
        if "page=2" in str(req.url):
            return httpx.Response(500, text="Internal Server Error")
        return httpx.Response(
            200,
            json={"jobs": [{"id": 10, "title": "Software Engineer Intern", "absolute_url": "https://boards.greenhouse.io/partialgh/jobs/10"}], "meta": {"total": 3, "next_page": 2}},
        )

    async with AsyncHttpClient(settings=fast_settings, transport=_make_mock_transport(handler)) as client:
        res = await GreenhouseConnector().fetch_jobs(target, client)

    assert res.discovery_status == DiscoveryStatus.PARTIAL
    assert res.is_full_sync is False
    assert res.pagination_complete is False
    assert res.source_coverage == SourceCoverage.PARTIAL
    assert res.fetched_count == 1
    assert "page 2" in (res.error_details or "")


@pytest.mark.anyio
async def test_http_429_retry_after_500_404_403_timeout_and_malformed_json(fast_settings) -> None:
    target = CompanyBoardTarget(
        company_id=uuid.uuid4(),
        company_name="ReliabilityTest",
        ats_provider="Greenhouse",
        ats_identifier="rel",
        source_scope="greenhouse:rel",
    )

    # 1. HTTP 429 + Retry-After -> recovers on retry
    calls_429 = {"n": 0}

    def handle_429(req: httpx.Request) -> httpx.Response:
        calls_429["n"] += 1
        if calls_429["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "0.01"}, text="rate limited")
        return httpx.Response(200, json={"jobs": [], "meta": {"total": 0}})

    async with AsyncHttpClient(settings=fast_settings, transport=_make_mock_transport(handle_429)) as client:
        r_429 = await GreenhouseConnector().fetch_jobs(target, client)
    assert calls_429["n"] == 2
    assert r_429.discovery_status == DiscoveryStatus.EMPTY_SUCCESS

    # 2. HTTP 500 exhausted retries -> FAILED
    async with AsyncHttpClient(
        settings=fast_settings,
        transport=_make_mock_transport(lambda req: httpx.Response(500, text="boom")),
    ) as client:
        r_500 = await GreenhouseConnector().fetch_jobs(target, client)
    assert r_500.discovery_status == DiscoveryStatus.FAILED
    assert r_500.http_status == 500

    # 3. Permanent HTTP 404 -> FAILED immediately (no retries)
    calls_404 = {"n": 0}

    def handle_404(req: httpx.Request) -> httpx.Response:
        calls_404["n"] += 1
        return httpx.Response(404, text="Not Found")

    async with AsyncHttpClient(settings=fast_settings, transport=_make_mock_transport(handle_404)) as client:
        r_404 = await GreenhouseConnector().fetch_jobs(target, client)
    assert calls_404["n"] == 1
    assert r_404.discovery_status == DiscoveryStatus.FAILED
    assert r_404.http_status == 404

    # 4. Access block HTTP 403 -> BLOCKED
    async with AsyncHttpClient(
        settings=fast_settings,
        transport=_make_mock_transport(lambda req: httpx.Response(403, text="Forbidden")),
    ) as client:
        r_403 = await GreenhouseConnector().fetch_jobs(target, client)
    assert r_403.discovery_status == DiscoveryStatus.BLOCKED

    # 5. Timeout -> FAILED
    def handle_timeout(req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=req)

    async with AsyncHttpClient(settings=fast_settings, transport=_make_mock_transport(handle_timeout)) as client:
        r_to = await GreenhouseConnector().fetch_jobs(target, client)
    assert r_to.discovery_status == DiscoveryStatus.FAILED
    assert "ReadTimeout" in (r_to.error_details or "")

    # 6. Malformed JSON -> FAILED
    async with AsyncHttpClient(
        settings=fast_settings,
        transport=_make_mock_transport(lambda req: httpx.Response(200, text="{broken json")),
    ) as client:
        r_bad_json = await GreenhouseConnector().fetch_jobs(target, client)
    assert r_bad_json.discovery_status == DiscoveryStatus.FAILED
    assert "Malformed JSON" in (r_bad_json.error_details or "")

    # 7. HTTP 200 HTML page masquerading as API -> FAILED (never EMPTY_SUCCESS)
    async with AsyncHttpClient(
        settings=fast_settings,
        transport=_make_mock_transport(
            lambda req: httpx.Response(
                200, headers={"content-type": "text/html"}, text="<html><body>Page not found</body></html>"
            )
        ),
    ) as client:
        r_html = await GreenhouseConnector().fetch_jobs(target, client)
    assert r_html.discovery_status == DiscoveryStatus.FAILED


# ---------------------------------------------------------------------------
# Service, Registry, Normalization, Deduplication & Safe Persistence tests
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_missing_board_identifier_and_unsupported_ats(session_factory, fast_settings) -> None:
    missing_cid = _seed_verified_ats_company(
        session_factory,
        company_name="Appsmith",
        ats_provider="Greenhouse",
        ats_identifier=None,
        enrichment_status="VERIFIED",
    )
    unsupported_cid = _seed_verified_ats_company(
        session_factory,
        company_name="Atlassian",
        ats_provider="iCIMS",
        ats_identifier="careers-apac-atlassian",
        enrichment_status="VERIFIED",
    )

    called = {"count": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        called["count"] += 1
        return httpx.Response(500)

    svc = JobDiscoveryService(
        session_factory, settings=fast_settings, transport=_make_mock_transport(handler)
    )
    res_missing = await svc.discover_company(missing_cid, dry_run=False, persist=True)
    res_unsup = await svc.discover_company(unsupported_cid, dry_run=False, persist=True)

    # Zero HTTP calls made for unsupported or missing board identifiers!
    assert called["count"] == 0
    assert res_missing.discovery_status == DiscoveryStatus.FAILED
    assert "Missing verified ats_identifier" in (res_missing.error_details or "")
    assert res_unsup.discovery_status == DiscoveryStatus.UNSUPPORTED
    assert "unsupported" in (res_unsup.error_details or "").lower()


@pytest.mark.anyio
async def test_normalization_dedup_persistence_dry_run_and_no_auto_closure(
    session_factory, fast_settings
) -> None:
    gh_cid = _seed_verified_ats_company(
        session_factory,
        company_name="Postman",
        ats_provider="Greenhouse",
        ats_identifier="postman",
        enrichment_status="VERIFIED",
    )

    # Feed intentionally contains:
    # 1) Internship job with explicit Unknown/sparse location
    # 2) Duplicate entry of same job ID inside the same feed
    # 3) Generic/unknown role title (must be kept, NOT discarded)
    feed_run_1 = {
        "jobs": [
            {
                "id": 101,
                "title": "Software Engineering Intern",
                "location": {"name": "Bengaluru, India"},
                "absolute_url": "https://boards.greenhouse.io/postman/jobs/101?utm_source=web",
                "content": "&lt;p&gt;6-month internship building Python APIs.&lt;/p&gt;",
                "metadata": [{"id": 1, "name": "Employment Type", "value": "Internship"}],
            },
            {
                "id": 101,
                "title": "Software Engineering Intern",
                "location": {"name": "Bengaluru, India"},
                "absolute_url": "https://boards.greenhouse.io/postman/jobs/101?gh_src=ref",
                "content": "&lt;p&gt;6-month internship building Python APIs.&lt;/p&gt;",
                "metadata": [{"id": 1, "name": "Employment Type", "value": "Internship"}],
            },
            {
                "id": 102,
                "title": "Executive Assistant",
                "location": {"name": "Remote"},
                "absolute_url": "https://boards.greenhouse.io/postman/jobs/102",
                "content": "&lt;p&gt;Coordinate leadership schedules.&lt;/p&gt;",
            },
        ],
        "meta": {"total": 3},
    }

    transport_run_1 = _make_mock_transport(lambda req: httpx.Response(200, json=feed_run_1))
    svc_1 = JobDiscoveryService(session_factory, settings=fast_settings, transport=transport_run_1)

    # A. Dry-run MUST perform zero DB mutations
    dry_res = await svc_1.discover_company(gh_cid, dry_run=True, persist=False)
    assert dry_res.discovery_status == DiscoveryStatus.SUCCESS
    assert dry_res.persisted is False
    assert dry_res.raw_count == 3
    assert dry_res.normalized_count == 2
    assert dry_res.duplicate_count == 1
    assert any(j.canonical_role is None for j in dry_res.normalized_preview)

    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(Job)) == 0
        assert session.scalar(select(func.count()).select_from(JobDiscoveryRun)) == 0

    # B. Opt-in persist Run 1 -> inserts 2 unique jobs, records 1 in-batch duplicate & UNKNOWN preserved
    real_res_1 = await svc_1.discover_company(gh_cid, dry_run=False, persist=True)
    assert real_res_1.persisted is True
    assert real_res_1.new_count == 2
    assert real_res_1.duplicate_count == 1

    with session_factory() as session:
        jobs = session.scalars(select(Job).where(Job.company_id == gh_cid)).all()
        assert len(jobs) == 2
        intern_job = next(j for j in jobs if j.external_job_id == "101")
        unknown_role_job = next(j for j in jobs if j.external_job_id == "102")
        assert intern_job.status == "OPEN"
        assert intern_job.employment_type == "INTERNSHIP"
        assert intern_job.deduplication_key.startswith("ext:")
        assert unknown_role_job.canonical_role == "Unknown"
        assert unknown_role_job.graduation_year_eligibility == "UNCLEAR"
        first_seen_saved = intern_job.first_seen_at
        hist = session.scalars(select(JobStatusHistory).where(JobStatusHistory.job_id == intern_job.id)).all()
        assert len(hist) == 1

    # C. Subsequent failed discovery run (HTTP 500) must NOT close existing jobs!
    svc_fail = JobDiscoveryService(
        session_factory,
        settings=fast_settings,
        transport=_make_mock_transport(lambda req: httpx.Response(500, text="server error")),
    )
    fail_res = await svc_fail.discover_company(gh_cid, dry_run=False, persist=True)
    assert fail_res.discovery_status == DiscoveryStatus.FAILED

    # D. Subsequent single EMPTY_SUCCESS run also must NOT auto-close existing jobs!
    svc_empty = JobDiscoveryService(
        session_factory,
        settings=fast_settings,
        transport=_make_mock_transport(lambda req: httpx.Response(200, json={"jobs": [], "meta": {"total": 0}})),
    )
    empty_res = await svc_empty.discover_company(gh_cid, dry_run=False, persist=True)
    assert empty_res.discovery_status == DiscoveryStatus.EMPTY_SUCCESS

    with session_factory() as session:
        jobs_after = session.scalars(select(Job).where(Job.company_id == gh_cid)).all()
        assert len(jobs_after) == 2
        assert all(j.status == "OPEN" and j.is_active is True for j in jobs_after)
        saved_101 = next(j for j in jobs_after if j.external_job_id == "101")
        assert saved_101.first_seen_at == first_seen_saved


def test_discover_jobs_cli_dry_run_and_stats(tmp_path: Path, capsys) -> None:
    db_url = f"sqlite:///{(tmp_path / 'cli_disc.db').as_posix()}"
    assert discover_cli_main(["stats", "--database-url", db_url]) == 0
    stats_out = json.loads(capsys.readouterr().out)
    assert stats_out["total_jobs"] == 0

    assert discover_cli_main(["discover-batch", "--provider", "all", "--dry-run", "--database-url", db_url]) == 0
    batch_out = json.loads(capsys.readouterr().out)
    assert batch_out["dry_run"] is True
    assert batch_out["persisted"] is False


@pytest.mark.anyio
async def test_batch_both_providers_upsert_update_and_no_candidate_profile_coupling(
    session_factory, fast_settings
) -> None:
    gh_cid = _seed_verified_ats_company(
        session_factory,
        company_name="Postman",
        ats_provider="Greenhouse",
        ats_identifier="postman",
        enrichment_status="VERIFIED",
    )
    lv_cid = _seed_verified_ats_company(
        session_factory,
        company_name="Razorpay",
        ats_provider="Lever",
        ats_identifier="razorpay",
        enrichment_status="VERIFIED",
    )

    desc_phase = {"v": 1}

    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if "boards-api.greenhouse.io" in url:
            return httpx.Response(
                200,
                json={
                    "jobs": [
                        {
                            "id": 301,
                            "title": "Software Engineering Intern",
                            "location": {"name": "Bengaluru"},
                            "absolute_url": "https://boards.greenhouse.io/postman/jobs/301",
                            "content": f"<p>Internship description v{desc_phase['v']}</p>",
                        }
                    ],
                    "meta": {"total": 1},
                },
            )
        return httpx.Response(
            200,
            json=[
                {
                    "id": "lv-55",
                    "text": "Graduate Software Engineer",
                    "categories": {"location": "Bengaluru, India", "commitment": "Full-time"},
                    "workplaceType": "hybrid",
                    "hostedUrl": "https://jobs.lever.co/razorpay/lv-55",
                    "description": "<p>New Graduate Software Engineer role.</p>",
                }
            ],
        )

    svc = JobDiscoveryService(
        session_factory, settings=fast_settings, transport=_make_mock_transport(handler)
    )
    rep1 = await svc.discover_batch(providers=["Greenhouse", "Lever"], dry_run=False, persist=True)
    assert rep1.companies_targeted == 2
    assert rep1.companies_succeeded == 2
    assert rep1.total_new == 2

    # Second run updates Greenhouse description -> updates existing row cleanly without duplicate
    desc_phase["v"] = 2
    rep2 = await svc.discover_batch(providers=["Greenhouse", "Lever"], dry_run=False, persist=True)
    assert rep2.total_new == 0
    assert rep2.total_updated == 1
    assert rep2.total_duplicates == 1

    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(Job)) == 2
        gh_row = session.scalar(select(Job).where(Job.company_id == gh_cid))
        lv_row = session.scalar(select(Job).where(Job.company_id == lv_cid))
        assert gh_row is not None and "v2" in (gh_row.description_text or "")
        assert lv_row is not None and lv_row.workplace_type == "HYBRID"
        assert session.scalar(select(Company).where(Company.company_id == gh_cid)).ats_identifier == "postman"
        assert session.scalar(select(CompanyEnrichment).where(CompanyEnrichment.company_id == lv_cid)).enrichment_status == "VERIFIED"

    # Confirm connectors package does not import candidate_profile
    import ast

    for py_path in Path("src/intern_tracker/connectors").glob("*.py"):
        tree = ast.parse(py_path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                assert "candidate_profile" not in node.module
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    assert "candidate_profile" not in alias.name


def _read_connector_db_snapshot(db_path: Path) -> tuple[int, int, int, int, int, str]:
    st = db_path.stat()
    conn = sqlite3.connect(str(db_path))
    try:
        companies = conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0]
        enrichments = conn.execute("SELECT COUNT(*) FROM company_enrichments").fetchone()[0]
        jobs = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        return st.st_mtime_ns, st.st_size, companies, enrichments, jobs, integrity
    finally:
        conn.close()


_CONNECTOR_DB_PATH = Path("data/intern_tracker.db")
_CONNECTOR_BASELINE_SNAPSHOT = (
    _read_connector_db_snapshot(_CONNECTOR_DB_PATH) if _CONNECTOR_DB_PATH.exists() else None
)


def test_existing_database_unmodified() -> None:
    if _CONNECTOR_DB_PATH.exists():
        assert _CONNECTOR_BASELINE_SNAPSHOT is not None
        current = _read_connector_db_snapshot(_CONNECTOR_DB_PATH)
        assert current == _CONNECTOR_BASELINE_SNAPSHOT
        assert current[2] > 0
        assert current[2] == current[3]
        assert current[5] == "ok"
