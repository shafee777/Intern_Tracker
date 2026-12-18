"""Checkpoint 3.1 audit tests: deduplication scoping, URL/fingerprint safety, experience, location, provenance, and DB CHECK compatibility."""

from __future__ import annotations

import re
import sqlite3
import uuid
from pathlib import Path

import pytest

from intern_tracker.normalization import (
    DeduplicationMethod,
    NormalizedEmploymentType,
    NormalizedExperienceLevel,
    ProvenanceSourceType,
    RawJobInput,
    RemoteEligibility,
    WorkplaceType,
    canonicalize_url,
    compute_content_hash,
    compute_deduplication_decision,
    map_role_confidence_to_db,
    normalize_experience_level,
    normalize_job,
    normalize_location,
)

CID_1 = uuid.UUID("77f19926-3322-5602-871d-febea455b335")
CID_2 = uuid.UUID("41c2aad3-404e-5b77-a4b0-e1617c7f2e1c")


# ---------------------------------------------------------------------------
# 1. External ID source identity & generic ID protection
# ---------------------------------------------------------------------------


def test_external_id_scoped_across_complete_source_identity() -> None:
    base_kwargs = dict(
        company_id=CID_1,
        source_provider="Greenhouse",
        connector_name="greenhouse_api",
        source_board_identifier="acme-eng",
        source_scope="default",
        external_job_id="12345",
        original_job_url="https://boards.greenhouse.io/acme-eng/jobs/12345",
        normalized_title="Software Engineer",
        formatted_location="Bengaluru, Karnataka, India",
        content_hash=compute_content_hash("Software Engineer", "Build APIs", "Bengaluru"),
    )
    d_base = compute_deduplication_decision(**base_kwargs)
    assert d_base.method == DeduplicationMethod.EXTERNAL_ID
    assert d_base.confidence == "HIGH"
    assert d_base.limitations == []

    # Different board identifier -> different key
    d_diff_board = compute_deduplication_decision(
        **{**base_kwargs, "source_board_identifier": "acme-ai"}
    )
    assert d_diff_board.deduplication_key != d_base.deduplication_key

    # Different connector -> different key
    d_diff_conn = compute_deduplication_decision(
        **{**base_kwargs, "connector_name": "generic_html"}
    )
    assert d_diff_conn.deduplication_key != d_base.deduplication_key

    # Different company -> different key
    d_diff_company = compute_deduplication_decision(**{**base_kwargs, "company_id": CID_2})
    assert d_diff_company.deduplication_key != d_base.deduplication_key

    # Different source scope -> different key
    d_diff_scope = compute_deduplication_decision(**{**base_kwargs, "source_scope": "apac"})
    assert d_diff_scope.deduplication_key != d_base.deduplication_key

    # Board vs scope token confusion prevented: (board="apac", scope="default") != (board=None, scope="apac")
    d_no_board_apac_scope = compute_deduplication_decision(
        **{**base_kwargs, "source_board_identifier": None, "source_scope": "apac"}
    )
    d_apac_board_default_scope = compute_deduplication_decision(
        **{**base_kwargs, "source_board_identifier": "apac", "source_scope": "default"}
    )
    assert d_no_board_apac_scope.deduplication_key != d_apac_board_default_scope.deduplication_key


