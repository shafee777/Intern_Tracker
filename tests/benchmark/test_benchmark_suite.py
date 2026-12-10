"""Comprehensive mocked tests for Checkpoint 4.5 (openroles vs strata-harvest)."""

from __future__ import annotations

import asyncio
import importlib.util
import io
import json
import sqlite3
import sys
import urllib.error
import uuid
from pathlib import Path
from typing import Any

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT / "src"))
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from benchmark.benchmark_runner import execute_benchmark
from benchmark.config import (
    DatabaseMutationError,
    capture_db_integrity_snapshot,
    verify_db_integrity,
)
from benchmark.manifest import build_benchmark_manifest, load_manifest, save_manifest
from benchmark.manifest_verifier import (
    ALLOWED_VERIFICATION_STATUSES,
    verify_careers_url_http,
    write_manifest_review_txt,
)
from benchmark.openroles_adapter import run_openroles_benchmark
from benchmark.report_writer import write_benchmark_reports
from benchmark.schemas import ExtractedJobRecord, LibraryRunResult, ManifestCompanyEntry
from benchmark.source_validator import validate_and_normalize_jobs
from benchmark.strata_harvest_adapter import run_strata_harvest_benchmark
from scripts.benchmark_external_discovery import main as benchmark_cli_main


def _make_entry(
    name: str = "SampleCo",
    url: str | None = "https://sample.io/careers",
    *,
    expected_provider: str | None = None,
    proposed_provider: str = "Unknown",
    proposed_id: str | None = None,
) -> ManifestCompanyEntry:
    return ManifestCompanyEntry(
        company_id=str(uuid.uuid5(uuid.NAMESPACE_DNS, name)),
        company_name=name,
        website="https://sample.io",
        persisted_enrichment_status="PENDING",
        dry_run_enrichment_status="PARTIALLY_VERIFIED",
        official_careers_url=url,
        benchmark_target_url=url or "https://sample.io",
        target_url_origin="official_careers_url" if url else "company_website_fallback",
        current_proposed_ats_provider=proposed_provider,
        current_proposed_ats_identifier=proposed_id,
        selection_reason="Unit test fixture",
        expected_provider=expected_provider,
    )


class _FakeUrllibResponse:
    def __init__(self, body: str, status: int = 200, headers: dict[str, str] | None = None) -> None:
        self._buf = body.encode("utf-8")
        self._pos = 0
        self.status = status
        self.headers = headers or {"Content-Type": "application/json", "Content-Length": str(len(self._buf))}
        self.length = len(self._buf)

    def read(self, n: int = -1) -> bytes:
        if n is None or n < 0:
            chunk = self._buf[self._pos :]
            self._pos = len(self._buf)
            return chunk
        chunk = self._buf[self._pos : self._pos + n]
        self._pos += len(chunk)
        return chunk

    def __enter__(self) -> _FakeUrllibResponse:
        return self

    def __exit__(self, *args: Any) -> None:
        return None


def _reset_openroles_state() -> None:
    from openroles import _http as or_http

    or_http._QUIET.clear()
    or_http._ROBOTS.clear()
    or_http._ETAGS.clear()
    or_http._DELAYS.clear()
    or_http._NEXT.clear()


