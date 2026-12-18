"""Unit and integration tests for Phase 4 deterministic job matching."""

from __future__ import annotations

import ast
import hashlib
import os
import subprocess
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

from intern_tracker.config.candidate_profile import get_candidate_profile
from intern_tracker.db.models import Company, Job
from intern_tracker.matching import (
    EmploymentCategory,
    FreshnessStatus,
    MatchBucket,
    MatchTier,
    match_job,
    match_jobs,
    match_jobs_from_session,
)


def _make_company(*, name: str = "Acme AI") -> Company:
    return Company(
        company_id=uuid4(),
        company_name=name,
        priority="P1",
        ats_provider="Greenhouse",
        ats_identifier="acme",
        data_source="unit_test",
    )


def _make_job(
    company_id: UUID,
    *,
    title: str,
    description_text: str = "",
    canonical_role: str = "Backend Engineer",
    role_family: str = "Software Engineering",
    employment_type: str = "INTERNSHIP",
    experience_level: str = "INTERNSHIP",
    min_experience_years: Decimal | None = None,
    fresher_eligible: str = "UNCLEAR",
    country: str | None = "India",
    location: str | None = "Bengaluru, India",
    remote_eligibility: str = "UNKNOWN",
    workplace_type: str = "ON_SITE",
    status: str = "OPEN",
    is_active: bool = True,
) -> Job:
    ext_id = str(uuid4())
    return Job(
        id=uuid4(),
        company_id=company_id,
        external_job_id=ext_id,
        source_provider="Greenhouse",
        connector_name="greenhouse_public",
        title=title,
        original_job_title=title,
        description_text=description_text,
        canonical_role=canonical_role,
        role_family=role_family,
        employment_type=employment_type,
        experience_level=experience_level,
        min_experience_years=min_experience_years,
        fresher_eligible=fresher_eligible,
        country=country,
        location=location,
        normalized_location=location,
        remote_eligibility=remote_eligibility,
        workplace_type=workplace_type,
        job_url=f"https://boards.greenhouse.io/acme/jobs/{ext_id}",
        application_url=f"https://boards.greenhouse.io/acme/jobs/{ext_id}#app",
        status=status,
        is_active=is_active,
        published_at=datetime(2026, 12, 14, tzinfo=timezone.utc),
        content_hash=hashlib.sha256(ext_id.encode("utf-8")).hexdigest(),
        deduplication_key=f"acme:{ext_id}",
    )


def test_matches_early_career_tech_and_ranks_by_skills() -> None:
    profile = get_candidate_profile()
    company = _make_company(name="Stripe")
    strong_job = _make_job(
        company.company_id,
        title="Software Engineer, New Grad",
        description_text=(
            "Build scalable backend services with Python, TypeScript, REST APIs, "
            "SQL databases, Docker, LLMs, and RAG pipelines."
        ),
        canonical_role="Software Engineer",
        role_family="Software Engineering",
        employment_type="FULL_TIME",
        experience_level="GRADUATE",
    )
    fresher_frontend = _make_job(
        company.company_id,
        title="Frontend Intern",
        description_text="Work with TypeScript and React on web dashboards.",
        canonical_role="Unknown",
        role_family="Other Technical Roles",
        employment_type="INTERNSHIP",
        experience_level="INTERNSHIP",
    )

    report = match_jobs([(fresher_frontend, "TrueFoundry"), (strong_job, "Stripe")], profile)
    assert report.eligible_count == 2
    assert report.early_career_count == 2
    assert report.matches[0].company_name == "Stripe"
    assert report.matches[0].tier == MatchTier.STRONG
    assert "Python" in report.matches[0].matched_skills["programming"]
    assert "LLMs" in report.matches[0].matched_skills["ai_ml"]
    assert report.matches[1].company_name == "TrueFoundry"
    assert report.matches[1].bucket == MatchBucket.ELIGIBLE_EARLY_CAREER