def test_external_id_missing_identity_downgrades_confidence_and_rejects_generic_ids() -> None:
    content_h = compute_content_hash("Software Engineer", "Build APIs", "Bengaluru")

    # Missing provider -> LOW confidence + limitation
    d_no_prov = compute_deduplication_decision(
        company_id=CID_1,
        source_provider=None,
        connector_name="greenhouse_api",
        source_board_identifier="acme",
        source_scope="default",
        external_job_id="JOB-77",
        original_job_url=None,
        normalized_title="Software Engineer",
        formatted_location="Bengaluru",
        content_hash=content_h,
    )
    assert d_no_prov.method == DeduplicationMethod.EXTERNAL_ID
    assert d_no_prov.confidence == "LOW"
    assert any("source_provider" in lim for lim in d_no_prov.limitations)

    # Missing/unknown connector -> LOW confidence + limitation
    d_no_conn = compute_deduplication_decision(
        company_id=CID_1,
        source_provider="Greenhouse",
        connector_name="",
        source_board_identifier="acme",
        source_scope="default",
        external_job_id="JOB-77",
        original_job_url=None,
        normalized_title="Software Engineer",
        formatted_location="Bengaluru",
        content_hash=content_h,
    )
    assert d_no_conn.method == DeduplicationMethod.EXTERNAL_ID
    assert d_no_conn.confidence == "LOW"
    assert any("connector_name" in lim for lim in d_no_conn.limitations)

    # Missing board identifier -> MEDIUM confidence + limitation
    d_no_board = compute_deduplication_decision(
        company_id=CID_1,
        source_provider="Lever",
        connector_name="lever_api",
        source_board_identifier=None,
        source_scope="default",
        external_job_id="JOB-77",
        original_job_url=None,
        normalized_title="Software Engineer",
        formatted_location="Bengaluru",
        content_hash=content_h,
    )
    assert d_no_board.method == DeduplicationMethod.EXTERNAL_ID
    assert d_no_board.confidence == "MEDIUM"
    assert any("source_board_identifier" in lim for lim in d_no_board.limitations)

    # Generic/fabricated IDs ('0', 'unknown', 'N/A') must NEVER merge via EXTERNAL_ID
    for bogus_id in ("0", "unknown", "N/A", "null", "none"):
        d_bogus = compute_deduplication_decision(
            company_id=CID_1,
            source_provider="Greenhouse",
            connector_name="greenhouse_api",
            source_board_identifier="acme",
            source_scope="default",
            external_job_id=bogus_id,
            original_job_url="https://boards.greenhouse.io/acme/jobs",
            normalized_title="Software Engineer",
            formatted_location="Bengaluru",
            content_hash=content_h,
        )
        assert d_bogus.method == DeduplicationMethod.FALLBACK_FINGERPRINT
        assert any("Ignored generic" in lim for lim in d_bogus.limitations)


# ---------------------------------------------------------------------------
# 2. Canonical URL safety
# ---------------------------------------------------------------------------


def test_canonical_url_safety_positive_and_negative() -> None:
    # Strips UTM and tracker noise, preserves requisition/job IDs, collapses slashes, deterministic
    u1 = canonicalize_url(
        "HTTPS://Careers.Example.com//jobs//view/?utm_source=linkedin&utm_custom=foo&reqId=REQ-88&gh_jid=44&trk=email"
    )
    u2 = canonicalize_url("https://careers.example.com/jobs/view?gh_jid=44&reqId=REQ-88")
    assert u1 == u2 == "https://careers.example.com/jobs/view?gh_jid=44&reqId=REQ-88"

    # Different requisition query IDs must NOT collapse
    u_other = canonicalize_url("https://careers.example.com/jobs/view?gh_jid=45&reqId=REQ-89")
    assert u_other != u1

    # Invalid URLs rejected
    assert canonicalize_url("not-a-url") is None
    assert canonicalize_url("ftp://example.com/jobs/1") is None
    assert canonicalize_url("   ") is None

    # Generic careers / listing pages must NOT use CANONICAL_URL dedup
    generic_urls = [
        "https://example.com/careers",
        "https://example.com/jobs/",
        "https://example.com/en-us/careers",
        "https://example.com/en-in/careers/",
        "https://example.com/us/en/jobs",
        "https://example.com/careers/all-jobs",
        "https://example.com/open-roles",
        "https://example.com/openings",
        "https://example.com/positions",
        "https://example.com/careers?page=2&sort=asc",
    ]
    ch = compute_content_hash("Backend Intern", "Work on Python APIs", "Chennai")
    for url in generic_urls:
        dec = compute_deduplication_decision(
            company_id=CID_1,
            source_provider="Other",
            connector_name="generic_html",
            source_board_identifier=None,
            source_scope="default",
            external_job_id=None,
            original_job_url=url,
            normalized_title="Backend Intern",
            formatted_location="Chennai",
            content_hash=ch,
        )
        assert dec.method == DeduplicationMethod.FALLBACK_FINGERPRINT, f"URL falsely accepted: {url}"

    # Generic /jobs path WITH a specific job query ID IS valid
    dec_query = compute_deduplication_decision(
        company_id=CID_1,
        source_provider="Greenhouse",
        connector_name="generic_html",
        source_board_identifier="acme",
        source_scope="default",
        external_job_id=None,
        original_job_url="https://boards.greenhouse.io/acme/jobs?gh_jid=999",
        normalized_title="Backend Intern",
        formatted_location="Chennai",
        content_hash=ch,
    )
    assert dec_query.method == DeduplicationMethod.CANONICAL_URL


# ---------------------------------------------------------------------------
# 3. Fingerprint safety
# ---------------------------------------------------------------------------