@pytest.mark.anyio
async def test_openroles_valid_greenhouse_detection_and_extraction(monkeypatch: pytest.MonkeyPatch) -> None:
    from openroles import _http as or_http

    _reset_openroles_state()

    def fake_urlopen(req: Any, timeout: Any) -> Any:
        url = req.full_url
        if url.endswith("/robots.txt"):
            return _FakeUrllibResponse("User-agent: *\nAllow: /\n", status=200)
        if url == "https://sample.io/careers":
            return _FakeUrllibResponse(
                '<html><a href="https://boards.greenhouse.io/sampleco">Jobs</a></html>',
                status=200,
                headers={"Content-Type": "text/html"},
            )
        if "boards-api.greenhouse.io/v1/boards/sampleco/jobs" in url:
            payload = json.dumps(
                {
                    "jobs": [
                        {
                            "id": 101,
                            "title": "Software Engineer Intern",
                            "absolute_url": "https://boards.greenhouse.io/sampleco/jobs/101",
                            "location": {"name": "Bengaluru, India"},
                            "departments": [{"name": "Engineering"}],
                            "first_published": "2026-12-01T00:00:00Z",
                            "content": "<p>2027 graduating batch BE CSE intern in Bengaluru.</p>",
                        }
                    ]
                }
            )
            return _FakeUrllibResponse(payload, status=200)
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, io.BytesIO(b""))

    monkeypatch.setattr(or_http, "_urlopen", fake_urlopen)
    # Bypass robots_txt's direct urllib.request.urlopen via monkeypatch too
    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    entry = _make_entry("SampleCo", "https://sample.io/careers", expected_provider="Greenhouse")
    res = await run_openroles_benchmark(entry)

    assert res.execution_status == "SUCCESS"
    assert res.detected_provider == "Greenhouse"
    assert res.detected_board_identifier == "sampleco"
    assert res.provider_detection_method == "official_careers_page_link"
    assert res.number_of_jobs == 1
    assert res.pagination_complete is True
    assert res.llm_used is False
    assert res.browser_used is False
    j = res.jobs[0]
    assert j.validation_status == "VALID"
    assert j.normalized is not None
    assert j.normalized.employment_type == "INTERNSHIP"
    assert j.relevance.internship_explicitly_mentioned is True
    assert j.relevance.india_location_explicitly_supported is True
    assert j.relevance.grad_2027_explicitly_stated is True
    assert j.relevance.candidate_relevant_overall is True


@pytest.mark.anyio
async def test_openroles_unknown_ats_empty_invalid_json_and_403_429_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openroles import _http as or_http
    import urllib.request

    _reset_openroles_state()

    # 1. Unknown ATS + empty careersite
    def handler_unknown(req: Any, timeout: Any = None) -> Any:
        url = req.full_url
        if url.endswith("/robots.txt"):
            return _FakeUrllibResponse("User-agent: *\nAllow: /\n", status=200)
        if url == "https://unknownco.io/careers":
            return _FakeUrllibResponse("<html><body>No ATS links</body></html>", status=200)
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, io.BytesIO(b""))

    monkeypatch.setattr(or_http, "_urlopen", handler_unknown)
    monkeypatch.setattr(urllib.request, "urlopen", handler_unknown)
    res_unk = await run_openroles_benchmark(_make_entry("UnknownCo", "https://unknownco.io/careers"))
    assert res_unk.detected_provider == "Unknown"
    assert res_unk.number_of_jobs == 0

    # 2. HTTP 200 invalid JSON on Greenhouse API + incorrect board identifier
    _reset_openroles_state()

    def handler_bad_json(req: Any, timeout: Any = None) -> Any:
        url = req.full_url
        if url.endswith("/robots.txt"):
            return _FakeUrllibResponse("User-agent: *\nAllow: /\n", status=200)
        if "boards-api.greenhouse.io" in url:
            return _FakeUrllibResponse("<html>Not JSON</html>", status=200)
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, io.BytesIO(b""))

    monkeypatch.setattr(or_http, "_urlopen", handler_bad_json)
    monkeypatch.setattr(urllib.request, "urlopen", handler_bad_json)
    res_bad = await run_openroles_benchmark(
        _make_entry("WrongBoard", "https://boards.greenhouse.io/wrongslug")
    )
    assert res_bad.detected_provider == "Greenhouse"
    assert res_bad.detected_board_identifier == "wrongslug"
    assert res_bad.execution_status == "FAILED"
    assert res_bad.number_of_jobs == 0

    # 3. Empty job board
    _reset_openroles_state()

    def handler_empty(req: Any, timeout: Any = None) -> Any:
        url = req.full_url
        if url.endswith("/robots.txt"):
            return _FakeUrllibResponse("User-agent: *\nAllow: /\n", status=200)
        if "boards-api.greenhouse.io" in url:
            return _FakeUrllibResponse('{"jobs": []}', status=200)
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, io.BytesIO(b""))

    monkeypatch.setattr(or_http, "_urlopen", handler_empty)
    monkeypatch.setattr(urllib.request, "urlopen", handler_empty)
    res_empty = await run_openroles_benchmark(
        _make_entry("EmptyBoard", "https://boards.greenhouse.io/emptyco")
    )
    assert res_empty.execution_status == "EMPTY_SUCCESS"
    assert res_empty.number_of_jobs == 0

    # 4. 403 / Robots disallowed
    _reset_openroles_state()

    def handler_403(req: Any, timeout: Any = None) -> Any:
        raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, io.BytesIO(b""))

    monkeypatch.setattr(or_http, "_urlopen", handler_403)
    monkeypatch.setattr(urllib.request, "urlopen", handler_403)
    res_403 = await run_openroles_benchmark(_make_entry("BlockedCo", "https://blocked.io/careers"))
    assert res_403.execution_status == "BLOCKED"
    assert res_403.blocked_reason is not None

    # 5. 429 + Retry-After
    _reset_openroles_state()

    def handler_429(req: Any, timeout: Any = None) -> Any:
        url = req.full_url
        if url.endswith("/robots.txt"):
            return _FakeUrllibResponse("User-agent: *\nAllow: /\n", status=200)
        raise urllib.error.HTTPError(
            url, 429, "Too Many Requests", {"Retry-After": "120"}, io.BytesIO(b"")
        )

    monkeypatch.setattr(or_http, "_urlopen", handler_429)
    monkeypatch.setattr(urllib.request, "urlopen", handler_429)
    res_429 = await run_openroles_benchmark(
        _make_entry("RateLimitedCo", "https://boards.greenhouse.io/rlco")
    )
    assert res_429.execution_status == "BLOCKED"
    assert res_429.rate_limit_events >= 1

    # 6. Timeout boundary
    _reset_openroles_state()

    def handler_slow(req: Any, timeout: Any = None) -> Any:
        import time

        time.sleep(0.5)
        return _FakeUrllibResponse("{}", status=200)

    monkeypatch.setattr(or_http, "_urlopen", handler_slow)
    monkeypatch.setattr(urllib.request, "urlopen", handler_slow)
    res_to = await run_openroles_benchmark(
        _make_entry("SlowCo", "https://slow.io/careers"),
        timeout_seconds=0.05,
    )
    assert res_to.execution_status == "TIMEOUT"