def test_excludes_non_tech_senior_placeholder_and_foreign_jobs() -> None:
    profile = get_candidate_profile()
    company = _make_company()

    hr_intern = _make_job(
        company.company_id,
        title="HR Intern",
        description_text="Support talent acquisition and AI tools rollout.",
        role_family="AI & Machine Learning",
    )
    acct_apprentice = _make_job(
        company.company_id,
        title="Accounting Apprentice",
        employment_type="APPRENTICESHIP",
        experience_level="UNKNOWN",
    )
    senior_eng = _make_job(
        company.company_id,
        title="Senior Software Engineer",
        employment_type="FULL_TIME",
        experience_level="SENIOR",
        min_experience_years=Decimal("5.0"),
    )
    roman_numeral_mid = _make_job(
        company.company_id,
        title="Software Development Engineer III",
        employment_type="FULL_TIME",
        experience_level="UNKNOWN",
    )
    us_intern = _make_job(
        company.company_id,
        title="Software Engineer Intern",
        country="United States",
        location="San Francisco, CA",
        remote_eligibility="REMOTE_RESTRICTED_OTHER",
    )
    placeholder = _make_job(
        company.company_id,
        title="Don't see what you're looking for?",
        employment_type="UNKNOWN",
        experience_level="UNKNOWN",
    )

    report = match_jobs(
        [
            (hr_intern, "Tower Research"),
            (acct_apprentice, "Glean"),
            (senior_eng, "Acme AI"),
            (roman_numeral_mid, "Acme AI"),
            (us_intern, "Acme AI"),
            (placeholder, "Acme AI"),
        ],
        profile,
    )
    assert report.eligible_count == 0
    assert report.excluded_count == 6
    assert report.exclusion_summary["non_tech_title"] == 2
    assert report.exclusion_summary["outside_preferred_geography"] == 1
    assert report.exclusion_summary["placeholder_posting"] == 1

    # Opt-in flag allows non-tech roles when requested
    with_non_tech = match_jobs([(hr_intern, "Tower Research")], profile, include_non_tech=True)
    assert with_non_tech.eligible_count == 1


def test_unknown_experience_toggle_and_remote_india() -> None:
    profile = get_candidate_profile()
    company = _make_company(name="GitLab")

    remote_india_unknown = _make_job(
        company.company_id,
        title="Backend Engineer",
        description_text="Python, Docker, Kubernetes, PostgreSQL.",
        employment_type="FULL_TIME",
        experience_level="UNKNOWN",
        country=None,
        location="Remote - India",
        remote_eligibility="REMOTE_INDIA",
        workplace_type="REMOTE",
    )
    lead_unknown = _make_job(
        company.company_id,
        title="Engineering Manager",
        employment_type="FULL_TIME",
        experience_level="UNKNOWN",
        country="India",
    )

    strict_report = match_jobs(
        [(remote_india_unknown, "GitLab"), (lead_unknown, "GitLab")],
        profile,
        include_unknown_exp=False,
    )
    assert strict_report.eligible_count == 0

    relaxed_report = match_jobs(
        [(remote_india_unknown, "GitLab"), (lead_unknown, "GitLab")],
        profile,
        include_unknown_exp=True,
    )
    assert relaxed_report.eligible_count == 1
    assert relaxed_report.unknown_experience_count == 1
    assert relaxed_report.matches[0].bucket == MatchBucket.UNKNOWN_EXPERIENCE
    assert relaxed_report.matches[0].remote_eligibility == "REMOTE_INDIA"


def test_skill_word_boundaries_avoid_false_positives() -> None:
    profile = get_candidate_profile()
    company = _make_company()
    job = _make_job(
        company.company_id,
        title="Software Engineer Intern",
        description_text="We work on JavaScript and daily agile sprints; said team builds UI.",
        canonical_role="Frontend Engineer",
    )
    result = match_job(job, "Acme AI", profile)
    programming_skills = result.matched_skills.get("programming", [])
    ai_skills = result.matched_skills.get("ai_ml", [])
    assert "JavaScript" in programming_skills
    assert "Java" not in programming_skills
    assert "Artificial Intelligence" not in ai_skills
    assert "RAG" not in ai_skills


def test_match_jobs_from_session_end_to_end(session_factory) -> None:
    company = _make_company(name="Razorpay")
    intern = _make_job(
        company.company_id,
        title="Backend Software Engineering Intern",
        description_text="Python, REST APIs, SQL, Docker",
        role_family="Software Engineering",
    )
    closed_intern = _make_job(
        company.company_id,
        title="ML Intern",
        status="CLOSED",
        is_active=False,
    )

    with session_factory() as session:
        session.add(company)
        session.add_all([intern, closed_intern])
        session.commit()

    with session_factory() as session:
        report = match_jobs_from_session(session, limit=10)
        assert report.total_jobs_evaluated == 1
        assert report.eligible_count == 1
        assert report.matches[0].company_name == "Razorpay"
        assert report.matches[0].title == "Backend Software Engineering Intern"


