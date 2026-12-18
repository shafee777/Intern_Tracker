"""Unit tests for Phase 3 Checkpoint 3 job normalization, provenance, and boundary rules."""

from __future__ import annotations

import ast
import uuid
from pathlib import Path

from intern_tracker.normalization import (
    NormalizedEmploymentType,
    NormalizedExperienceLevel,
    ProvenanceSourceType,
    RawJobInput,
    RemoteEligibility,
    WorkplaceType,
    normalize_employment_type,
    normalize_experience_level,
    normalize_job,
    normalize_location,
    normalize_title,
)

CID = uuid.UUID("77f19926-3322-5602-871d-febea455b335")


def test_title_normalization_and_original_preservation() -> None:
    raw = "  Software   Engineering   Intern!!  "
    norm, prov = normalize_title(raw)
    assert norm == "Software Engineering Intern"
    assert prov.source_type == ProvenanceSourceType.INFERRED
    assert prov.evidence == raw

    job = normalize_job(
        RawJobInput(
            company_id=CID,
            source_provider="Greenhouse",
            connector_name="greenhouse_api",
            external_job_id="123",
            original_title=raw,
            original_description="<p>Build <b>REST API</b> services and write code.</p>",
            raw_payload={"id": "123", "title": raw, "custom": {"nested": True}},
        )
    )
    assert job.original_title == raw
    assert job.normalized_title == "Software Engineering Intern"
    assert job.original_description == "<p>Build <b>REST API</b> services and write code.</p>"
    assert job.description_text == "Build REST API services and write code."
    assert job.raw_payload == {"id": "123", "title": raw, "custom": {"nested": True}}


def test_employment_type_strict_extraction_rules() -> None:
    t1, p1 = normalize_employment_type("Software Engineering Intern", "Join for a 6-month internship.")
    assert t1 == NormalizedEmploymentType.INTERNSHIP
    assert p1.source_type == ProvenanceSourceType.EXPLICIT

    t2, p2 = normalize_employment_type("Full-time Software Engineer", "Work on backend systems.")
    assert t2 == NormalizedEmploymentType.FULL_TIME
    assert p2.source_type == ProvenanceSourceType.EXPLICIT

    # Must NOT infer FULL_TIME merely because role is not an internship
    t3, p3 = normalize_employment_type("Graduate Software Engineer", "Build distributed systems.")
    assert t3 == NormalizedEmploymentType.UNKNOWN
    assert p3.source_type == ProvenanceSourceType.UNKNOWN

    t4, p4 = normalize_employment_type("Software Engineer", "6-month internship in Bengaluru.")
    assert t4 == NormalizedEmploymentType.INTERNSHIP
    assert p4.source_type == ProvenanceSourceType.EXPLICIT

    t5, _ = normalize_employment_type("Graduate Trainee", "Rotational engineering program.")
    assert t5 == NormalizedEmploymentType.UNKNOWN

    t6, p6 = normalize_employment_type("Backend Developer", "Build APIs.", raw_employment_type="Contract")
    assert t6 == NormalizedEmploymentType.CONTRACT
    assert p6.source_type == ProvenanceSourceType.EXPLICIT


def test_experience_level_extraction_rules() -> None:
    e1, _, _, p1 = normalize_experience_level("Software Engineer", "New Graduate / University Graduate program.")
    assert e1 == NormalizedExperienceLevel.GRADUATE
    assert p1.source_type == ProvenanceSourceType.EXPLICIT

    e2, _, _, p2 = normalize_experience_level("Junior Developer", "Fresh graduates welcome to apply.")
    assert e2 == NormalizedExperienceLevel.FRESHER
    assert p2.source_type == ProvenanceSourceType.EXPLICIT

    e3, min3, max3, p3 = normalize_experience_level("Backend Engineer", "0–1 years of experience in Python.")
    assert e3 == NormalizedExperienceLevel.ENTRY_LEVEL
    assert min3 == 0.0 and max3 == 1.0
    assert p3.source_type == ProvenanceSourceType.INFERRED

    e4, min4, _, p4 = normalize_experience_level("Software Engineer", "3+ years required in Go or Java.")
    assert e4 == NormalizedExperienceLevel.MID_LEVEL
    assert min4 == 3.0
    assert p4.source_type == ProvenanceSourceType.INFERRED

    e5, min5, _, _ = normalize_experience_level("Platform Engineer", "5+ years of infrastructure experience.")
    assert e5 == NormalizedExperienceLevel.SENIOR
    assert min5 == 5.0

    e6, min6, max6, p6 = normalize_experience_level("Software Engineer", "Build reliable cloud APIs.")
    assert e6 == NormalizedExperienceLevel.UNKNOWN
    assert min6 is None and max6 is None
    assert p6.source_type == ProvenanceSourceType.UNKNOWN