@pytest.mark.anyio
async def test_openroles_workday_pagination_truncation_and_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openroles import _http as or_http
    import urllib.request

    _reset_openroles_state()

    def make_postings(n: int, start: int = 0) -> list[dict[str, Any]]:
        return [
            {
                "title": f"Backend Engineer {i}",
                "externalPath": f"/job/Bengaluru/Backend-Engineer_{i}",
                "locationsText": "Bengaluru, India",
                "postedOn": "Posted Today",
            }
            for i in range(start, start + n)
        ]

    # Truncated: 60 postings returned when board reports total=120
    def handler_truncated(req: Any, timeout: Any = None) -> Any:
        url = req.full_url
        if url.endswith("/robots.txt"):
            return _FakeUrllibResponse("User-agent: *\nAllow: /\n", status=200)
        if "/wday/cxs/" in url and url.endswith("/jobs"):
            body = json.loads(req.data.decode("utf-8"))
            off = int(body.get("offset", 0))
            return _FakeUrllibResponse(
                json.dumps({"total": 120, "jobPostings": make_postings(20, off)}),
                status=200,
            )
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, io.BytesIO(b""))

    monkeypatch.setattr(or_http, "_urlopen", handler_truncated)
    monkeypatch.setattr(urllib.request, "urlopen", handler_truncated)
    res_trunc = await run_openroles_benchmark(
        _make_entry("WorkdayBig", "https://bigco.wd5.myworkdayjobs.com/Careers")
    )
    assert res_trunc.detected_provider == "Workday"
    assert res_trunc.number_of_jobs == 60
    assert res_trunc.pagination_complete is False

    # Complete pagination: total=25 (<60)
    _reset_openroles_state()

    def handler_complete(req: Any, timeout: Any = None) -> Any:
        url = req.full_url
        if url.endswith("/robots.txt"):
            return _FakeUrllibResponse("User-agent: *\nAllow: /\n", status=200)
        if "/wday/cxs/" in url and url.endswith("/jobs"):
            body = json.loads(req.data.decode("utf-8"))
            off = int(body.get("offset", 0))
            cnt = 20 if off == 0 else 5
            return _FakeUrllibResponse(
                json.dumps({"total": 25, "jobPostings": make_postings(cnt, off)}),
                status=200,
            )
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, io.BytesIO(b""))

    monkeypatch.setattr(or_http, "_urlopen", handler_complete)
    monkeypatch.setattr(urllib.request, "urlopen", handler_complete)
    res_ok = await run_openroles_benchmark(
        _make_entry("WorkdaySmall", "https://smallco.wd1.myworkdayjobs.com/External")
    )
    assert res_ok.number_of_jobs == 25
    assert res_ok.pagination_complete is True