def test_normalization_and_connectors_remain_isolated_from_matching() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    for pkg in ("normalization", "connectors"):
        for py_file in (repo_root / "src" / "intern_tracker" / pkg).glob("*.py"):
            tree = ast.parse(py_file.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module:
                    assert "matching" not in node.module
                    assert "candidate_profile" not in node.module
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        assert "matching" not in alias.name
                        assert "candidate_profile" not in alias.name

    code = (
        "import sys; "
        "import intern_tracker.normalization; "
        "import intern_tracker.connectors; "
        "assert 'intern_tracker.matching' not in sys.modules"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(repo_root),
        env={**os.environ, "PYTHONPATH": str(repo_root / "src")},
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_phase41_blocks_all_audit_false_positives_even_with_ai_skills() -> None:
    profile = get_candidate_profile()
    company = _make_company(name="AuditCo")
    fp_titles = [
        "Talent Discovery Sourcer",
        "Analyst, Global Benefits Adminstration",
        "Team Leader-LRM- Chennai",
        "Program Management (Business product) - DGM - Lending EMI",
        "Associate - Influencer Marketing",
        "Financial Analyst - AM - Lending",
        "Fraud Operations Associate (Mandarin Speaking)",
        "Marketplace Deal Operations Specialist, EMEA",
        "Growth Operations -Paytm Money",
        "Sales/Services Associate - Health Insurance",
        "Tele caller - Associate",
        "Global People Operations - Systems Administrator",
    ]
    jobs = [
        _make_job(
            company.company_id,
            title=title,
            description_text="Requires Python, SQL, LLMs, RAG, Docker, Cloud Computing.",
            employment_type="FULL_TIME",
            experience_level="UNKNOWN",
            role_family="AI_ML",
        )
        for title in fp_titles
    ]
    report = match_jobs([(j, "AuditCo") for j in jobs], profile, include_unknown_exp=True)
    assert report.eligible_count == 0
    assert report.excluded_count == len(fp_titles)
    for j in jobs:
        res = match_job(j, "AuditCo", profile, include_unknown_exp=True)
        assert res.eligible is False
        assert res.score == 0
        assert res.tier == MatchTier.LOW


def test_phase41_preserves_legitimate_technical_roles() -> None:
    profile = get_candidate_profile()
    company = _make_company(name="TechCo")
    tech_titles = [
        ("Software Engineer", "SOFTWARE_ENGINEERING"),
        ("Data Engineer", "DATA_ENGINEERING_ANALYTICS"),
        ("AI Engineer", "AI_ML"),
        ("ML Engineer", "AI_ML"),
        ("Technical Support Engineer", "Other Technical Roles"),
        ("Sales Engineer", "BUSINESS_TECHNOLOGY_ANALYSIS"),
        ("Solutions Engineer", "SOLUTIONS_FORWARD_DEPLOYED"),
        ("Forward Deployed Engineer", "SOLUTIONS_FORWARD_DEPLOYED"),
    ]
    jobs = [
        _make_job(
            company.company_id,
            title=title,
            description_text="Build Python REST APIs and SQL data pipelines on AWS.",
            employment_type="FULL_TIME",
            experience_level="UNKNOWN",
            role_family=rf,
        )
        for title, rf in tech_titles
    ]
    report = match_jobs([(j, "TechCo") for j in jobs], profile, include_unknown_exp=True)
    assert report.eligible_count == len(tech_titles)
    for res in report.matches:
        assert res.is_technical_role is True
        assert res.bucket == MatchBucket.UNKNOWN_EXPERIENCE


def test_phase41_description_experience_fallback_and_employment_categories() -> None:
    profile = get_candidate_profile()
    company = _make_company(name="MongoDB")

    # Even if DB row still says UNKNOWN, description '6 plus years' triggers hard exclusion
    tse_6plus = _make_job(
        company.company_id,
        title="Technical Services Engineer",
        description_text="Our ideal TSE candidate should also have 6 plus years of experience in Linux.",
        employment_type="FULL_TIME",
        experience_level="UNKNOWN",
    )
    res_tse = match_job(tse_6plus, "MongoDB", profile, include_unknown_exp=True)
    assert res_tse.eligible is False
    assert "experience_level_senior" in res_tse.exclusion_reasons
    assert res_tse.employment_category == EmploymentCategory.EXPERIENCED_FULL_TIME
    assert res_tse.score == 0

    # 'Extensive years' qualitative experience triggers hard exclusion
    evergreen_ext = _make_job(
        company.company_id,
        title="Evergreen - AI Engineer, AI FDE",
        description_text="Extensive years of hands-on industry data science experience with RAG and LLMs.",
        employment_type="UNKNOWN",
        experience_level="UNKNOWN",
    )
    res_ext = match_job(evergreen_ext, "Databricks", profile, include_unknown_exp=True)
    assert res_ext.eligible is False
    assert "experience_level_senior" in res_ext.exclusion_reasons

    # Separate New Grad Full-time vs Internship vs Fresher Full-time
    stripe_ng = _make_job(
        company.company_id,
        title="Software Engineer, New Grad",
        description_text="Python, Java, SQL, REST APIs. Previous internships welcome.",
        employment_type="UNKNOWN",
        experience_level="GRADUATE",
    )
    res_ng = match_job(stripe_ng, "Stripe", profile)
    assert res_ng.eligible is True
    assert res_ng.employment_category == EmploymentCategory.NEW_GRAD_FULL_TIME

    cred_fresher = _make_job(
        company.company_id,
        title="fraud analytics engineer",
        description_text="Python and SQL.",
        employment_type="FULL_TIME",
        experience_level="ENTRY_LEVEL",
    )
    res_cred = match_job(cred_fresher, "CRED", profile)
    assert res_cred.employment_category == EmploymentCategory.FRESHER_FULL_TIME


def test_phase41_boilerplate_isolation_freshness_and_multi_location() -> None:
    profile = get_candidate_profile()
    company = _make_company(name="Databricks")
    now = datetime(2026, 12, 15, tzinfo=timezone.utc)

    # Multi-location Evergreen early-career test + freshness check
    blr = _make_job(
        company.company_id,
        title="Evergreen - AI Engineer, Early Career",
        description_text=(
            "Build RAG and LLM tools in Python.\n"
            "Inclusion @ Databricks\nWe value Docker, Kubernetes, Agentic AI in our enterprise mission."
        ),
        employment_type="FULL_TIME",
        experience_level="ENTRY_LEVEL",
        location="Bengaluru, India",
    )
    bom = _make_job(
        company.company_id,
        title="Evergreen - AI Engineer, Early Career",
        description_text="Build RAG and LLM tools in Python.",
        employment_type="FULL_TIME",
        experience_level="ENTRY_LEVEL",
        location="Mumbai, India",
    )
    stale_role = _make_job(
        company.company_id,
        title="Software Engineer Intern",
        description_text="Build Python services.",
        employment_type="INTERNSHIP",
        experience_level="INTERNSHIP",
    )
    stale_role.published_at = datetime(2026, 1, 1, tzinfo=timezone.utc)

    report = match_jobs(
        [(blr, "Databricks"), (bom, "Databricks"), (stale_role, "Databricks")],
        profile,
        as_of=now,
    )
    assert report.eligible_count == 3
    assert report.evergreen_count == 2
    assert report.multi_location_groups == 1
    assert report.freshness_summary["FRESH"] == 2
    assert report.freshness_summary["STALE"] == 1

    blr_match = next(m for m in report.matches if m.location == "Bengaluru, India")
    assert blr_match.location_variant_count == 2
    assert blr_match.alternate_locations == ["Mumbai, India"]
    # Docker was only inside 'Inclusion @' footer boilerplate -> not matched as role skill
    assert "Docker" not in blr_match.matched_skills.get("infrastructure", [])
    assert "Python" in blr_match.matched_skills.get("programming", [])

    # Optional max_age_days and exclude_evergreen filters preserve default data while supporting filtering
    filtered = match_jobs(
        [(blr, "Databricks"), (bom, "Databricks"), (stale_role, "Databricks")],
        profile,
        max_age_days=180,
        exclude_evergreen=True,
        as_of=now,
    )
    assert filtered.eligible_count == 0
    assert filtered.exclusion_summary["evergreen_excluded"] == 2
    assert filtered.exclusion_summary["stale_posting_excluded"] == 1


def test_phase43_false_positives_protected_tech_seniority_and_hygiene() -> None:
    profile = get_candidate_profile()
    company = _make_company(name="Phase43Co")

    # 1. Phase 4.2/4.3 non-technical false positives must be excluded with score=0 even in relaxed mode
    non_tech_fp_titles = [
        "Legal Analyst",
        "Growth Strategy Associate",
        "Event Marketing Intern",
        "CA Industrial Trainee",
        "Graphic Designer",
        "Videographer",
        "Video Editor",
        "Risk Investigator, T&S Ops",
        "City CEO",
        "Tele-Sales Executive",
        "Visa Expert",
        "CREW Captain",
        "Captain 2",
        "Motion Designer 1",
        "Brand Designer I",
        "Talent Analytics Specialist",
        "Talent Management Specialist",
        "Operations Analyst, Programmatic Ads",
    ]
    fp_jobs = [
        _make_job(
            company.company_id,
            title=title,
            description_text="Requires Python, SQL, AI, RAG, Docker, Cloud Computing.",
            employment_type="INTERNSHIP" if "Intern" in title else "UNKNOWN",
            experience_level="INTERNSHIP" if "Intern" in title else "UNKNOWN",
            role_family="SOLUTIONS_FORWARD_DEPLOYED",
        )
        for title in non_tech_fp_titles
    ]
    fp_report = match_jobs([(j, "Phase43Co") for j in fp_jobs], profile, include_unknown_exp=True)
    assert fp_report.eligible_count == 0
    for j in fp_jobs:
        r = match_job(j, "Phase43Co", profile, include_unknown_exp=True)
        assert r.eligible is False, f"{j.title} should be excluded as non-technical"
        assert r.score == 0

    # 2. Delimiter-separated seniority, YOE title patterns, and Grade-2 titles must be excluded
    senior_titles = [
        "IN_RBIC_Senior Engineer_FLM_ChkP",
        "Senior_Engineer",
        "Sr-Software-Engineer",
        "Principal (Platform Engineer)",
        "Software Engineer - Backend (5-7) YOE, Core",
        "Platform Engineer 2",
        "System Admin 2",
    ]
    for title in senior_titles:
        j = _make_job(
            company.company_id,
            title=title,
            description_text="Python, Docker, Kubernetes",
            employment_type="UNKNOWN",
            experience_level="UNKNOWN",
            role_family="SOFTWARE_ENGINEERING",
        )
        r = match_job(j, "Phase43Co", profile, include_unknown_exp=True)
        assert r.eligible is False, f"Senior/YOE title '{title}' must be excluded"
        assert r.score == 0

    # 3. Protected legitimate tech roles must remain eligible when early-career or unknown-exp
    protected_tech = [
        ("Growth Engineer", "SOFTWARE_ENGINEERING"),
        ("Technical Risk Engineer", "CYBERSECURITY"),
        ("Security Engineer", "CYBERSECURITY"),
        ("AI Engineer", "AI_ML"),
        ("AI Native Builder", "AI_ML"),
        ("Technical Solutions Engineer", "SOLUTIONS_FORWARD_DEPLOYED"),
        ("Forward Deployed Engineer", "SOLUTIONS_FORWARD_DEPLOYED"),
        ("QA Engineer Applied AI", "QUALITY_ENGINEERING_TESTING"),
        ("Platform Engineer", "CLOUD_INFRASTRUCTURE"),
        ("Data Engineer", "DATA_ENGINEERING_ANALYTICS"),
        ("Developer Relations Engineer", "DEVELOPER_RELATIONS_EXPERIENCE"),
        ("Junior Architect", "SOFTWARE_ENGINEERING"),
    ]
    for title, fam in protected_tech:
        j = _make_job(
            company.company_id,
            title=title,
            description_text="Build services with Python, SQL, LLMs, RAG, Docker.",
            employment_type="UNKNOWN",
            experience_level="ENTRY_LEVEL",
            role_family=fam,
        )
        r = match_job(j, "Phase43Co", profile, include_unknown_exp=False)
        assert r.eligible is True, f"Protected tech role '{title}' must remain eligible"
        assert r.is_technical_role is True

    # 4. SmartRecruiters Company Description + PhonePe Benefits footer must NOT pollute skill matching
    pp_job = _make_job(
        company.company_id,
        title="Associate Software Engineer",
        description_text=(
            "Company Description PhonePe builds Python AI ML Cloud Docker infrastructure at scale. "
            "Job Description Build Java REST APIs and SQL schemas. "
            "Additional Information PhonePe Full Time Employee Benefits "
            "(Not applicable for Intern or Contract Roles) Docker Kubernetes RAG."
        ),
        employment_type="FULL_TIME",
        experience_level="ENTRY_LEVEL",
        role_family="SOFTWARE_ENGINEERING",
    )
    res_pp = match_job(pp_job, "PhonePe", profile, include_unknown_exp=False)
    assert res_pp.eligible is True
    assert "Java" in res_pp.matched_skills.get("programming", [])
    assert "SQL" in res_pp.matched_skills.get("programming", [])
    assert "Docker" not in res_pp.matched_skills.get("infrastructure", [])
    assert "RAG" not in res_pp.matched_skills.get("ai_ml", [])


def test_phase431_audit_confirmed_fixes_and_mts_handling() -> None:
    profile = get_candidate_profile()
    company = _make_company(name="Audit431Co")

    # Confirmed defects 1 & 2: Strategy Head, abbreviated Archt, and Total Rewards HR apprentices
    for title, exp_reason in [
        ("Commercial & Investment Bank and Firmwide Strategy Head (India)", "senior_or_lead_title"),
        ("Advanced Cyber Sec Archt/Engr", "senior_or_lead_title"),
        ("Apprentice - Total Rewards", "non_tech_title"),
    ]:
        j = _make_job(
            company.company_id,
            title=title,
            description_text="Lead strategy and technical teams across Python systems.",
            employment_type="APPRENTICESHIP" if "Apprentice" in title else "UNKNOWN",
            experience_level="UNKNOWN",
            role_family="Other Technical Roles",
        )
        r = match_job(j, "Audit431Co", profile, include_unknown_exp=True)
        assert r.eligible is False
        assert exp_reason in r.exclusion_reasons
        assert r.score == 0

    # Broad MTS without seniority/years belongs in UNKNOWN_EXPERIENCE (not false senior_or_lead_title),
    # while MTS with 2-4 yrs stays excluded by experience
    mts_unknown = _make_job(
        company.company_id,
        title="Member of Technical Staff - Enterprise Platform",
        description_text="Build MCP and TypeScript agent platforms.",
        employment_type="UNKNOWN",
        experience_level="UNKNOWN",
        role_family="SOLUTIONS_FORWARD_DEPLOYED",
    )
    res_strict = match_job(mts_unknown, "Composio", profile, include_unknown_exp=False)
    res_relaxed = match_job(mts_unknown, "Composio", profile, include_unknown_exp=True)
    assert res_strict.eligible is False
    assert res_strict.exclusion_reasons == ["unknown_experience_excluded"]
    assert res_relaxed.eligible is True
    assert res_relaxed.bucket == MatchBucket.UNKNOWN_EXPERIENCE

    mts_mid = _make_job(
        company.company_id,
        title="Member Technical Staff - Applied AI Engineer",
        description_text="EXPERIENCE: 2-4 years.",
        employment_type="FULL_TIME",
        experience_level="MID_LEVEL",
        min_experience_years=2.0,
        role_family="AI_ML",
    )
    res_mid = match_job(mts_mid, "Composio", profile, include_unknown_exp=True)
    assert res_mid.eligible is False
    assert "experience_level_mid_level" in res_mid.exclusion_reasons


def test_phase45_audit_matching_false_positive_regressions() -> None:
    profile = get_candidate_profile()
    company = _make_company(name="Audit45Co")

    # 1. Clinical Informatics Apprentice & Technical Writer are non-engineering roles
    clinical = _make_job(
        company.company_id,
        title="Apprentice - Clinical Informatics",
        description_text="Clinical coding and US healthcare analytics with SQL.",
        employment_type="APPRENTICESHIP",
        experience_level="UNKNOWN",
        role_family="BUSINESS_TECHNOLOGY_ANALYSIS",
    )
    tech_writer = _make_job(
        company.company_id,
        title="Technical Writer",
        description_text="Write developer docs for Python and REST APIs.",
        employment_type="UNKNOWN",
        experience_level="UNKNOWN",
        role_family="Other Technical Roles",
    )
    for j in (clinical, tech_writer):
        r = match_job(j, "Audit45Co", profile, include_unknown_exp=True)
        assert r.eligible is False
        assert "non_tech_title" in r.exclusion_reasons
        assert r.score == 0

    # 2. Honeywell Advanced Engr, Bosch Integration expert, Oracle grade-2 subtitle, and Bosch Additional Info 5+
    advanced_rd = _make_job(
        company.company_id,
        title="Advanced R&D Engr/Scientist",
        description_text="Lead critical projects.",
        employment_type="UNKNOWN",
        experience_level="UNKNOWN",
        role_family="Other Technical Roles",
    )
    integ_expert = _make_job(
        company.company_id,
        title="Integration expert",
        description_text="Embedded C integration. Qualifications BE Additional Information 6",
        employment_type="FULL_TIME",
        experience_level="UNKNOWN",
        role_family="EMBEDDED_SYSTEMS",
    )
    oracle_tse2 = _make_job(
        company.company_id,
        title="Cloud Support Engineer",
        description_text="Technical support engineer 2",
        employment_type="UNKNOWN",
        experience_level="UNKNOWN",
        role_family="Other Technical Roles",
    )
    bosch_5plus = _make_job(
        company.company_id,
        title="CSW Integration Specialist",
        description_text="Qualifications BE in CS Additional Information 5+",
        employment_type="FULL_TIME",
        experience_level="UNKNOWN",
        role_family="Other Technical Roles",
    )
    for j in (advanced_rd, integ_expert, oracle_tse2, bosch_5plus):
        r = match_job(j, "Audit45Co", profile, include_unknown_exp=True)
        assert r.eligible is False, f"{j.title} should be excluded"
        assert r.score == 0

    # 3. Post-soak new live false positives: Visual Design Intern & generic 'Intern (Bachelor's)' Finance Intern
    visual_design = _make_job(
        company.company_id,
        title="Visual Design Intern",
        description_text="Design marketing visuals.",
        employment_type="INTERNSHIP",
        experience_level="INTERNSHIP",
        role_family="Other Technical Roles",
    )
    finance_bachelors = _make_job(
        company.company_id,
        title="Intern (Bachelor's)",
        description_text="Honeywell India is looking for a Finance Intern to work closely with Business and Finance leadership.",
        employment_type="INTERNSHIP",
        experience_level="INTERNSHIP",
        role_family="Other Technical Roles",
    )
    for j in (visual_design, finance_bachelors):
        r = match_job(j, "Audit45Co", profile, include_unknown_exp=True)
        assert r.eligible is False, f"{j.title} should be excluded"
        assert "non_tech_title" in r.exclusion_reasons
        assert r.score == 0

    # 4. Safe compliance guard, expanded non-tech tokens, and PhD-only title guard
    non_tech_cases = [
        ("Compliance Intern", "FINANCE"),
        ("Medical Intern", "Other Technical Roles"),
        ("Logistics Technician", "Other Technical Roles"),
        ("AV Producer", "Other Technical Roles"),
        ("Critical Environment Technician", "INFRASTRUCTURE"),
        ("Sales Assistant", "Other Technical Roles"),
        ("Communications Specialist", "Other Technical Roles"),
        ("Product Trainer", "Other Technical Roles"),
    ]
    for title, rf in non_tech_cases:
        j = _make_job(
            company.company_id,
            title=title,
            description_text="Entry-level opportunity in Bengaluru.",
            employment_type="INTERNSHIP",
            experience_level="INTERNSHIP",
            role_family=rf,
        )
        r = match_job(j, "Audit45Co", profile, include_unknown_exp=True)
        assert r.eligible is False, f"{title} should be excluded"
        assert "non_tech_title" in r.exclusion_reasons

    # Bare compliance inside engineering title must stay eligible
    sec_compliance_swe = _make_job(
        company.company_id,
        title="Security & Compliance Software Engineer",
        description_text="Build automated cloud compliance tooling in Python and Go.",
        employment_type="FULL_TIME",
        experience_level="FRESHER",
        role_family="SOFTWARE_ENGINEERING",
    )
    res_sec = match_job(sec_compliance_swe, "Audit45Co", profile, include_unknown_exp=True)
    assert res_sec.eligible is True

    # PhD-only titles excluded unless BS/MS/undergrad degree alternatives also listed
    for phd_title in ("PhD Research Intern", "2027 Intern - Research PhD Intern", "Doctoral AI Resident"):
        pj = _make_job(
            company.company_id,
            title=phd_title,
            description_text="Research on foundation models.",
            employment_type="INTERNSHIP",
            experience_level="INTERNSHIP",
            role_family="AI_ML",
        )
        pr = match_job(pj, "Audit45Co", profile, include_unknown_exp=True)
        assert pr.eligible is False, f"{phd_title} should be excluded"
        assert "phd_only_title" in pr.exclusion_reasons

    open_degree_intern = _make_job(
        company.company_id,
        title="AI Research Intern (BS/MS/PhD)",
        description_text="Work on ML systems in Bengaluru.",
        employment_type="INTERNSHIP",
        experience_level="INTERNSHIP",
        role_family="AI_ML",
    )
    assert match_job(open_degree_intern, "Audit45Co", profile, include_unknown_exp=True).eligible is True


def test_collapse_variants_merges_city_suffixed_titles_and_preserves_urls() -> None:
    from datetime import timedelta

    profile = get_candidate_profile()
    company = _make_company(name="Amazon")
    now = datetime(2026, 12, 18, tzinfo=timezone.utc)

    j_blr = _make_job(
        company.company_id,
        title="Software Engineer Intern - Bengaluru",
        description_text="Build Python and AWS services.",
        employment_type="INTERNSHIP",
        experience_level="INTERNSHIP",
        location="Bengaluru, Karnataka, India",
    )
    j_blr.application_url = "https://www.amazon.jobs/en/jobs/1"
    j_blr.published_at = now - timedelta(days=1)

    j_hyd = _make_job(
        company.company_id,
        title="Software Engineer Intern (Hyderabad)",
        description_text="Build Python and AWS services.",
        employment_type="INTERNSHIP",
        experience_level="INTERNSHIP",
        location="Hyderabad, Telangana, India",
    )
    j_hyd.application_url = "https://www.amazon.jobs/en/jobs/2"
    j_hyd.published_at = now - timedelta(days=10)

    rep = match_jobs(
        [(j_blr, "Amazon"), (j_hyd, "Amazon")],
        profile,
        as_of=now,
        collapse_variants=True,
    )
    assert rep.eligible_count == 1
    assert rep.multi_location_groups == 1
    primary = rep.matches[0]
    assert primary.location_variant_count == 2
    assert "Bengaluru, Karnataka, India" in primary.alternate_apply_urls
    assert "Hyderabad, Telangana, India" in primary.alternate_apply_urls
    assert primary.apply_url == "https://www.amazon.jobs/en/jobs/1"


def test_likely_entry_promotion_and_hidden_seniority_filters() -> None:
    profile = get_candidate_profile()
    company = _make_company(name="Cashfree Payments")

    # Entry-level Level-1 / Associate titles promoted even when include_unknown_exp=False
    for entry_title in (
        "Software Development Engineer 1",
        "SRE 1",
        "Associate Software Engineer",
        "Systems Engineer 1",
    ):
        j = _make_job(
            company.company_id,
            title=entry_title,
            description_text="Build backend APIs in Python and SQL.",
            employment_type="FULL_TIME",
            experience_level="UNKNOWN",
            role_family="SOFTWARE_ENGINEERING",
        )
        r = match_job(j, "Cashfree Payments", profile, include_unknown_exp=False)
        assert r.eligible is True, f"{entry_title} should promote into LIKELY_ENTRY_TITLE"
        assert r.bucket == MatchBucket.LIKELY_ENTRY_TITLE

    # Hidden level codes & non-tech trust/safety / spelled-out 3+ YOE must be excluded even in Relaxed
    excluded_cases = [
        ("SDE2, Amazon", "Python distributed services.", "SOFTWARE_ENGINEERING"),
        ("Software Development Engineer Infra - 3", "Distributed systems.", "SOFTWARE_ENGINEERING"),
        ("SDET-2", "Automation testing.", "QUALITY_ENGINEERING_TESTING"),
        ("SRE 2", "Cloud infra.", "DEVOPS_RELIABILITY"),
        ("Engineer 2, Core", "Go services.", "SOFTWARE_ENGINEERING"),
        ("PE- CPU Software & Hardware Co-Design", "Qualcomm silicon.", "EMBEDDED_SYSTEMS"),
        ("Head - Operational Risk", "Risk operations.", "OTHER"),
        ("Content Risk Analyst", "Trust and safety queue.", "OTHER"),
        ("Product Management", "Product roadmap.", "PRODUCT_MANAGEMENT"),
        ("Backend Engineer", "Requires a minimum of four years experience in Java.", "SOFTWARE_ENGINEERING"),
    ]
    for title, desc, rf in excluded_cases:
        ej = _make_job(
            company.company_id,
            title=title,
            description_text=desc,
            employment_type="FULL_TIME",
            experience_level="UNKNOWN",
            role_family=rf,
        )
        er = match_job(ej, "Cashfree Payments", profile, include_unknown_exp=True)
        assert er.eligible is False, f"{title} should be excluded in relaxed mode"