def test_location_and_remote_vs_remote_india_distinctions() -> None:
    # Aliases + state/country
    loc1, prov1 = normalize_location("Bangalore, India")
    assert loc1.city == "Bengaluru"
    assert loc1.state_region == "Karnataka"
    assert loc1.country == "India"
    assert loc1.workplace_type == WorkplaceType.UNKNOWN
    assert loc1.remote_eligibility == RemoteEligibility.UNKNOWN
    assert prov1["workplace_type"].source_type == ProvenanceSourceType.UNKNOWN

    loc_ggn, _ = normalize_location("Gurgaon")
    assert loc_ggn.city == "Gurugram"
    assert loc_ggn.country == "India"

    # Hybrid is NOT fully remote
    loc_hyb, _ = normalize_location("Hybrid, Bengaluru")
    assert loc_hyb.city == "Bengaluru"
    assert loc_hyb.workplace_type == WorkplaceType.HYBRID
    assert loc_hyb.remote_eligibility == RemoteEligibility.UNKNOWN

    # Generic Remote does NOT mean Remote-India
    loc_rem, prov_rem = normalize_location("Remote")
    assert loc_rem.workplace_type == WorkplaceType.REMOTE
    assert loc_rem.remote_eligibility == RemoteEligibility.UNKNOWN
    assert prov_rem["remote_eligibility"].source_type == ProvenanceSourceType.UNKNOWN

    # Explicit Remote - India
    loc_in, prov_in = normalize_location("Remote - India")
    assert loc_in.workplace_type == WorkplaceType.REMOTE
    assert loc_in.remote_eligibility == RemoteEligibility.INDIA
    assert loc_in.country == "India"
    assert loc_in.db_workplace_type == "REMOTE"
    assert loc_in.db_remote_eligibility == "REMOTE_INDIA"
    assert prov_in["remote_eligibility"].source_type == ProvenanceSourceType.EXPLICIT

    # Remote - US only must NOT be treated as India-eligible
    loc_us, _ = normalize_location("Remote - US only")
    assert loc_us.workplace_type == WorkplaceType.REMOTE
    assert loc_us.remote_eligibility == RemoteEligibility.COUNTRY_RESTRICTED
    assert loc_us.country == "United States"
    assert loc_us.db_remote_eligibility == "REMOTE_RESTRICTED_OTHER"

    # Remote - Worldwide
    loc_ww, _ = normalize_location("Remote - Worldwide")
    assert loc_ww.workplace_type == WorkplaceType.REMOTE
    assert loc_ww.remote_eligibility == RemoteEligibility.WORLDWIDE

    # Missing location stays UNKNOWN
    loc_none, _ = normalize_location(None)
    assert loc_none.city is None
    assert loc_none.country is None
    assert loc_none.workplace_type == WorkplaceType.UNKNOWN
    assert loc_none.remote_eligibility == RemoteEligibility.UNKNOWN

    # Additional international countries like Malaysia are extracted
    loc_my, _ = normalize_location("Malaysia")
    assert loc_my.country == "Malaysia"


def test_missing_malformed_fields_and_determinism() -> None:
    raw = RawJobInput(
        company_id=CID,
        source_provider=None,
        connector_name="generic_html",
        original_title="   ",
        original_description=None,
        original_location="",
        published_at="not-a-valid-date",
        original_job_url="not-a-url",
    )
    first = normalize_job(raw)
    assert first.source_provider == "Unknown"
    assert first.canonical_url is None
    assert first.published_at is None
    assert any("original_title" in w for w in first.normalization_warnings)
    assert any("published_at" in w for w in first.normalization_warnings)
    assert first.field_provenance["normalized_title"].source_type == ProvenanceSourceType.UNKNOWN

    # Repeated normalization is strictly deterministic
    for _ in range(10):
        assert normalize_job(raw) == first