@pytest.mark.anyio
async def test_strata_harvest_adapter_llm_disabled_403_429_timeout_and_valid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from strata_harvest import crawler as sh_crawler, detector as sh_detector
    from strata_harvest.models import FetchResult
    from strata_harvest.parsers import ashby as sh_ashby
    from strata_harvest.utils import http as sh_http, robots as sh_robots

    def _patch_safe_fetch(fn: Any) -> None:
        monkeypatch.setattr(sh_http, "safe_fetch", fn)
        monkeypatch.setattr(sh_robots, "safe_fetch", fn)
        monkeypatch.setattr(sh_crawler, "safe_fetch", fn)
        monkeypatch.setattr(sh_detector, "safe_fetch", fn)
        monkeypatch.setattr(sh_ashby, "safe_fetch", fn)

    # 1. Valid Greenhouse extraction with LLM disabled
    async def mock_fetch_ok(url: str, **kwargs: Any) -> FetchResult:
        if "boards-api.greenhouse.io" in url:
            return FetchResult(
                url=url,
                status_code=200,
                content=json.dumps(
                    {
                        "jobs": [
                            {
                                "id": 500,
                                "title": "ML Intern",
                                "absolute_url": "https://boards.greenhouse.io/ghco/jobs/500",
                                "location": {"name": "Remote - India"},
                                "departments": [{"name": "AI"}],
                                "content": "<p>Remote India ML Intern</p>",
                            }
                        ]
                    }
                ),
            )
        return FetchResult(
            url=url,
            status_code=200,
            content='<html><a href="https://boards.greenhouse.io/ghco">Careers</a></html>',
        )

    _patch_safe_fetch(mock_fetch_ok)
    res_ok = await run_strata_harvest_benchmark(
        _make_entry("GHCo", "https://boards.greenhouse.io/ghco", expected_provider="Greenhouse")
    )
    assert res_ok.execution_status == "SUCCESS"
    assert res_ok.detected_provider == "Greenhouse"
    assert res_ok.number_of_jobs == 1
    assert res_ok.llm_used is False
    assert res_ok.llm_cost_usd == 0.0
    assert res_ok.jobs[0].relevance.remote_india_explicitly_supported is True

    # 2. HTTP 403 / CAPTCHA -> BLOCKED
    async def mock_fetch_403(url: str, **kwargs: Any) -> FetchResult:
        if url.endswith("/robots.txt"):
            return FetchResult(url=url, status_code=200, content="User-agent: *\nAllow: /\n")
        return FetchResult(
            url=url,
            status_code=403,
            content="<html><div class='cf-turnstile'>Verify</div></html>",
            error="HTTP 403: forbidden",
        )

    _patch_safe_fetch(mock_fetch_403)
    res_403 = await run_strata_harvest_benchmark(_make_entry("GateCo", "https://gate.io/careers"))
    assert res_403.execution_status == "BLOCKED"
    assert res_403.http_status == 403

    # 3. HTTP 429 rate-limit tracking
    async def mock_fetch_429(url: str, **kwargs: Any) -> FetchResult:
        return FetchResult(url=url, status_code=429, error="HTTP 429: too many requests")

    _patch_safe_fetch(mock_fetch_429)
    res_429 = await run_strata_harvest_benchmark(
        _make_entry("RLCo", "https://boards.greenhouse.io/rlco")
    )
    assert res_429.rate_limit_events >= 1

    # 4. Timeout handling
    async def mock_fetch_slow(url: str, **kwargs: Any) -> FetchResult:
        await asyncio.sleep(0.5)
        return FetchResult(url=url, status_code=200, content="")

    _patch_safe_fetch(mock_fetch_slow)
    res_to = await run_strata_harvest_benchmark(
        _make_entry("SlowSH", "https://slowsh.io/careers"),
        timeout_seconds=0.05,
    )
    assert res_to.execution_status == "TIMEOUT"

    # 5. LLM guard if litellm were present
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: object() if name == "litellm" else None)
    res_llm_guard = await run_strata_harvest_benchmark(
        _make_entry("LLMGuardCo", "https://llmguard.io/careers")
    )
    assert res_llm_guard.execution_status == "FAILED"
    assert res_llm_guard.llm_used is False
    assert "litellm" in (res_llm_guard.extraction_error or "")


