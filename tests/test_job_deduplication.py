"""Unit tests for conservative job deduplication keys and edge cases."""

from __future__ import annotations

import uuid

from intern_tracker.normalization import (
    DeduplicationMethod,
    RawJobInput,
    canonicalize_url,
    normalize_job,
)

CID_A = uuid.UUID("77f19926-3322-5602-871d-febea455b335")
CID_B = uuid.UUID("41c2aad3-404e-5b77-a4b0-e1617c7f2e1c")


def test_external_id_dedup_and_cross_company_isolation() -> None:
    j1 = normalize_job(
        RawJobInput(
            company_id=CID_A,
            source_provider="Greenhouse",
            connector_name="greenhouse_api",
            source_board_identifier="acme",
            external_job_id="JOB-9001",
            original_title="Software Engineering Intern",
            original_location="Bengaluru, India",
            original_description="Original description.",
            original_job_url="https://boards.greenhouse.io/acme/jobs/9001?utm_source=linkedin",
        )
    )
    # Same external ID with updated description & different tracking params -> SAME key
    j1_updated = normalize_job(
        RawJobInput(
            company_id=CID_A,
            source_provider="Greenhouse",
            connector_name="greenhouse_api",
            source_board_identifier="acme",
            external_job_id="JOB-9001",
            original_title="Software Engineering Intern",
            original_location="Bengaluru, India",
            original_description="Updated description with Python and FastAPI.",
            original_job_url="https://boards.greenhouse.io/acme/jobs/9001?gh_src=referral",
        )
    )
    assert j1.deduplication_decision.method == DeduplicationMethod.EXTERNAL_ID
    assert j1.deduplication_key == j1_updated.deduplication_key
    assert j1.content_hash != j1_updated.content_hash

    # Different company with identical title/location/external ID -> DIFFERENT key
    j_other_company = normalize_job(
        RawJobInput(
            company_id=CID_B,
            source_provider="Greenhouse",
            connector_name="greenhouse_api",
            source_board_identifier="acme",
            external_job_id="JOB-9001",
            original_title="Software Engineering Intern",
            original_location="Bengaluru, India",
        )
    )
    assert j1.deduplication_key != j_other_company.deduplication_key


def test_canonical_url_dedup_and_tracking_param_stripping() -> None:
    u1 = canonicalize_url("HTTPS://Example.com/careers/role-42/?utm_source=x&gh_jid=99&ref=abc")
    u2 = canonicalize_url("https://example.com/careers/role-42?gh_jid=99")
    assert u1 == u2 == "https://example.com/careers/role-42?gh_jid=99"

    j1 = normalize_job(
        RawJobInput(
            company_id=CID_A,
            source_provider="Other",
            connector_name="generic_html",
            external_job_id=None,
            original_title="Backend Engineer",
            original_location="Chennai",
            original_job_url="https://example.com/careers/backend-eng/?utm_campaign=fall",
        )
    )
    j2 = normalize_job(
        RawJobInput(
            company_id=CID_A,
            source_provider="Other",
            connector_name="generic_html",
            external_job_id=None,
            original_title="Backend Engineer",
            original_location="Chennai",
            original_job_url="https://example.com/careers/backend-eng?source=indeed",
        )
    )
    assert j1.deduplication_decision.method == DeduplicationMethod.CANONICAL_URL
    assert j1.deduplication_key == j2.deduplication_key


def test_fallback_fingerprint_does_not_merge_distinct_locations_or_requisitions() -> None:
    # Generic /careers landing URL must NOT collapse distinct jobs into one canonical URL key
    j_blr = normalize_job(
        RawJobInput(
            company_id=CID_A,
            source_provider=None,
            connector_name="generic_html",
            source_scope="example.com/careers",
            external_job_id=None,
            original_title="Software Engineer",
            original_location="Bengaluru",
            original_description="Build backend APIs for payments team.",
            original_job_url="https://example.com/careers",
        )
    )
    j_chn = normalize_job(
        RawJobInput(
            company_id=CID_A,
            source_provider=None,
            connector_name="generic_html",
            source_scope="example.com/careers",
            external_job_id=None,
            original_title="Software Engineer",
            original_location="Chennai",
            original_description="Build backend APIs for payments team.",
            original_job_url="https://example.com/careers",
        )
    )
    j_diff_req = normalize_job(
        RawJobInput(
            company_id=CID_A,
            source_provider=None,
            connector_name="generic_html",
            source_scope="example.com/careers",
            external_job_id=None,
            original_title="Software Engineer",
            original_location="Bengaluru",
            original_description="Build React frontend dashboards for analytics.",
            original_job_url="https://example.com/careers",
        )
    )
    assert j_blr.deduplication_decision.method == DeduplicationMethod.FALLBACK_FINGERPRINT
    assert j_blr.source_provider == "Unknown"
    assert len(j_blr.deduplication_decision.limitations) >= 1
    assert j_blr.deduplication_key != j_chn.deduplication_key
    assert j_blr.deduplication_key != j_diff_req.deduplication_key