def test_fallback_fingerprint_safety_and_low_information_guard() -> None:
    base = dict(
        company_id=CID_1,
        source_provider="Other",
        connector_name="generic_html",
        source_board_identifier="main",
        source_scope="india",
        external_job_id=None,
        original_job_url="https://example.com/careers",
        normalized_title="Software Engineer",
        formatted_location="Chennai, Tamil Nadu, India",
        content_hash=compute_content_hash("Software Engineer", "Build backend services", "Chennai"),
    )
    d1 = compute_deduplication_decision(**base)
    d1_repeat = compute_deduplication_decision(**base)
    assert d1.method == DeduplicationMethod.FALLBACK_FINGERPRINT
    assert d1.deduplication_key == d1_repeat.deduplication_key

    # Different company, location, provider, connector, board, scope, or edited content -> all distinct
    assert compute_deduplication_decision(**{**base, "company_id": CID_2}).deduplication_key != d1.deduplication_key
    assert compute_deduplication_decision(**{**base, "formatted_location": "Bengaluru, Karnataka, India"}).deduplication_key != d1.deduplication_key
    assert compute_deduplication_decision(**{**base, "source_provider": "Unknown"}).deduplication_key != d1.deduplication_key
    assert compute_deduplication_decision(**{**base, "connector_name": "playwright_html"}).deduplication_key != d1.deduplication_key
    assert compute_deduplication_decision(**{**base, "source_board_identifier": "secondary"}).deduplication_key != d1.deduplication_key
    assert compute_deduplication_decision(**{**base, "source_scope": "global"}).deduplication_key != d1.deduplication_key
    assert (
        compute_deduplication_decision(
            **{
                **base,
                "content_hash": compute_content_hash(
                    "Software Engineer", "Edited description for ML team", "Chennai"
                ),
            }
        ).deduplication_key
        != d1.deduplication_key
    )

    # Low-information empty posting gets explicit low-information limitation
    empty_dec = compute_deduplication_decision(
        company_id=CID_1,
        source_provider=None,
        connector_name="generic_html",
        source_board_identifier=None,
        source_scope="default",
        external_job_id=None,
        original_job_url=None,
        normalized_title="",
        formatted_location=None,
        content_hash=compute_content_hash("", "", None),
    )
    assert empty_dec.method == DeduplicationMethod.FALLBACK_FINGERPRINT
    assert empty_dec.confidence == "LOW"
    assert any("Low-information posting" in lim for lim in empty_dec.limitations)


# ---------------------------------------------------------------------------
# 4. Experience extraction audit
# ---------------------------------------------------------------------------


def test_experience_extraction_comprehensive_cases_and_conflicts() -> None:
    cases = [
        ("0 years of industry experience required.", NormalizedExperienceLevel.ENTRY_LEVEL, 0.0, None),
        ("0–1 years of backend development experience.", NormalizedExperienceLevel.ENTRY_LEVEL, 0.0, 1.0),
        ("1–2 years experience building APIs.", NormalizedExperienceLevel.ENTRY_LEVEL, 1.0, 2.0),
        ("2–3 years experience in Python.", NormalizedExperienceLevel.MID_LEVEL, 2.0, 3.0),
        ("3+ years experience in distributed systems.", NormalizedExperienceLevel.MID_LEVEL, 3.0, None),
        ("5+ years of production engineering.", NormalizedExperienceLevel.SENIOR, 5.0, None),
        ("Minimum of three years building services.", NormalizedExperienceLevel.MID_LEVEL, 3.0, None),
        ("At least two years in software testing.", NormalizedExperienceLevel.MID_LEVEL, 2.0, None),
        ("No experience required to apply.", NormalizedExperienceLevel.FRESHER, None, None),
        ("Experience preferred in cloud environments.", NormalizedExperienceLevel.UNKNOWN, None, None),
        ("Fresh graduates welcome for this cohort.", NormalizedExperienceLevel.FRESHER, None, None),
        ("Join our 2026/2027 Graduate programme.", NormalizedExperienceLevel.GRADUATE, None, None),
    ]
    for desc, exp_lvl, exp_min, exp_max in cases:
        lvl, mn, mx, prov = normalize_experience_level("Software Engineer", desc)
        assert lvl == exp_lvl, f"Failed for {desc!r}: got {lvl}"
        assert mn == exp_min, f"Min years mismatch for {desc!r}: got {mn}"
        assert mx == exp_max, f"Max years mismatch for {desc!r}: got {mx}"
        # Bounds never contradict level
        if mn is not None and mn >= 5.0:
            assert lvl == NormalizedExperienceLevel.SENIOR
        if mn is not None and mn >= 2.0 and mn < 5.0:
            assert lvl == NormalizedExperienceLevel.MID_LEVEL
        if prov.source_type == ProvenanceSourceType.EXPLICIT:
            assert prov.evidence

    # Conflicting experience statements -> conservative UNKNOWN without contradicting bounds
    conflicts = [
        "Candidates should have 0–1 years experience. Must hold 5+ years of production leadership.",
        "Fresh graduates welcome! Requires 3+ years of commercial backend engineering.",
        "Senior Engineer role with No experience required.",
    ]
    for c_desc in conflicts:
        lvl, mn, mx, prov = normalize_experience_level("Software Engineer", c_desc)
        assert lvl == NormalizedExperienceLevel.UNKNOWN, f"Conflict not caught: {c_desc!r}"
        assert mn is None and mx is None
        assert prov.source_type == ProvenanceSourceType.UNKNOWN
        assert "Conflicting" in prov.reason


