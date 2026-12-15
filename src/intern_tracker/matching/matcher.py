"""Deterministic Phase 4 candidate-to-job matching and scoring engine."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from intern_tracker.config.candidate_profile import CandidateProfile, get_candidate_profile
from intern_tracker.db.models import Company, Job
from intern_tracker.matching.schemas import (
    JobMatchResult,
    MatchBucket,
    MatchingReport,
    MatchTier,
    ScoreBreakdown,
)

_PLACEHOLDER_TITLE_RE = re.compile(
    r"\b(?:"
    r"don't see what you're looking for|"
    r"general application|"
    r"future opportunities|"
    r"talent community|"
    r"talent network|"
    r"submit your resume"
    r")\b",
    re.IGNORECASE,
)

_NON_TECH_TITLE_RE = re.compile(
    r"\b(?:"
    r"hr|human resources|talent acquisition|recruiter|recruiting|"
    r"recruitment coordinator|people partner|people support|university recruiter|"
    r"accounting|accountant|chartered accountant|ca pass|"
    r"business finance|finance content|fp&a|payroll|accounts payable|accounts receivable|tax|"
    r"legal counsel|paralegal|company secretary|"
    r"content\s*-\s*intern|content creator|copywriter|social media|brand marketing|"
    r"customer support|customer service|service operation|field facilitator|"
    r"sales executive|account executive|business development|"
    r"product design|ux design|ui/ux|graphic design|filmmaker|"
    r"execution trader|professional services consultant|\bcst\b"
    r")\b",
    re.IGNORECASE,
)

_TECH_TITLE_HINT_RE = re.compile(
    r"\b(?:"
    r"software|engineer|developer|programmer|sde|swe|"
    r"backend|back[\s-]end|frontend|front[\s-]end|full[\s-]?stack|"
    r"machine learning|ml|artificial intelligence|data scientist|"
    r"data engineer|data analyst|analytics engineer|devops|sre|"
    r"reliability|cloud engineer|infrastructure engineer|security engineer|"
    r"platform engineer|mobile engineer|android|ios"
    r")\b",
    re.IGNORECASE,
)

_EXPLICIT_TITLE_EXPERIENCE_RE = re.compile(
    r"\b(\d+)\s*(?:\+|to|-|–)\s*(?:\d+\s*)?(?:yrs?|years?)\b",
    re.IGNORECASE,
)

_SENIOR_TITLE_RE = re.compile(
    r"\b(?:"
    r"senior|sr\.?|staff|principal|lead|manager|director|head of|"
    r"vp|vice president|chief|architect|distinguished|fellow|"
    r"ii|iii|iv|v"
    r")\b",
    re.IGNORECASE,
)

_EARLY_CAREER_TITLE_RE = re.compile(
    r"\b(?:"
    r"intern|internship|interns|apprentice|apprenticeship|"
    r"new grad|graduate|fresher|campus|entry[\s-]level|"
    r"junior|jr\.?|trainee|sde[\s-]?1|sde[\s-]?i|swe[\s-]?1"
    r")\b",
    re.IGNORECASE,
)

_ROLE_FAMILY_SCORES: dict[str, int] = {
    "AI_ML": 20,
    "AI & Machine Learning": 20,
    "SOFTWARE_ENGINEERING": 18,
    "Software Engineering": 18,
    "DATA_ENGINEERING_ANALYTICS": 17,
    "Data Engineering & Analytics": 17,
    "CLOUD_INFRASTRUCTURE_PLATFORM": 16,
    "Infrastructure, Cloud & Platform": 16,
    "SECURITY_ENGINEERING": 14,
    "Security Engineering": 14,
    "PRODUCT_TECHNICAL_MANAGEMENT": 4,
    "Product & Technical Management": 4,
    "BUSINESS_TECHNOLOGY_ANALYSIS": 5,
    "Other Technical Roles": 6,
}

_SKILL_ALIAS_PATTERNS: dict[str, str] = {
    "C++": r"(?<!\w)c\+\+(?!\w)",
    "Java": r"\bjava\b",
    "JavaScript": r"\bjavascript\b",
    "TypeScript": r"\btypescript\b",
    "Python": r"\bpython\b",
    "SQL": r"\bsql\b",
    "Full Stack Development": r"\bfull[\s-]?stack(?:\s+development)?\b",
    "Backend Development": r"\bback[\s-]?end(?:\s+development)?\b|\bbackend\b",
    "Frontend Development": r"\bfront[\s-]?end(?:\s+development)?\b|\bfrontend\b|\breact(?:\.js)?\b|\bnext\.js\b",
    "REST APIs": r"\brest(?:\s+apis?)?\b|\brestful\b",
    "Databases": r"\bdatabases?\b|\bpostgres(?:ql)?\b|\bmysql\b|\bmongodb\b|\bredis\b|\bsqlite\b",
    "Data Structures and Algorithms": r"\bdata structures\b|\balgorithms?\b|\bdsa\b",
    "System Design": r"\bsystem design\b|\bdistributed systems?\b|\bmicroservices?\b",
    "Artificial Intelligence": r"\bartificial intelligence\b|\bgenerative ai\b|\bai\b",
    "Machine Learning": r"\bmachine learning\b|\bdeep learning\b|\bml\b",
    "Generative AI": r"\bgenerative ai\b|\bgenai\b|\bgen ai\b",
    "LLMs": r"\bllms?\b|\blarge language models?\b",
    "RAG": r"\brag\b|\bretrieval[\s-]augmented(?:\s+generation)?\b",
    "Agentic AI": r"\bagentic(?:\s+ai)?\b|\bai agents?\b",
    "LangChain": r"\blangchain\b|\blanggraph\b",
    "Vector Databases": r"\bvector\s+databases?\b|\bpinecone\b|\bqdrant\b|\bweaviate\b|\bmilvus\b|\bpgvector\b|\bfaiss\b",
    "Data Engineering": r"\bdata engineering\b|\bdata pipelines?\b|\bspark\b|\bkafka\b|\bairflow\b",
    "Data Science": r"\bdata science\b|\bdata scientist\b",
    "Data Analytics": r"\bdata analytics\b|\banalytics\b",
    "ETL": r"\betl\b|\belt\b",
    "Cloud Computing": r"\bcloud(?:\s+computing)?\b|\baws\b|\bgcp\b|\bazure\b",
    "Docker": r"\bdocker\b|\bcontainers?\b",
    "DevOps": r"\bdevops\b|\bci/cd\b|\bgithub actions\b",
    "Infrastructure": r"\binfrastructure\b|\bkubernetes\b|\bk8s\b|\bterraform\b",
}


def _compile_skill_matchers(
    profile: CandidateProfile,
) -> list[tuple[str, str, re.Pattern[str]]]:
    """Build compiled regex matchers for each skill in the candidate profile."""
    matchers: list[tuple[str, str, re.Pattern[str]]] = []
    categories = (
        ("programming", profile.skill_areas.programming),
        ("software_engineering", profile.skill_areas.software_engineering),
        ("ai_ml", profile.skill_areas.ai_ml),
        ("data", profile.skill_areas.data),
        ("infrastructure", profile.skill_areas.infrastructure),
    )
    for category, skills in categories:
        for skill in skills:
            raw_pattern = _SKILL_ALIAS_PATTERNS.get(skill)
            if raw_pattern is None:
                escaped = re.escape(skill.strip())
                raw_pattern = rf"(?<!\w){escaped}(?!\w)"
            matchers.append((category, skill, re.compile(raw_pattern, re.IGNORECASE)))
    return matchers


def _evaluate_geography(
    job: Job,
    profile: CandidateProfile,
    *,
    include_remote_global: bool,
) -> tuple[bool, int, str | None]:
    """Evaluate geography fit against candidate country and remote preferences."""
    preferred_countries = {
        c.strip().lower() for c in profile.geography.preferred_countries if c.strip()
    }
    if profile.geography.home_country.strip():
        preferred_countries.add(profile.geography.home_country.strip().lower())

    job_country = (job.country or "").strip().lower()
    if job_country and job_country in preferred_countries:
        return True, 25, f"Location country matches {job.country}"

    if job.remote_eligibility == "REMOTE_INDIA":
        return True, 23, "Remote eligible in India"

    if include_remote_global and job.remote_eligibility == "REMOTE_GLOBAL":
        return True, 18, "Global remote role"

    return False, 0, None


def _evaluate_experience_bucket(
    job: Job,
    profile: CandidateProfile,
    *,
    include_unknown_exp: bool,
) -> tuple[MatchBucket, int, list[str], list[str]]:
    """Classify job into early-career, unknown-experience, or excluded bucket."""
    title = job.title or ""
    reasons: list[str] = []
    exclusions: list[str] = []

    if job.experience_level in {"SENIOR", "MID_LEVEL"}:
        exclusions.append(f"experience_level_{job.experience_level.lower()}")
        return MatchBucket.EXCLUDED, 0, reasons, exclusions

    min_exp = float(job.min_experience_years) if job.min_experience_years is not None else None
    if min_exp is not None and min_exp > 2.0:
        exclusions.append("min_experience_exceeds_2y")
        return MatchBucket.EXCLUDED, 0, reasons, exclusions

    if _SENIOR_TITLE_RE.search(title):
        exclusions.append("senior_or_lead_title")
        return MatchBucket.EXCLUDED, 0, reasons, exclusions

    title_exp_match = _EXPLICIT_TITLE_EXPERIENCE_RE.search(title)
    if title_exp_match and int(title_exp_match.group(1)) > 2:
        exclusions.append("min_experience_exceeds_2y")
        return MatchBucket.EXCLUDED, 0, reasons, exclusions

    preferred_emp = {e.value for e in profile.employment_preferences}
    if job.employment_type not in {"UNKNOWN", *preferred_emp}:
        exclusions.append(f"employment_type_{job.employment_type.lower()}")
        return MatchBucket.EXCLUDED, 0, reasons, exclusions

    preferred_exp = {e.value for e in profile.experience_preferences}
    has_early_title = bool(_EARLY_CAREER_TITLE_RE.search(title))
    is_intern_or_apprentice = job.employment_type in {"INTERNSHIP", "APPRENTICESHIP"}
    is_preferred_exp = job.experience_level in preferred_exp
    is_fresher_eligible = job.fresher_eligible == "ELIGIBLE"

    if is_intern_or_apprentice or is_preferred_exp or has_early_title or is_fresher_eligible:
        if is_intern_or_apprentice or job.experience_level in {
            "INTERNSHIP",
            "STUDENT",
            "GRADUATE",
            "FRESHER",
        }:
            points = 30
        elif job.experience_level == "ENTRY_LEVEL" or (min_exp is not None and min_exp <= 2.0):
            points = 26
        else:
            points = 24
        if is_intern_or_apprentice:
            reasons.append(f"Employment type: {job.employment_type}")
        if is_preferred_exp:
            reasons.append(f"Experience level: {job.experience_level}")
        if has_early_title and not (is_intern_or_apprentice or is_preferred_exp):
            reasons.append("Early-career title signal")
        return MatchBucket.ELIGIBLE_EARLY_CAREER, points, reasons, exclusions

    # Experience and employment are both unresolved/full-time without seniority cues
    unknown_points = 12 if (min_exp is not None and min_exp <= 1.0) else 10
    if include_unknown_exp:
        reasons.append("Unspecified experience level (no senior markers)")
    else:
        exclusions.append("unknown_experience_excluded")
    return MatchBucket.UNKNOWN_EXPERIENCE, unknown_points, reasons, exclusions


def _compute_tier(score: int, eligible: bool) -> MatchTier:
    if not eligible:
        return MatchTier.LOW
    if score >= 70:
        return MatchTier.STRONG
    if score >= 50:
        return MatchTier.GOOD
    if score >= 30:
        return MatchTier.FAIR
    return MatchTier.LOW


def _sort_published_at(dt: datetime | None) -> float:
    if dt is None:
        return 0.0
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc).timestamp()
    return dt.timestamp()


def match_job(
    job: Job,
    company_name: str,
    profile: CandidateProfile,
    *,
    include_unknown_exp: bool = False,
    include_non_tech: bool = False,
    include_remote_global: bool = False,
    _compiled_matchers: list[tuple[str, str, re.Pattern[str]]] | None = None,
) -> JobMatchResult:
    """Evaluate and score a single Job ORM instance against a CandidateProfile."""
    title = job.title or ""
    exclusions: list[str] = []
    reasons: list[str] = []

    apply_url = job.application_url or job.job_url or job.canonical_url or job.source_url
    min_exp = float(job.min_experience_years) if job.min_experience_years is not None else None
    display_location = job.normalized_location or job.location

    def _excluded_result(reason_codes: list[str], bucket: MatchBucket = MatchBucket.EXCLUDED) -> JobMatchResult:
        return JobMatchResult(
            job_id=str(job.id),
            company_id=str(job.company_id),
            company_name=company_name,
            title=title,
            canonical_role=job.canonical_role,
            role_family=job.role_family,
            employment_type=job.employment_type,
            experience_level=job.experience_level,
            min_experience_years=min_exp,
            location=display_location,
            country=job.country,
            workplace_type=job.workplace_type,
            remote_eligibility=job.remote_eligibility,
            apply_url=apply_url,
            published_at=job.published_at,
            eligible=False,
            bucket=bucket,
            tier=MatchTier.LOW,
            score=0,
            breakdown=ScoreBreakdown(),
            exclusion_reasons=reason_codes,
        )

    if not job.is_active or job.status in {"CLOSED", "EXPIRED"}:
        return _excluded_result(["inactive_or_closed"])

    if _PLACEHOLDER_TITLE_RE.search(title):
        return _excluded_result(["placeholder_posting"])

    geo_ok, geo_points, geo_reason = _evaluate_geography(
        job,
        profile,
        include_remote_global=include_remote_global,
    )
    if not geo_ok:
        return _excluded_result(["outside_preferred_geography"])
    if geo_reason:
        reasons.append(geo_reason)

    has_tech_title = bool(_TECH_TITLE_HINT_RE.search(title))
    if not include_non_tech and _NON_TECH_TITLE_RE.search(title) and not has_tech_title:
        return _excluded_result(["non_tech_title"])

    bucket, exp_points, exp_reasons, exp_exclusions = _evaluate_experience_bucket(
        job,
        profile,
        include_unknown_exp=include_unknown_exp,
    )
    if bucket == MatchBucket.EXCLUDED:
        return _excluded_result(exp_exclusions, bucket=MatchBucket.EXCLUDED)
    if bucket == MatchBucket.UNKNOWN_EXPERIENCE and not include_unknown_exp:
        return _excluded_result(exp_exclusions, bucket=MatchBucket.UNKNOWN_EXPERIENCE)
    reasons.extend(exp_reasons)

    # Role family score
    role_points = _ROLE_FAMILY_SCORES.get(job.role_family, 6)
    if job.role_family == "Other Technical Roles" and has_tech_title:
        role_points = 15
        reasons.append("Technical engineering keywords in job title")
    elif job.role_family in {
        "AI_ML",
        "AI & Machine Learning",
        "SOFTWARE_ENGINEERING",
        "Software Engineering",
        "DATA_ENGINEERING_ANALYTICS",
        "Data Engineering & Analytics",
        "CLOUD_INFRASTRUCTURE_PLATFORM",
        "Infrastructure, Cloud & Platform",
    }:
        reasons.append(f"Role family aligned: {job.role_family}")

    # Skill matching across title + metadata + cleaned description
    matchers = _compiled_matchers if _compiled_matchers is not None else _compile_skill_matchers(profile)
    meta_text = " ".join(
        part
        for part in (
            title,
            job.department or "",
            job.team or "",
            job.canonical_role or "",
            " ".join(job.role_specialization or []),
        )
        if part
    )
    body_text = job.description_text or job.description or ""
    full_text = f"{meta_text}\n{body_text}"

    matched_skills: dict[str, list[str]] = {}
    matched_in_title = False
    seen_skills: set[str] = set()
    for category, skill_name, pattern in matchers:
        if pattern.search(full_text):
            bucket_list = matched_skills.setdefault(category, [])
            if skill_name not in bucket_list:
                bucket_list.append(skill_name)
            seen_skills.add(skill_name.lower())
            if not matched_in_title and pattern.search(title):
                matched_in_title = True

    unique_count = len(seen_skills)

    skill_points = min(25, unique_count * 4 + (3 if matched_in_title and unique_count > 0 else 0))
    if unique_count > 0:
        reasons.append(f"Matched {unique_count} profile skill(s)")

    total_score = min(100, geo_points + exp_points + role_points + skill_points)
    breakdown = ScoreBreakdown(
        geography=geo_points,
        early_career=exp_points,
        role_alignment=role_points,
        skill_match=skill_points,
        total=total_score,
    )
    tier = _compute_tier(total_score, eligible=True)

    return JobMatchResult(
        job_id=str(job.id),
        company_id=str(job.company_id),
        company_name=company_name,
        title=title,
        canonical_role=job.canonical_role,
        role_family=job.role_family,
        employment_type=job.employment_type,
        experience_level=job.experience_level,
        min_experience_years=min_exp,
        location=display_location,
        country=job.country,
        workplace_type=job.workplace_type,
        remote_eligibility=job.remote_eligibility,
        apply_url=apply_url,
        published_at=job.published_at,
        eligible=True,
        bucket=bucket,
        tier=tier,
        score=total_score,
        breakdown=breakdown,
        matched_skills=matched_skills,
        matched_skill_count=unique_count,
        reasons=reasons,
        exclusion_reasons=exclusions,
    )


def match_jobs(
    jobs_with_companies: Iterable[tuple[Job, str]],
    profile: CandidateProfile | None = None,
    *,
    include_unknown_exp: bool = False,
    include_non_tech: bool = False,
    include_remote_global: bool = False,
    min_score: int = 0,
    company_filter: str | None = None,
    role_family_filter: str | None = None,
    limit: int | None = None,
) -> MatchingReport:
    """Evaluate and rank an iterable of (Job, company_name) pairs."""
    active_profile = profile or get_candidate_profile()
    compiled = _compile_skill_matchers(active_profile)

    total_evaluated = 0
    india_or_remote = 0
    eligible_results: list[JobMatchResult] = []
    early_career_count = 0
    unknown_exp_count = 0
    excluded_count = 0
    exclusion_summary: dict[str, int] = {}

    company_needle = company_filter.strip().lower() if company_filter else None
    role_needle = role_family_filter.strip().lower() if role_family_filter else None

    for job, company_name in jobs_with_companies:
        total_evaluated += 1
        if (job.country or "").strip().lower() == "india" or job.remote_eligibility == "REMOTE_INDIA":
            india_or_remote += 1

        result = match_job(
            job,
            company_name,
            active_profile,
            include_unknown_exp=include_unknown_exp,
            include_non_tech=include_non_tech,
            include_remote_global=include_remote_global,
            _compiled_matchers=compiled,
        )

        if not result.eligible:
            excluded_count += 1
            for reason in result.exclusion_reasons:
                exclusion_summary[reason] = exclusion_summary.get(reason, 0) + 1
            continue

        if company_needle and company_needle not in company_name.lower():
            continue
        if role_needle and role_needle not in result.role_family.lower():
            continue
        if result.score < min_score:
            continue

        if result.bucket == MatchBucket.ELIGIBLE_EARLY_CAREER:
            early_career_count += 1
        elif result.bucket == MatchBucket.UNKNOWN_EXPERIENCE:
            unknown_exp_count += 1

        eligible_results.append(result)

    eligible_results.sort(
        key=lambda item: (
            -item.score,
            -item.matched_skill_count,
            -_sort_published_at(item.published_at),
            item.company_name.lower(),
            item.title.lower(),
        )
    )

    if limit is not None and limit >= 0:
        ranked = eligible_results[:limit]
    else:
        ranked = eligible_results

    return MatchingReport(
        profile_version=active_profile.profile_version,
        total_jobs_evaluated=total_evaluated,
        india_or_remote_jobs=india_or_remote,
        eligible_count=len(eligible_results),
        early_career_count=early_career_count,
        unknown_experience_count=unknown_exp_count,
        excluded_count=excluded_count,
        exclusion_summary=dict(sorted(exclusion_summary.items(), key=lambda kv: (-kv[1], kv[0]))),
        matches=ranked,
    )


def match_jobs_from_session(
    session: Session,
    profile: CandidateProfile | None = None,
    *,
    include_unknown_exp: bool = False,
    include_non_tech: bool = False,
    include_remote_global: bool = False,
    min_score: int = 0,
    company_filter: str | None = None,
    role_family_filter: str | None = None,
    limit: int | None = None,
) -> MatchingReport:
    """Load active jobs with company names from SQLAlchemy Session and rank them."""
    stmt = (
        select(Job, Company.company_name)
        .join(Company, Job.company_id == Company.company_id)
        .options(joinedload(Job.company))
        .where(Job.is_active.is_(True))
    )
    rows = session.execute(stmt).all()
    return match_jobs(
        ((row[0], row[1]) for row in rows),
        profile=profile,
        include_unknown_exp=include_unknown_exp,
        include_non_tech=include_non_tech,
        include_remote_global=include_remote_global,
        min_score=min_score,
        company_filter=company_filter,
        role_family_filter=role_family_filter,
        limit=limit,
    )
