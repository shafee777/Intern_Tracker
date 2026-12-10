"""Tests for Checkpoint 4.2 full registry validation audit reporting."""

from __future__ import annotations

import json
import ssl
import sys
import uuid
from pathlib import Path

import httpx
import pytest
from sqlalchemy import func, select

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scripts.enrich_companies import main as cli_main

from intern_tracker.db import (
    Company,
    CompanyEnrichment,
    EnrichmentAuditLog,
    EnrichmentFieldEvidence,
)
from intern_tracker.http import OptionalPlaywrightAdapter
from intern_tracker.services import (
    CompanyEnrichmentService,
    run_full_validation_audit,
)
from intern_tracker.services.audit_diagnostics import (
    redact_sensitive_text,
    redact_sensitive_url,
)
from intern_tracker.services.seed_loader import load_companies_from_json


def test_sensitive_url_and_text_redaction() -> None:
    raw_url = "https://user:supersecret@example.com/careers?token=abc123&page=2&api_key=xyz"
    clean_url = redact_sensitive_url(raw_url)
    assert clean_url is not None
    assert "supersecret" not in clean_url
    assert "abc123" not in clean_url
    assert "xyz" not in clean_url
    assert "page=2" in clean_url

    raw_text = "Authorization: Bearer tok_12345; Cookie: session=secret_cookie"
    clean_text = redact_sensitive_text(raw_text)
    assert clean_text is not None
    assert "tok_12345" not in clean_text
    assert "secret_cookie" not in clean_text
    assert "[REDACTED]" in clean_text