# ---------------------------------------------------------------------------
# 5. Location and remote eligibility audit
# ---------------------------------------------------------------------------


def test_location_and_remote_eligibility_audit_cases() -> None:
    l_remote, p_remote = normalize_location("Remote")
    assert l_remote.workplace_type == WorkplaceType.REMOTE
    assert l_remote.remote_eligibility == RemoteEligibility.UNKNOWN
    assert p_remote["remote_eligibility"].source_type == ProvenanceSourceType.UNKNOWN

    l_rem_in, _ = normalize_location("Remote - India")
    assert l_rem_in.workplace_type == WorkplaceType.REMOTE
    assert l_rem_in.remote_eligibility == RemoteEligibility.INDIA
    assert l_rem_in.country == "India"

    l_rem_us, _ = normalize_location("Remote - US only")
    assert l_rem_us.workplace_type == WorkplaceType.REMOTE
    assert l_rem_us.remote_eligibility == RemoteEligibility.COUNTRY_RESTRICTED
    assert l_rem_us.country == "United States"

    l_rem_ww, _ = normalize_location("Remote - Worldwide")
    assert l_rem_ww.workplace_type == WorkplaceType.REMOTE
    assert l_rem_ww.remote_eligibility == RemoteEligibility.WORLDWIDE

    l_hyb, _ = normalize_location("Hybrid, Bengaluru")
    assert l_hyb.workplace_type == WorkplaceType.HYBRID
    assert l_hyb.city == "Bengaluru"
    assert l_hyb.remote_eligibility == RemoteEligibility.UNKNOWN

    l_onsite, _ = normalize_location("On-site, Chennai")
    assert l_onsite.workplace_type == WorkplaceType.ONSITE
    assert l_onsite.city == "Chennai"
    assert l_onsite.remote_eligibility == RemoteEligibility.UNKNOWN

    l_blr, _ = normalize_location("Bengaluru, India")
    assert l_blr.city == "Bengaluru"
    assert l_blr.state_region == "Karnataka"
    assert l_blr.country == "India"

    l_chn, _ = normalize_location("Chennai")
    assert l_chn.city == "Chennai"
    assert l_chn.state_region == "Tamil Nadu"
    assert l_chn.country == "India"

    # Multiple office locations preserved cleanly
    l_multi, _ = normalize_location("Bengaluru, Chennai")
    assert l_multi.city == "Bengaluru, Chennai"
    assert l_multi.country == "India"

    # Missing location
    l_miss, _ = normalize_location(None)
    assert l_miss.city is None
    assert l_miss.country is None
    assert l_miss.workplace_type == WorkplaceType.UNKNOWN
    assert l_miss.remote_eligibility == RemoteEligibility.UNKNOWN

    # Ambiguous city names must NOT fabricate a country
    for amb_city in ("London", "Cambridge", "Portland", "Melbourne", "Salem"):
        l_amb, _ = normalize_location(amb_city)
        assert l_amb.country is None, f"Fabricated country for ambiguous city {amb_city!r}: {l_amb.country}"
        assert l_amb.remote_eligibility == RemoteEligibility.UNKNOWN


# ---------------------------------------------------------------------------
# 6. Provenance completeness
# ---------------------------------------------------------------------------