def test_phase41_employment_and_experience_remediations() -> None:
    # Prior/excluded internship experience on a New Grad posting must NOT set INTERNSHIP
    new_grad_desc = (
        "Minimum requirements: A Bachelor's degree in computer science. "
        "New grad candidates should have no more than 18 months of professional experience "
        "(excluding internship experience). Experience from previous internships welcome."
    )
    emp_ng, _ = normalize_employment_type("Software Engineer, New Grad", new_grad_desc)
    assert emp_ng == NormalizedEmploymentType.UNKNOWN
    exp_ng, _, _, _ = normalize_experience_level("Software Engineer, New Grad", new_grad_desc)
    assert exp_ng == NormalizedExperienceLevel.GRADUATE

    # 'X plus years' (MongoDB TSE)
    lvl_plus, mn_plus, _, _ = normalize_experience_level(
        "Technical Services Engineer",
        "Our ideal TSE candidate should also have 6 plus years of experience.",
    )
    assert lvl_plus == NormalizedExperienceLevel.SENIOR
    assert mn_plus == 6.0

    # 'between X and Y years'
    lvl_btw, mn_btw, mx_btw, _ = normalize_experience_level(
        "Backend Engineer",
        "Candidates must have between 2 and 4 years of relevant work experience.",
    )
    assert lvl_btw == NormalizedExperienceLevel.MID_LEVEL
    assert mn_btw == 2.0 and mx_btw == 4.0

    # Company track record boilerplate must not conflict with mandatory minimum years
    lvl_tower, mn_tower, _, _ = normalize_experience_level(
        "Quantitative Developer",
        "We have a 25+ year track record of innovation. Minimum of 2 years of software development experience preferably in C++.",
    )
    assert lvl_tower == NormalizedExperienceLevel.MID_LEVEL
    assert mn_tower == 2.0

    # Qualitative extensive industry experience (Databricks Evergreen)
    lvl_ext, _, _, _ = normalize_experience_level(
        "Evergreen - AI Engineer, AI FDE",
        "Extensive years of hands-on industry data science experience leveraging PyTorch.",
    )
    assert lvl_ext == NormalizedExperienceLevel.SENIOR

    # Preferred-only experience must NOT become mandatory seniority
    lvl_pref, mn_pref, _, _ = normalize_experience_level(
        "Software Engineer",
        "Preferred: 5+ years of cloud infrastructure experience.",
    )
    assert lvl_pref == NormalizedExperienceLevel.UNKNOWN
    assert mn_pref is None


def test_phase43_yoe_negation_and_boilerplate_guards() -> None:
    # Workstream A: parenthesized YOE / yrs / minimum / at least formats
    cases = [
        ("Software Engineer - Backend (5-7) YOE, Core", "Build APIs.", NormalizedExperienceLevel.SENIOR, 5.0, 7.0),
        ("Backend Engineer", "(2 to 4 Years) in Python.", NormalizedExperienceLevel.MID_LEVEL, 2.0, 4.0),
        ("Cloud Engineer", "5+ YOE in Kubernetes.", NormalizedExperienceLevel.SENIOR, 5.0, None),
        ("AI Engineer", "Minimum 2 years of ML production experience.", NormalizedExperienceLevel.MID_LEVEL, 2.0, None),
        ("Platform Engineer", "At least 4 years building cloud systems.", NormalizedExperienceLevel.MID_LEVEL, 4.0, None),
        ("Data Engineer", "2–5 years of relevant experience in SQL.", NormalizedExperienceLevel.MID_LEVEL, 2.0, 5.0),
        ("SRE", "3+ yrs managing AWS deployments.", NormalizedExperienceLevel.MID_LEVEL, 3.0, None),
    ]
    for title, desc, expected_lvl, exp_min, exp_max in cases:
        lvl, mn, mx, _ = normalize_experience_level(title, desc)
        assert lvl == expected_lvl, f"Failed for {title} / {desc}"
        assert mn == exp_min
        assert mx == exp_max

    # Boilerplate guards: founding date, graduation year, degree duration, collaboration with seniors
    lvl_guard, mn_guard, _, _ = normalize_experience_level(
        "Software Engineering Intern",
        (
            "Founded in 2018. Pursuing a 4-year bachelor's degree, Class of 2026. "
            "Work closely with senior engineers on Python services."
        ),
    )
    assert lvl_guard == NormalizedExperienceLevel.INTERNSHIP
    assert mn_guard is None

    # Workstream B: delimiter-tolerant seniority and Junior Architect preservation
    lvl_bosch, _, _, _ = normalize_experience_level("IN_RBIC_Senior Engineer_FLM_ChkP", "Embedded C.")
    assert lvl_bosch == NormalizedExperienceLevel.SENIOR

    lvl_jr_arch, _, _, _ = normalize_experience_level(
        "Junior Architect", "Entry-level architecture assistant role with Python."
    )
    assert lvl_jr_arch == NormalizedExperienceLevel.ENTRY_LEVEL

    # Workstream E: negated internship phrases & PhonePe benefits footer must NOT yield INTERNSHIP
    composio_desc = "Experience: 2-4 years in product management. It is not internship-shaped."
    emp_comp, _ = normalize_employment_type("APM - integrations", composio_desc)
    lvl_comp, mn_comp, mx_comp, _ = normalize_experience_level("APM - integrations", composio_desc)
    assert emp_comp == NormalizedEmploymentType.UNKNOWN
    assert lvl_comp == NormalizedExperienceLevel.MID_LEVEL
    assert mn_comp == 2.0 and mx_comp == 4.0

    phonepe_desc = (
        "Manage internal servers. "
        "Additional Information PhonePe Full Time Employee Benefits (Not applicable for Intern or Contract Roles) Medical."
    )
    emp_pp, _ = normalize_employment_type("Platform Engineer 2", phonepe_desc)
    lvl_pp, _, _, _ = normalize_experience_level("Platform Engineer 2", phonepe_desc, raw_experience="Mid-Senior Level")
    assert emp_pp != NormalizedEmploymentType.INTERNSHIP
    assert lvl_pp == NormalizedExperienceLevel.SENIOR

    # Compatible overlapping lower bounds ("Minimum 1 year" + "1 to 3 Years") must NOT conflict to UNKNOWN
    lvl_ba, mn_ba, mx_ba, _ = normalize_experience_level(
        "Business Analyst (1 to 3 Years)", "Minimum 1 year of SQL analytics required."
    )
    assert lvl_ba == NormalizedExperienceLevel.MID_LEVEL
    assert mn_ba == 1.0 and mx_ba == 3.0