def test_source_validation_duplicates_missing_fields_invalid_urls_and_normalizer() -> None:
    cid = str(uuid.uuid4())
    raw_jobs = [
        ExtractedJobRecord(
            original_title="Software Engineer Intern",
            original_job_url="https://jobs.lever.co/acme/abc-123",
            application_url="https://jobs.lever.co/acme/abc-123/apply",
            external_job_id="abc-123",
            location="Bengaluru, India",
            description="Paid internship for 2027 batch CSE students in Bengaluru.",
            employment_type="Internship",
            extraction_method="test",
            evidence_snippets=["title=Software Engineer Intern"],
        ),
        # Duplicate of first job
        ExtractedJobRecord(
            original_title="Software Engineer Intern",
            original_job_url="https://jobs.lever.co/acme/abc-123?utm_source=linkedin",
            application_url="https://jobs.lever.co/acme/abc-123/apply",
            external_job_id="abc-123",
            location=None,
            description=None,
            extraction_method="test",
        ),
        # Aggregator URL (LinkedIn)
        ExtractedJobRecord(
            original_title="Backend Engineer",
            original_job_url="https://www.linkedin.com/jobs/view/999",
            application_url="https://www.linkedin.com/jobs/view/999",
            location="Remote",
            description="Remote role",
            extraction_method="test",
        ),
        # Careers marketing page misidentified as a job
        ExtractedJobRecord(
            original_title="Careers",
            original_job_url="https://acme.io/careers",
            application_url="https://acme.io/careers",
            extraction_method="test",
        ),
        # Generic remote without India (must NOT set remote_india)
        ExtractedJobRecord(
            original_title="Intern - Product Design",
            original_job_url="https://jobs.lever.co/acme/des-456",
            application_url="https://jobs.lever.co/acme/des-456",
            external_job_id="des-456",
            location="Remote",
            description="Summer intern role.",
            extraction_method="test",
        ),
    ]

    validated = validate_and_normalize_jobs(
        company_id=cid,
        library_name="openroles",
        detected_provider="Lever",
        detected_board_identifier="acme",
        jobs=raw_jobs,
    )

    assert validated[0].validation_status == "VALID"
    assert validated[0].normalized is not None
    assert validated[0].normalized.employment_type == "INTERNSHIP"
    assert validated[0].relevance.india_location_explicitly_supported is True
    assert validated[0].relevance.grad_2027_explicitly_stated is True

    assert validated[1].validation_status == "DUPLICATE"
    assert "duplicate_posting" in validated[1].validation_flags
    assert "missing_description" in validated[1].validation_flags
    assert "description" in validated[1].missing_fields
    assert "location" in validated[1].missing_fields

    assert validated[2].validation_status == "INVALID"
    assert "aggregator_redirect" in validated[2].validation_flags

    assert validated[3].validation_status == "INVALID"
    assert "invalid_or_generic_title" in validated[3].validation_flags
    assert "careers_marketing_page_or_generic_url" in validated[3].validation_flags

    # Never infer remote India from bare "Remote" or 2027 eligibility from generic "intern"
    assert validated[4].relevance.remote_india_explicitly_supported is False
    assert validated[4].relevance.grad_2027_explicitly_stated is False