@pytest.mark.anyio
async def test_validation_audit_captures_proposed_values_nulls_diagnostics_and_ats_distribution(
    session_factory,
    fast_settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(OptionalPlaywrightAdapter, "is_available", staticmethod(lambda: False))

    with session_factory() as session:
        load_companies_from_json(session, mode="insert-only")
        # Pre-populate one company with Greenhouse in DB so ats_provider is "Value unchanged"
        google = session.scalar(select(Company).where(Company.company_name == "Google"))
        assert google is not None
        google.careers_url = "https://www.google.com/careers"
        google.ats_provider = "Greenhouse"
        google.ats_identifier = "googleboard"
        google.job_source_type = "API"
        google_enr = session.scalar(
            select(CompanyEnrichment).where(CompanyEnrichment.company_id == google.company_id)
        )
        if google_enr is not None:
            google_enr.enrichment_status = "VERIFIED"
        else:
            session.add(
                CompanyEnrichment(
                    enrichment_id=uuid.uuid4(),
                    company_id=google.company_id,
                    enrichment_status="VERIFIED",
                )
            )
        session.commit()

        composio = session.scalar(select(Company).where(Company.company_name == "Composio"))
        portkey = session.scalar(select(Company).where(Company.company_name == "Portkey"))
        coinbase = session.scalar(select(Company).where(Company.company_name == "Coinbase"))
        appsmith = session.scalar(select(Company).where(Company.company_name == "Appsmith"))
        razorpay = session.scalar(select(Company).where(Company.company_name == "Razorpay"))
        atlassian = session.scalar(select(Company).where(Company.company_name == "Atlassian"))
        assert all([composio, portkey, coinbase, appsmith, razorpay, atlassian])
        target_ids = [
            google.company_id,
            composio.company_id,
            portkey.company_id,
            coinbase.company_id,
            appsmith.company_id,
            razorpay.company_id,
            atlassian.company_id,
        ]

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        # Google: already in DB -> fields_updated will skip ats_provider as Value unchanged,
        # yet ATS distribution must still count Greenhouse from proposed_values!
        if url == "https://www.google.com":
            return httpx.Response(200, text='<html><a href="/careers">Careers</a></html>')
        if url == "https://www.google.com/careers":
            return httpx.Response(
                200,
                text=(
                    '<html><head><title>Google Careers</title></head>'
                    '<body><iframe src="https://boards.greenhouse.io/embed/job_board?for=googleboard"></iframe></body></html>'
                ),
            )
        if url == "https://boards-api.greenhouse.io/v1/boards/googleboard/jobs?content=true":
            return httpx.Response(200, text=json.dumps({"jobs": []}))

        # Composio: Ashby + India intern + employee range + redirect
        if url == "https://composio.dev":
            return httpx.Response(302, headers={"Location": "https://composio.dev/home"})
        if url == "https://composio.dev/home":
            return httpx.Response(
                200,
                text='<html><a href="https://jobs.ashbyhq.com/composio">Careers</a></html>',
            )
        if url == "https://jobs.ashbyhq.com/composio":
            return httpx.Response(
                200,
                text="<html><title>Composio Jobs</title><body>Composio has 55 employees</body></html>",
            )
        if url == "https://api.ashbyhq.com/posting-api/job-board/composio":
            return httpx.Response(
                200,
                text=json.dumps(
                    {"jobs": [{"title": "AI Engineering Intern", "location": "Bengaluru, India"}]}
                ),
            )

        # Portkey: SSL failure -> Enrichment failed with ssl_failures recorded
        if url == "https://portkey.ai":
            raise httpx.ConnectError(
                "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed",
                request=request,
            )

        # Coinbase: CAPTCHA block -> Blocked/inaccessible
        if url == "https://www.coinbase.com":
            return httpx.Response(
                403,
                text="<html><title>Attention Required! | Cloudflare</title><div class='cf-turnstile'></div></html>",
            )

        # Appsmith: SPA shell without Playwright -> Unsupported (browser limitation)
        if url == "https://www.appsmith.com":
            return httpx.Response(200, text='<html><body><div id="__next"></div></body></html>')

        # Razorpay: Lever board with no interns -> Enrichment completed, null/Unknown for missing fields
        if url == "https://razorpay.com":
            return httpx.Response(200, text='<html><a href="https://jobs.lever.co/razorpay">Jobs</a></html>')
        if url == "https://jobs.lever.co/razorpay":
            return httpx.Response(200, text="<html><title>Razorpay Jobs</title><body>Razorpay</body></html>")
        if url == "https://api.lever.co/v0/postings/razorpay?mode=json":
            return httpx.Response(200, text=json.dumps([]))

        # Atlassian: 200 homepage with no careers links -> Manual review required, null proposed values
        if url == "https://www.atlassian.com":
            return httpx.Response(200, text="<html><title>Atlassian</title><body>Welcome</body></html>")

        return httpx.Response(404)

    res = await run_full_validation_audit(
        session_factory,
        settings=fast_settings,
        transport=httpx.MockTransport(handler),
        company_ids=target_ids,
        dry_run=True,
        output_dir=tmp_path,
        timestamp="20261210_120000",
    )

    json_path = Path(res["json_path"])
    txt_path = Path(res["txt_path"])
    assert json_path.name == "company_validation_full_20261210_120000.json"
    assert txt_path.name == "company_validation_full_20261210_120000.txt"
    assert json_path.exists() and txt_path.exists()

    report = json.loads(json_path.read_text(encoding="utf-8"))
    txt_content = txt_path.read_text(encoding="utf-8")

    # 1. All 241 registry companies represented even though only 7 were attempted
    assert len(report["companies"]) == 241
    by_name = {c["company_name"]: c for c in report["companies"]}

    # 2. Dry-run did not persist any changes; snapshots A and C are separate and identical
    assert report["dry_run"] is True
    assert report["dry_run_persisted"] is False
    assert report["persisted_db_unchanged"] is True
    sec_a = report["sections"]["A_persisted_database_snapshot_before"]
    sec_b = report["sections"]["B_current_dry_run_results"]
    sec_c = report["sections"]["C_persisted_database_snapshot_after"]
    sec_d = report["sections"]["D_current_run_proposed_field_update_counts"]
    sec_e = report["sections"]["E_current_run_status_counts"]
    assert sec_a == sec_c
    assert sec_a["stats"]["ats_identified"] == 1  # Only pre-seeded Google in DB
    assert sec_b["companies_attempted"] == 7
    assert sec_b["companies_not_attempted"] == 234
    assert sec_b["proposed_ats_identified"] == 3  # Google, Composio, Razorpay
    assert "DRY-RUN NOTICE" in txt_content

    # 3. All 6 coverage statuses represented
    cov_counts = sec_e["by_coverage_status"]
    assert cov_counts["Enrichment completed"] == 3
    assert cov_counts["Enrichment failed"] == 1
    assert cov_counts["Blocked/inaccessible"] == 1
    assert cov_counts["Unsupported"] == 1
    assert cov_counts["Manual review required"] == 1
    assert cov_counts["Not attempted"] == 234

    # 4. Actual proposed values + before/after diffs + evidence URLs & snippets
    comp_entry = by_name["Composio"]
    assert comp_entry["proposed_values"]["ats_provider"] == "Ashby"
    assert comp_entry["proposed_values"]["ats_identifier"] == "composio"
    assert comp_entry["proposed_values"]["job_source_type"] == "API"
    assert comp_entry["proposed_values"]["employee_range"] == "51–200"
    assert comp_entry["proposed_values"]["internship_eligible"] == "Yes"
    assert "Bengaluru" in comp_entry["proposed_values"]["india_locations"]
    assert comp_entry["evidence_count"] >= 5
    assert "https://api.ashbyhq.com/posting-api/job-board/composio" in comp_entry["evidence_urls"]
    assert any(
        u["field"] == "ats_provider" and u["before"] == "Unknown" and u["after"] == "Ashby"
        for u in comp_entry["fields_updated"]
    )
    assert comp_entry["diagnostics"]["redirects"]

    # 5. Null values remain null and Unknown remains Unknown
    atl_entry = by_name["Atlassian"]
    assert atl_entry["coverage_status"] == "Manual review required"
    assert atl_entry["proposed_values"]["careers_url"] is None
    assert atl_entry["proposed_values"]["ats_provider"] == "Unknown"
    assert atl_entry["proposed_values"]["ats_identifier"] is None

    # 6. SSL failure, CAPTCHA block, browser limitation captured cleanly
    assert by_name["Portkey"]["diagnostics"]["ssl_failures"]
    assert by_name["Coinbase"]["diagnostics"]["captcha_detections"]
    assert by_name["Appsmith"]["diagnostics"]["browser_limitations"]

    # 7. ATS distribution uses actual proposed_values (NOT fields_updated count)
    ats_dist = report["ats_distribution"]
    # Google had 0 ats_provider updates in fields_updated (skipped: Value unchanged),
    # yet MUST be counted under Greenhouse!
    assert ats_dist["identified_providers"]["Greenhouse"]["count"] == 1
    assert ats_dist["identified_providers"]["Greenhouse"]["companies"][0]["company_name"] == "Google"
    assert ats_dist["identified_providers"]["Ashby"]["count"] == 1
    assert ats_dist["identified_providers"]["Lever"]["count"] == 1
    assert ats_dist["unknown_provider"]["count"] == 4
    assert ats_dist["not_attempted"]["count"] == 234

    # 8. Connector candidate report buckets
    cands = report["connector_candidates"]
    assert [c["company_name"] for c in cands["greenhouse_candidates"]] == ["Google"]
    assert [c["company_name"] for c in cands["lever_candidates"]] == ["Razorpay"]
    assert [c["company_name"] for c in cands["ashby_candidates"]] == ["Composio"]
    assert len(cands["unknown_providers"]) == 4
    assert "does not confirm connector readiness" in cands["readiness_disclaimer"]

    # 9. DB remained completely untouched by dry-run
    with session_factory() as session:
        comp_row = session.get(Company, composio.company_id)
        assert comp_row is not None
        assert comp_row.careers_url is None
        assert comp_row.ats_provider == "Unknown"
        assert session.scalar(select(func.count()).select_from(EnrichmentFieldEvidence)) == 0
        assert session.scalar(select(func.count()).select_from(EnrichmentAuditLog)) == 0

    # Verify TXT contains actual proposed values and diagnostics
    assert "proposed_ats_provider    : Ashby (label=Ashby)" in txt_content
    assert "ats_provider: Unknown -> Ashby" in txt_content
    assert "NOT_ATTEMPTED" in txt_content
    assert "proposed_careers_url     : null" in txt_content


@pytest.mark.anyio
async def test_large_batch_241_companies_written_without_truncation(
    session_factory,
    fast_settings,
    tmp_path: Path,
) -> None:
    with session_factory() as session:
        load_companies_from_json(session, mode="insert-only")
        expected_names = [
            name
            for name in session.scalars(
                select(Company.company_name).order_by(Company.priority.asc(), Company.company_name.asc())
            ).all()
        ]
    assert len(expected_names) == 241

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html><title>Site</title><body>Company info</body></html>")

    res = await run_full_validation_audit(
        session_factory,
        settings=fast_settings,
        transport=httpx.MockTransport(handler),
        dry_run=True,
        output_dir=tmp_path,
        timestamp="20261210_130000",
    )

    json_data = json.loads(Path(res["json_path"]).read_text(encoding="utf-8"))
    txt_data = Path(res["txt_path"]).read_text(encoding="utf-8")

    assert len(json_data["companies"]) == 241
    assert json_data["sections"]["B_current_dry_run_results"]["companies_attempted"] == 241
    assert json_data["sections"]["B_current_dry_run_results"]["companies_not_attempted"] == 0
    assert f"[1/241] {expected_names[0]}" in txt_data
    assert f"[241/241] {expected_names[-1]}" in txt_data
    assert "END OF FULL REGISTRY VALIDATION AUDIT REPORT" in txt_data
    for name in expected_names:
        assert f"company_name             : {name}" in txt_data


def test_cli_validate_registry_dry_run_limit_zero_companies_preserves_full_registry(
    tmp_path: Path, capsys
) -> None:
    db_url = f"sqlite:///{(tmp_path / 'cli_val.db').as_posix()}"
    out_dir = tmp_path / "reports"

    assert cli_main(["init-db", "--database-url", db_url]) == 0
    capsys.readouterr()
    assert cli_main(["seed", "--database-url", db_url, "--mode", "insert-only"]) == 0
    capsys.readouterr()

    assert (
        cli_main(
            [
                "validate-registry",
                "--database-url",
                db_url,
                "--limit",
                "0",
                "--dry-run",
                "--output-dir",
                str(out_dir),
                "--timestamp",
                "20261210_140000",
            ]
        )
        == 0
    )
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["dry_run"] is True
    assert cli_out["dry_run_persisted"] is False
    assert cli_out["persisted_db_unchanged"] is True
    assert cli_out["total_registry_companies"] == 241
    assert cli_out["companies_attempted"] == 0
    assert cli_out["companies_not_attempted"] == 241
    assert (out_dir / "company_validation_full_20261210_140000.json").exists()
    assert (out_dir / "company_validation_full_20261210_140000.txt").exists()