def test_phase45_audit_normalization_fixes() -> None:
    # 1. Balanced parentheses & brackets preserved in normalize_title
    t_sdet, _ = normalize_title("  Software Development Engineer in Test (SDET)  ")
    t_oem, _ = normalize_title("VM Brakes BSW CAN Developer [Indian OEM]")
    assert t_sdet == "Software Development Engineer in Test (SDET)"
    assert t_oem == "VM Brakes BSW CAN Developer [Indian OEM]"

    # 2. Chandigarh & additional Indian cities resolve to country=India
    loc_chd, _ = normalize_location("Chandigarh, Punjab", raw_workplace="ONSITE")
    assert loc_chd.city == "Chandigarh"
    assert loc_chd.country == "India"
    assert loc_chd.workplace_type == WorkplaceType.ONSITE

    # 3. Title Intern overrides structured 'Full-time' employment_type_raw
    emp_sm, _ = normalize_employment_type(
        "Social Media Intern",
        "Manage social media campaigns.",
        raw_employment_type="Full-time",
    )
    assert emp_sm == NormalizedEmploymentType.INTERNSHIP

    # 4. Staff with intermediate role words (Staff Product Security Engineer) -> SENIOR
    lvl_staff, _, _, _ = normalize_experience_level(
        "Staff Product Security Engineer, Reviews",
        "1+ years of security reviews.",
    )
    assert lvl_staff == NormalizedExperienceLevel.UNKNOWN  # conflicting 1+ yr vs Staff
    lvl_staff_plain, _, _, _ = normalize_experience_level(
        "Staff Product Security Engineer, Reviews",
        "Lead application security architecture reviews.",
    )
    assert lvl_staff_plain == NormalizedExperienceLevel.SENIOR

    # 5. Bosch SmartRecruiters '> 3 yrs' and trailing 'Additional Information 5+' / '3'
    lvl_gt3, mn_gt3, _, _ = normalize_experience_level(
        "2026/03: HW Developer",
        "Qualifications BE Additional Information > 3 yrs",
    )
    assert lvl_gt3 == NormalizedExperienceLevel.MID_LEVEL
    assert mn_gt3 == 3.0

    lvl_add5, mn_add5, _, _ = normalize_experience_level(
        "CSW Integration Specialist",
        "Qualifications B.E / B.Tech Additional Information 5+",
    )
    assert lvl_add5 == NormalizedExperienceLevel.SENIOR
    assert mn_add5 == 5.0

    lvl_add3, mn_add3, _, _ = normalize_experience_level(
        "Embedded SW Developer",
        "Qualifications BE in E&C Additional Information 3",
    )
    assert lvl_add3 == NormalizedExperienceLevel.MID_LEVEL
    assert mn_add3 == 3.0


def test_normalizer_does_not_import_candidate_profile() -> None:
    norm_dir = Path("src/intern_tracker/normalization")
    for py_file in norm_dir.glob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                assert "candidate_profile" not in node.module
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    assert "candidate_profile" not in alias.name