def test_provenance_completeness_and_original_preservation() -> None:
    expected_keys = {
        "normalized_title",
        "role_classification",
        "employment_type",
        "experience_level",
        "experience_years",
        "canonical_url",
        "location",
        "workplace_type",
        "remote_eligibility",
    }

    job_rich = normalize_job(
        RawJobInput(
            company_id=CID_1,
            source_provider="Greenhouse",
            connector_name="greenhouse_api",
            source_board_identifier="acme",
            external_job_id="900",
            original_title="  Backend Engineering Intern  ",
            original_description="<p>6-month internship, 0–1 years experience. Build REST API services.</p>",
            original_location="Remote - India",
            employment_type_raw="Internship",
            original_job_url="https://boards.greenhouse.io/acme/jobs/900?utm_source=x",
        )
    )
    job_sparse = normalize_job(
        RawJobInput(
            company_id=CID_1,
            source_provider=None,
            connector_name="generic_html",
            original_title="Specialist",
            original_description=None,
            original_location=None,
            original_job_url=None,
        )
    )

    for job in (job_rich, job_sparse):
        assert expected_keys.issubset(job.field_provenance.keys())
        for field_name, prov in job.field_provenance.items():
            assert prov.reason and prov.reason.strip(), f"Empty reason for {field_name}"
            if prov.source_type == ProvenanceSourceType.EXPLICIT:
                assert prov.evidence is not None and str(prov.evidence).strip() != "", (
                    f"EXPLICIT provenance missing evidence on {field_name}"
                )

    assert job_rich.original_title == "  Backend Engineering Intern  "
    assert job_rich.normalized_location.original_location == "Remote - India"
    assert job_rich.original_job_url == "https://boards.greenhouse.io/acme/jobs/900?utm_source=x"


# ---------------------------------------------------------------------------
# 7. Database CHECK constraint compatibility & DB non-mutation check
# ---------------------------------------------------------------------------


def _extract_sql_check_set(sql_text: str, col_name: str) -> set[str]:
    pattern = re.compile(
        rf"{re.escape(col_name)}\s+VARCHAR\(\d+\).*?CHECK\s*\(\s*{re.escape(col_name)}\s+IN\s*\((.*?)\)\s*\)",
        re.S | re.I,
    )
    match = pattern.search(sql_text)
    assert match is not None, f"Could not find CHECK constraint for {col_name}"
    return set(re.findall(r"'([^']+)'", match.group(1)))


def test_db_enum_mappings_match_checkpoint1_check_constraints() -> None:
    sql_text = Path("data/jobs_schema.sql").read_text(encoding="utf-8")

    allowed_workplace = _extract_sql_check_set(sql_text, "workplace_type")
    allowed_remote = _extract_sql_check_set(sql_text, "remote_eligibility")
    allowed_emp = _extract_sql_check_set(sql_text, "employment_type")
    allowed_exp = _extract_sql_check_set(sql_text, "experience_level")
    allowed_role_conf = _extract_sql_check_set(sql_text, "role_classification_confidence")

    for wp in WorkplaceType:
        assert wp.to_db_value() in allowed_workplace
    for re_val in RemoteEligibility:
        assert re_val.to_db_value() in allowed_remote
    for emp in NormalizedEmploymentType:
        assert emp.value in allowed_emp
    for exp in NormalizedExperienceLevel:
        assert exp.value in allowed_exp
    for conf in ("HIGH", "MEDIUM", "LOW", "UNKNOWN", "anything_unexpected"):
        assert map_role_confidence_to_db(conf) in allowed_role_conf

    sample_job = normalize_job(
        RawJobInput(
            company_id=CID_1,
            source_provider="Lever",
            connector_name="lever_api",
            original_title="Software Engineering Intern",
            original_location="Remote - India",
        )
    )
    assert sample_job.db_workplace_type in allowed_workplace
    assert sample_job.db_remote_eligibility in allowed_remote
    assert sample_job.db_role_classification_confidence in allowed_role_conf


def _read_db_snapshot(db_path: Path) -> tuple[int, int, int, int, str]:
    st = db_path.stat()
    conn = sqlite3.connect(str(db_path))
    try:
        companies_count = conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0]
        jobs_count = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        return st.st_mtime_ns, st.st_size, companies_count, jobs_count, integrity
    finally:
        conn.close()


_BASELINE_DB_PATH = Path("data/intern_tracker.db")
_BASELINE_SNAPSHOT = _read_db_snapshot(_BASELINE_DB_PATH) if _BASELINE_DB_PATH.exists() else None


def test_existing_sqlite_database_untouched() -> None:
    if _BASELINE_DB_PATH.exists():
        assert _BASELINE_SNAPSHOT is not None
        current = _read_db_snapshot(_BASELINE_DB_PATH)
        assert current == _BASELINE_SNAPSHOT
        assert current[2] > 0
        assert current[4] == "ok"