def test_db_integrity_verification_detects_mutations_and_production_connectors_untouched(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "ro_test.db"
    conn = sqlite3.connect(db_file)
    conn.executescript(
        """
        CREATE TABLE companies (company_id TEXT PRIMARY KEY, company_name TEXT);
        CREATE TABLE company_enrichments (enrichment_id TEXT PRIMARY KEY, company_id TEXT, enrichment_status TEXT);
        CREATE TABLE enrichment_field_evidence (evidence_id TEXT PRIMARY KEY);
        CREATE TABLE enrichment_audit_logs (audit_id TEXT PRIMARY KEY);
        CREATE TABLE jobs (id TEXT PRIMARY KEY, status TEXT);
        INSERT INTO companies VALUES ('1', 'Acme');
        """
    )
    conn.commit()
    conn.close()

    snap_before = capture_db_integrity_snapshot(db_file)
    snap_same = capture_db_integrity_snapshot(db_file)
    assert verify_db_integrity(snap_before, snap_same)["unchanged"] is True

    # Simulate unexpected job insert -> must raise DatabaseMutationError
    conn = sqlite3.connect(db_file)
    conn.execute("INSERT INTO jobs VALUES ('j1', 'OPEN')")
    conn.commit()
    conn.close()

    snap_mutated = capture_db_integrity_snapshot(db_file)
    with pytest.raises(DatabaseMutationError):
        verify_db_integrity(snap_before, snap_mutated)

    # Confirm production connector registry still only supports Greenhouse & Lever
    from intern_tracker.connectors.registry import SUPPORTED_ATS_PROVIDERS

    assert SUPPORTED_ATS_PROVIDERS == {"Greenhouse", "Lever"}


@pytest.mark.anyio
async def test_manifest_50_companies_and_offline_report_regeneration(tmp_path: Path) -> None:
    manifest = build_benchmark_manifest(limit=50)
    assert manifest.total_companies == 50
    assert len({c.company_id for c in manifest.companies}) == 50
    assert manifest.status_quotas == {
        "VERIFIED": 7,
        "PARTIALLY_VERIFIED": 15,
        "FAILED": 8,
        "NEEDS_MANUAL_REVIEW": 20,
    }

    man_path = save_manifest(manifest, output_path=tmp_path / "manifest.json")
    loaded = load_manifest(man_path)
    assert loaded.total_companies == 50

    async def fake_runner(entry: ManifestCompanyEntry, **kwargs: Any) -> LibraryRunResult:
        return LibraryRunResult(
            benchmark_id=kwargs["benchmark_id"],
            company_id=entry.company_id,
            company_name=entry.company_name,
            library_name="mock_lib",
            library_version="1.0",
            execution_status="EMPTY_SUCCESS",
            official_careers_url=entry.official_careers_url,
            target_url_used=entry.benchmark_target_url,
        )

    payload = await execute_benchmark(
        loaded,
        openroles_runner=fake_runner,
        strata_runner=fake_runner,
        check_db_integrity=True,
    )
    assert payload["database_integrity_verification"]["unchanged"] is True

    outputs = write_benchmark_reports(
        payload,
        manifest=loaded,
        output_dir=tmp_path,
        timestamp="20261210_999999",
        write_json=True,
    )
    assert Path(outputs["json_path"]).exists()
    assert Path(outputs["txt_path"]).exists()
    assert Path(outputs["csv_path"]).exists()
    assert Path(outputs["recommendation_path"]).exists()

    # Offline regeneration CLI test (no HTTP)
    rc = benchmark_cli_main(
        [
            "report",
            "--input",
            outputs["json_path"],
            "--manifest",
            str(man_path),
            "--output-dir",
            str(tmp_path / "regen"),
            "--timestamp",
            "20261210_888888",
        ]
    )
    assert rc == 0
    assert (tmp_path / "regen" / "benchmark_50_company_20261210_888888.txt").exists()
    assert (tmp_path / "regen" / "benchmark_50_company_comparison_20261210_888888.csv").exists()
    assert (tmp_path / "regen" / "benchmark_50_company_recommendation.md").exists()


@pytest.mark.anyio
async def test_strata_harvest_robots_txt_all_five_cases_without_bypass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify all 5 mocked robots.txt scenarios without bypassing real Disallow rules."""
    from strata_harvest import crawler as sh_crawler, detector as sh_detector
    from strata_harvest.models import FetchResult
    from strata_harvest.parsers import (
        ashby as sh_ashby,
        greenhouse as sh_greenhouse,
        lever as sh_lever,
        smartrecruiters as sh_sr,
    )
    from strata_harvest.utils import http as sh_http, robots as sh_robots

    def _patch_all(fn: Any) -> None:
        for mod in (
            sh_http,
            sh_robots,
            sh_crawler,
            sh_detector,
            sh_ashby,
            sh_greenhouse,
            sh_lever,
            sh_sr,
        ):
            monkeypatch.setattr(mod, "safe_fetch", fn)

    board_json = json.dumps(
        {
            "jobs": [
                {
                    "id": 901,
                    "title": "Software Intern",
                    "absolute_url": "https://boards.greenhouse.io/robotco/jobs/901",
                    "location": {"name": "Bengaluru, India"},
                    "content": "<p>Intern role</p>",
                }
            ]
        }
    )

    def _make_mock(robots_result_factory: Any) -> Any:
        async def _mock(url: str, **kwargs: Any) -> FetchResult:
            if url.endswith("/robots.txt"):
                return robots_result_factory(url)
            if "boards-api.greenhouse.io" in url:
                return FetchResult(url=url, status_code=200, content=board_json)
            return FetchResult(
                url=url,
                status_code=200,
                content='<html><a href="https://boards.greenhouse.io/robotco">Careers</a></html>',
            )

        return _mock

    # 1. robots.txt returns 200 with allowed path -> permits page fetch (never blocked)
    _patch_all(
        _make_mock(
            lambda u: FetchResult(url=u, status_code=200, content="User-agent: *\nAllow: /\n")
        )
    )
    res_allow = await run_strata_harvest_benchmark(
        _make_entry("AllowCo", "https://allow.example/careers")
    )
    assert res_allow.execution_status in {"SUCCESS", "EMPTY_SUCCESS"}
    assert res_allow.blocked_reason is None
    assert res_allow.http_status == 200
    assert res_allow.http_request_count >= 2

    # 2. robots.txt returns 200 with disallowed path -> respects block, not flagged as lib bug
    _patch_all(
        _make_mock(
            lambda u: FetchResult(url=u, status_code=200, content="User-agent: *\nDisallow: /\n")
        )
    )
    res_disallow = await run_strata_harvest_benchmark(
        _make_entry("DisallowCo", "https://disallow.example/careers")
    )
    assert res_disallow.execution_status == "BLOCKED"
    assert "site robots.txt directive" in (res_disallow.blocked_reason or "")
    assert not any("RobotsTxtChecker" in n for n in res_disallow.notes)

    # 3. robots.txt returns 404 -> library fails closed; must record as library limitation
    _patch_all(
        _make_mock(
            lambda u: FetchResult(url=u, status_code=404, error="HTTP 404: not found")
        )
    )
    res_404 = await run_strata_harvest_benchmark(
        _make_entry("Robots404Co", "https://r404.example/careers")
    )
    assert res_404.execution_status == "BLOCKED"
    assert "Library limitation" in (res_404.blocked_reason or "")
    assert any("RobotsTxtChecker" in n for n in res_404.notes)

    # 4. robots.txt returns 200 empty response -> library fails closed; recorded as limitation
    _patch_all(_make_mock(lambda u: FetchResult(url=u, status_code=200, content="")))
    res_empty = await run_strata_harvest_benchmark(
        _make_entry("RobotsEmptyCo", "https://rempty.example/careers")
    )
    assert res_empty.execution_status == "BLOCKED"
    assert "Library limitation" in (res_empty.blocked_reason or "")

    # 5. robots.txt times out -> library fails closed; recorded as limitation
    _patch_all(
        _make_mock(
            lambda u: FetchResult(url=u, status_code=None, error="ReadTimeout: timed out")
        )
    )
    res_timeout = await run_strata_harvest_benchmark(
        _make_entry("RobotsTimeoutCo", "https://rtime.example/careers")
    )
    assert res_timeout.execution_status == "BLOCKED"
    assert "Library limitation" in (res_timeout.blocked_reason or "")
    assert any("RobotsTxtChecker" in n for n in res_timeout.notes)


def test_official_careers_url_http_validator_rejects_homepages_and_non_careers() -> None:
    import httpx

    def _handler(request: httpx.Request) -> httpx.Response:
        u = str(request.url)
        if u == "https://acme.example/":
            return httpx.Response(200, text="<html><title>Acme Homepage</title><body>Welcome</body></html>")
        if u == "https://acme.example/blog":
            return httpx.Response(200, text="<html><title>Acme Blog</title><body>Engineering articles</body></html>")
        if u == "https://acme.example/about":
            return httpx.Response(200, text="<html><title>About Acme</title><body>Our story</body></html>")
        if u == "https://acme.example/careers-redirect":
            return httpx.Response(302, headers={"Location": "https://careers.acme.example/jobs"})
        if u == "https://careers.acme.example/jobs":
            return httpx.Response(
                200,
                text="<html><title>Careers at Acme</title><body>Explore open positions in engineering.</body></html>",
            )
        if u == "https://blocked.example/careers":
            return httpx.Response(403, text="<html><title>Just a moment...</title></html>")
        return httpx.Response(404, text="Not found")

    transport = httpx.MockTransport(_handler)

    # Homepage + blog + about MUST be rejected
    bad_res = verify_careers_url_http(
        [
            "https://acme.example/",
            "https://acme.example/blog",
            "https://acme.example/about",
        ],
        website="https://acme.example",
        transport=transport,
    )
    assert bad_res.careers_url_verified is False
    assert bad_res.careers_url_verification_status == "UNVERIFIED"
    assert bad_res.official_careers_url is None

    # Redirect following to real official careers portal succeeds
    good_res = verify_careers_url_http(
        ["https://acme.example/careers-redirect"],
        website="https://acme.example",
        transport=transport,
    )
    assert good_res.careers_url_verified is True
    assert good_res.careers_url_verification_status == "VERIFIED_OFFICIAL_CAREERS"
    assert good_res.careers_url_final == "https://careers.acme.example/jobs"

    # 403 block is classified BLOCKED and not bypassed
    blk_res = verify_careers_url_http(
        ["https://blocked.example/careers"],
        website="https://blocked.example",
        transport=transport,
    )
    assert blk_res.careers_url_verified is False
    assert blk_res.careers_url_verification_status == "BLOCKED"


def test_corrected_manifest_quality_controls_india_and_review_file(tmp_path: Path) -> None:
    manifest = build_benchmark_manifest(limit=50)
    assert manifest.manifest_version == "2.0"
    assert manifest.total_companies == 50
    assert manifest.status_quotas == {
        "VERIFIED": 7,
        "PARTIALLY_VERIFIED": 15,
        "FAILED": 8,
        "NEEDS_MANUAL_REVIEW": 20,
    }

    # Zero homepage fallbacks anywhere; every status matches allowed enum
    assert all(c.target_url_origin != "company_website_fallback" for c in manifest.companies)
    assert all(c.careers_url_verification_status in ALLOWED_VERIFICATION_STATUSES for c in manifest.companies)
    assert all(bool(c.careers_url_verification_method) for c in manifest.companies)
    assert all(bool(c.careers_url_evidence) for c in manifest.companies)
    assert sum(1 for c in manifest.companies if c.careers_url_verified) == 49
    assert len(manifest.quota_limitations) >= 1
    assert len(manifest.replacements) >= 10

    by_name = {c.company_name: c for c in manifest.companies}

    # Verify control companies + Dream11 + Groww
    assert by_name["Razorpay"].expected_provider == "Greenhouse"
    assert "razorpaysoftwareprivatelimited" in (by_name["Razorpay"].expected_provider_evidence_url or "")
    assert by_name["CRED"].expected_provider == "Lever"
    assert by_name["Composio"].expected_provider == "Ashby"
    assert by_name["BrowserStack"].expected_provider == "Workday"
    assert by_name["American Express"].expected_provider == "Oracle"
    assert by_name["American Express"].india_listings_accessible == "NO_404_ON_INDIA_LOCALE"
    assert by_name["Atlassian"].expected_provider == "iCIMS"
    assert by_name["Atomicwork"].expected_provider == "Polymer"

    # Dream11: 404 Lever endpoint must NOT confirm expected_provider
    assert by_name["Dream11"].expected_provider is None
    assert "404" in (by_name["Dream11"].careers_url_evidence or "")

    # Groww: EU Greenhouse board + hostname validated separately
    assert by_name["Groww"].expected_provider == "Greenhouse"
    assert by_name["Groww"].expected_provider_evidence_url == "https://job-boards.eu.greenhouse.io/groww"

    # MakeMyTrip SPA held cleanly without homepage fallback under FAILED
    assert by_name["MakeMyTrip"].dry_run_enrichment_status == "FAILED"
    assert by_name["MakeMyTrip"].careers_url_verified is False
    assert by_name["MakeMyTrip"].careers_url_verification_status == "MANUAL_REVIEW_REQUIRED"
    assert by_name["MakeMyTrip"].benchmark_target_url is None

    review_path = write_manifest_review_txt(manifest, output_path=tmp_path / "review.txt")
    review_text = review_path.read_text(encoding="utf-8")
    assert "Homepage Fallbacks Used : 0" in review_text
    assert "1. QUOTA LIMITATIONS & APPROVAL REQUEST" in review_text
    assert "2. CONTROL COMPANIES & SPECIAL VALIDATIONS" in review_text
    assert "3. REPLACEMENTS & REASONS (V1.0 -> V2.0)" in review_text
    assert "[43] MakeMyTrip" in review_text

