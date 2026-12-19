"""Deterministic Phase 4 / 4.1 candidate-to-job matching and suitability engine."""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime, timezone
from typing import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from intern_tracker.config.automation import FreshnessPolicyConfig, get_automation_config
from intern_tracker.config.candidate_profile import CandidateProfile, get_candidate_profile
from intern_tracker.db.models import Company, Job
from intern_tracker.matching.schemas import (
    EmploymentCategory,
    FreshnessStatus,
    JobMatchResult,
    MatchBucket,
    MatchingReport,
    MatchTier,
    ScoreBreakdown,
)
from intern_tracker.normalization.employment_normalizer import normalize_experience_level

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

_EVERGREEN_TITLE_RE = re.compile(
    r"\b(?:evergreen|always hiring|ongoing pipeline|continuous hiring)\b",
    re.IGNORECASE,
)

# Explicit legitimate technical role titles that contextual checks must preserve
_PROTECTED_TECH_ROLE_RE = re.compile(
    r"(?<![a-z0-9])(?:"
    r"software engineer(?:ing)?|software developer|"
    r"backend (?:engineer|developer|interns?)|front[\s-]?end (?:engineer|developer|interns?)|"
    r"full[\s-]?stack (?:engineer|developer|interns?)|"
    r"data engineer(?:ing)?|data scientist|analytics engineer|"
    r"ai engineer|ml engineer|machine learning engineer|applied ai engineer|"
    r"ai native builder|generative ai engineer|llm engineer|"
    r"technical support engineer|technical services engineer|"
    r"sales engineer|technical solutions? engineer|solutions? engineer|forward deployed engineer|"
    r"growth engineer(?:ing)?|technical risk engineer|"
    r"devops engineer|site reliability engineer|site operations engineer|\bsre\b|"
    r"security engineer|cloud engineer|core platform engineer|platform engineer|infrastructure engineer|"
    r"server administrat(?:or|ior) engineer|network delivery engineer|"
    r"embedded (?:software|sw|systems?) (?:engineer|developer|interns?)|robotics engineer|"
    r"qa engineer(?:ing)?(?:\s+applied ai)?|sdet|automation engineer|"
    r"quantitative developer|quantitative researcher|"
    r"developer relations engineer|developer advocate|\bdevrel\b|\bsde\b|\bswe\b"
    r")(?![a-z0-9])",
    re.IGNORECASE,
)

# Contextual non-technical functions identified in Phase 4 audit
_NON_TECH_FUNCTION_RE = re.compile(
    r"(?<![a-z0-9])(?:"
    r"hr|human resources|hrbp|ta partner|talent acquisition|talent discovery|talent management|"
    r"sourcer|recruiter|recruiting|recruitment coordinator|people partner|people support|"
    r"people operations|university recruiter|"
    r"benefits admin(?:istration|stration)|global benefits|total rewards|compensation\s*(?:&|and)\s*benefits|"
    r"accounting|accountant|chartered accountant|ca\s+(?:pass|industrial\s+trainee|intern|fresher|trainee)|"
    r"business finance|corporate finance|finance\s+(?:intern|apprentice|analyst)|financial analyst|finance content|fp&a|payroll|fin\s*ops\s+analyst|"
    r"accounts payable|accounts receivable|\btax\b|internal audit|audit-qa review|"
    r"billing ops|custody|trade confirmation|reference data services|middle office|wealth management|awm management|investment banking|"
    r"influencer marketing|field marketing|event marketing|product marketing|growth strategy|growth affiliates|growth intern|"
    r"campaign management|traffic management|brand marketing|digital marketing|"
    r"content\s*-\s*intern|content creator|copywriter|scriptwriter|social media|"
    r"corporate communications|public relations|pr specialist|seo specialist|community manager|fnb content|"
    r"deal operations|growth operations|fraud operations|business operations|digital operations|chat process|"
    r"operations analyst(?:\s*[,-]\s*programmatic|\s+ads)?|"
    r"risk investigator|investigation specialist|seller success|sps associate|case mgr|\bmloa\b|\bkyc\b|team leader|motor insurance|health insurance|insurance|"
    r"human capital management|\bhris\b|"
    r"tele[\s-]*sales|telesales|tele[\s-]*caller|telecaller|"
    r"customer support|customer service|customer experience specialist|service operation|support analyst|"
    r"field facilitator|sales executive|account executive|business development|"
    r"inside sales|enterprise sales|regional sales|field sales|"
    r"legal analyst|legal counsel|legal operations|apprentice\s*[-–—:]\s*legal|compliance\s+(?:intern|analyst|officer|associate|specialist|manager|lead)|regulatory compliance|"
    r"medical intern|medical reviewer|logistics technician|av producer|critical environment technician|"
    r"isda docs|sales assistant|team assistant|csr engagement|communications specialist|product trainer|process trainer|"
    r"paralegal|company secretary|"
    r"product design|ux design|ui/ux|graphic design(?:er)?|visual design(?:er)?|interaction designer|"
    r"motion designer|brand designer|associate designer|"
    r"videographer|video editor|video production|filmmaker|"
    r"design implementation consultant|solutions consultant|solutions? assistant|execution trader|\bcst\b|"
    r"city ceo|zonal head|regional head|\bccm\b|crew captain|captain[\s_-]*\d+|visa expert|executive assistant|"
    r"process planner|mechanical process|kannada linguist|\blinguist\b|"
    r"associate business analyst|talent analytics|currencies,\s*fx|futures\s*&\s*options\s*execution|"
    r"payment lifecycle|business management associate|reentry program|phone\s*&\s*pivot audit|"
    r"clinical informatics|technical writer|content risk|product management|"
    r"executives|ex-founders?"
    r")(?![a-z0-9])",
    re.IGNORECASE,
)

_TECH_TITLE_HINT_RE = re.compile(
    r"(?<![a-z0-9])(?:"
    r"software|engineer|developer|programmer|sde|swe|"
    r"backend|back[\s-]end|frontend|front[\s-]?end|full[\s-]?stack|"
    r"machine learning|ml|artificial intelligence|data scientist|"
    r"data engineer|data analyst|analytics engineer|devops|sre|"
    r"reliability|cloud|infrastructure|security|platform|mobile|android|ios|quantitative"
    r")(?![a-z0-9])",
    re.IGNORECASE,
)

_EXPLICIT_TITLE_EXPERIENCE_RE = re.compile(
    r"(?<!\w)\(?\s*(\d+)\s*(?:\+|to|-|–|—)\s*(?:\d+\s*)?\)?\s*(?:yrs?|years?|yoe)\b"
    r"|(?<!\w)(\d+)\s*yoe\b",
    re.IGNORECASE,
)
_SPELLED_EXP_OVER_2_RE = re.compile(
    r"\b(?:minimum(?:\s+of)?\s+|at\s+least\s+)?(three|four|five|six|seven|eight|nine|ten)\s*\+?\s*(?:years?|yrs?|yoe)\b",
    re.IGNORECASE,
)

_SENIOR_TITLE_RE = re.compile(
    r"(?<![a-z0-9])(?:"
    r"senior|sr\.?|(?<!technical\s)staff|principal|"
    r"lead(?:\s+(?:engineer|developer|software|data|ml|ai|architect|devops|sre|qa|platform|cloud|security|analytics|product|ops|team))?|"
    r"team[\s_-]*leader|"
    r"(?<!junior\s)(?<!associate\s)(?<!entry[\s-]level\s)(?:architect|archt)|"
    r"manager|director|"
    r"head\s+of|head\s*[-–/]|(?:zonal|regional|cluster|country|city|branch|center|department|vertical|strategy|business|firmwide|practice)[\s_-]+head|"
    r"vp|vice[\s_-]*president|\bavp\b|\bhod\b|dgm|agm|\bgm\b|chief|\bceo\b|"
    r"distinguished|fellow|smts|pmts|lmts|ict[\s-]*[3-9]|l[5-9]|grade\s*(?:[6-9]|1\d)|"
    r"pe(?=\s*[-–])|"
    r"advanced\s+(?:r&d|project|software|systems?|cloud|data|ai|ml|cyber|security|engineer|engr|scientist)|"
    r"(?<!visa\s)expert|"
    r"ii|iii|iv|v|"
    r"(?:sde|swe|sdet|sre|mts|engineer|developer|admin(?:istrator)?|analyst|specialist|scientist|consultant)(?:[\s_-]+infra)?[\s_-]*(?:2|3|4|5|ll|iii|iv)|"
    r"-\s*[2-5]\s*$"
    r")(?![a-z0-9])",
    re.IGNORECASE,
)

_EARLY_CAREER_TITLE_RE = re.compile(
    r"\b(?:"
    r"intern|internship|interns|apprentice|apprenticeship|"
    r"new grad|university graduate|graduate|fresher|campus|entry[\s-]level|"
    r"junior|jr\.?|trainee|sde[\s-]?1|sde[\s-]?i|swe[\s-]?1"
    r")\b",
    re.IGNORECASE,
)

_LIKELY_ENTRY_TITLE_RE = re.compile(
    r"(?<![a-z0-9])(?:"
    r"associate\s+(?:software|sde|engineer|developer|data|ml|ai|qa|cloud|systems?|backend|frontend|full[\s-]?stack|security|sdet|sre)|"
    r"(?:sde|swe|sdet|sre|engineer|developer|analyst|consultant)[\s_-]*(?:1|i)|"
    r"2027\s*(?:batch|grad(?:uate)?)"
    r")(?![a-z0-9])",
    re.IGNORECASE,
)

_NEW_GRAD_TITLE_RE = re.compile(
    r"\b(?:new grad(?:uate)?|university grad(?:uate)?|campus grad(?:uate)?)\b",
    re.IGNORECASE,
)

_PHD_TITLE_RE = re.compile(
    r"(?<![a-z0-9])(?:ph\.?d\.?|doctoral?)(?![a-z0-9])",
    re.IGNORECASE,
)

_NON_PHD_DEGREE_HINT_RE = re.compile(
    r"(?<![a-z0-9])(?:bs|b\.s\.|be|b\.e\.|btech|b\.tech|ms|m\.s\.|mtech|m\.tech|bachelor|master|undergrad(?:uate)?)(?![a-z0-9])",
    re.IGNORECASE,
)

_FOOTER_BOILERPLATE_RE = re.compile(
    r"(?:^|\n|\.\s+|\s)(?:"
    r"Inclusion @|"
    r"Equal Opportunity Employer|"
    r"EEO IS THE LAW|"
    r"Our Commitment to Diversity|"
    r"Additional Information\s+PhonePe\s+Full\s+Time\s+Employee\s+Benefits|"
    r"Full[\s-]+Time\s+Employee\s+Benefits\s*\(\s*Not\s+applicable\s+for\s+Intern|"
    r"Swiggy\s+is\s+proud\s+to\s+be\s+an\s+equal\s+opportunity"
    r")",
    re.IGNORECASE,
)

_TRAILING_ABOUT_BOILERPLATE_RE = re.compile(
    r"(?:^|\n|\.\s+)(?:"
    r"About (?:Databricks|MongoDB|Rubrik|Stripe|WorldQuant|Tower Research|HighRadius|CRED|TrueFoundry|Druva|Elastic|Paytm|PhonePe|Swiggy|Coinbase|Airbnb|Adobe|Salesforce|Cisco|Nvidia|Qualcomm|Uber|Barclays|Google|Microsoft|Meta|Amazon|PayPal|Atlassian|Oracle|the Company)\b|"
    r"Join Us in Securing"
    r")",
    re.IGNORECASE,
)

_LEADING_COMPANY_DESC_RE = re.compile(
    r"^\s*Company Description\b.*?\b(?=Job Description\b|About the Role\b|Role Overview\b|What You['’]?ll Do\b|Responsibilities\b)",
    re.IGNORECASE | re.DOTALL,
)

_ROLE_FAMILY_SCORES: dict[str, int] = {
    "AI_ML": 20,
    "AI & Machine Learning": 20,
    "SOFTWARE_ENGINEERING": 18,
    "Software Engineering": 18,
    "DATA_ENGINEERING_ANALYTICS": 17,
    "Data Engineering & Analytics": 17,
    "CLOUD_INFRASTRUCTURE": 16,
    "CLOUD_INFRASTRUCTURE_PLATFORM": 16,
    "DEVOPS_RELIABILITY": 16,
    "Infrastructure, Cloud & Platform": 16,
    "CYBERSECURITY": 14,
    "SECURITY_ENGINEERING": 14,
    "Security Engineering": 14,
    "QUALITY_ENGINEERING_TESTING": 13,
    "EMBEDDED_SYSTEMS": 13,
    "SOLUTIONS_FORWARD_DEPLOYED": 12,
    "PRODUCT_MANAGEMENT": 5,
    "Product & Technical Management": 5,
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


def _extract_role_focused_body(body_text: str) -> str:
    """Trim leading company pitch and trailing marketing/benefits boilerplate."""
    if not body_text:
        return ""
    trimmed = _LEADING_COMPANY_DESC_RE.sub("", body_text)
    cutoff = len(trimmed)
    if m_footer := _FOOTER_BOILERPLATE_RE.search(trimmed):
        if m_footer.start() >= 20:
            cutoff = min(cutoff, m_footer.start())
    if m_about := _TRAILING_ABOUT_BOILERPLATE_RE.search(trimmed):
        if m_about.start() >= 180:
            cutoff = min(cutoff, m_about.start())
    return trimmed[:cutoff].strip()


def _assess_technical_role(job: Job, role_body: str = "") -> tuple[bool, str]:
    """Contextually separate technical roles from recruiting/marketing/ops/finance."""
    title = (job.title or "").strip()
    if _PROTECTED_TECH_ROLE_RE.search(title):
        return True, f"Explicit technical role title matched ('{title}')"

    non_tech_hit = _NON_TECH_FUNCTION_RE.search(title)
    if non_tech_hit:
        return False, f"Non-technical role function detected ('{non_tech_hit.group(0)}')"

    if _TECH_TITLE_HINT_RE.search(title):
        return True, "Technical engineering keyword in title"

    if role_body:
        lead_match = re.search(
            r"(?:looking for|seeking|hiring)\s+(?:a|an)\s+([^.;\n]{3,80})",
            role_body[:400],
            re.IGNORECASE,
        )
        if lead_match and (body_non_tech := _NON_TECH_FUNCTION_RE.search(lead_match.group(1))):
            return False, f"Non-technical role function detected in role summary ('{body_non_tech.group(0)}')"

    method = getattr(job, "role_classification_method", "unknown") or "unknown"
    conf = getattr(job, "role_classification_confidence", "Low") or "Low"
    if job.role_family not in {"Other Technical Roles", "BUSINESS_TECHNOLOGY_ANALYSIS"} and (
        method in {"ALIAS_EXACT", "ALIAS_PARTIAL"} or conf in {"High", "Medium"}
    ):
        return True, f"Taxonomy role family '{job.role_family}' ({conf}/{method})"

    return True, "No non-technical exclusion signal in title"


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

    if include_remote_global and job.remote_eligibility in {"REMOTE_GLOBAL", "REMOTE_GLOBAL_UNVERIFIED"}:
        return True, 18, "Global remote role"

    return False, 0, None


def _resolve_effective_experience(
    job: Job,
    body_text: str,
) -> tuple[str, float | None, str | None]:
    """Resolve experience level using explicit DB fields first, then description extraction."""
    db_level = job.experience_level or "UNKNOWN"
    db_min = float(job.min_experience_years) if job.min_experience_years is not None else None
    if db_level != "UNKNOWN":
        return db_level, db_min, None

    if not body_text:
        return db_level, db_min, None

    norm_lvl, min_yrs, _, exp_prov = normalize_experience_level(job.title or "", body_text)
    if norm_lvl.value != "UNKNOWN":
        return norm_lvl.value, min_yrs if min_yrs is not None else db_min, exp_prov.reason
    return db_level, db_min, None


def _derive_employment_category(
    job: Job,
    effective_exp_level: str,
    effective_min_exp: float | None,
) -> EmploymentCategory:
    """Map DB fields + title into distinct candidate-facing employment categories."""
    title = job.title or ""
    emp = job.employment_type or "UNKNOWN"

    if emp == "CONTRACT":
        return EmploymentCategory.CONTRACT
    if emp == "APPRENTICESHIP":
        return EmploymentCategory.APPRENTICESHIP

    has_intern_title = bool(re.search(r"\b(?:intern|interns|internship|co-?op)\b", title, re.I))
    if has_intern_title or (emp == "INTERNSHIP" and not _NEW_GRAD_TITLE_RE.search(title)):
        return EmploymentCategory.INTERNSHIP

    if (
        effective_exp_level in {"MID_LEVEL", "SENIOR"}
        or (effective_min_exp is not None and effective_min_exp > 2.0)
        or _SENIOR_TITLE_RE.search(title)
    ):
        return EmploymentCategory.EXPERIENCED_FULL_TIME

    if effective_exp_level == "GRADUATE" or _NEW_GRAD_TITLE_RE.search(title):
        return EmploymentCategory.NEW_GRAD_FULL_TIME

    if effective_exp_level in {"FRESHER", "ENTRY_LEVEL"} or re.search(
        r"\b(?:fresher|freshers|junior|jr\.?|trainee|entry[\s-]level)\b", title, re.I
    ):
        return EmploymentCategory.FRESHER_FULL_TIME

    return EmploymentCategory.UNKNOWN


def _evaluate_experience_bucket(
    job: Job,
    profile: CandidateProfile,
    body_text: str,
    *,
    include_unknown_exp: bool,
) -> tuple[MatchBucket, int, str, float | None, list[str], list[str]]:
    """Run hard experience & seniority gate before suitability scoring."""
    title = job.title or ""
    reasons: list[str] = []
    exclusions: list[str] = []

    effective_level, min_exp, fallback_reason = _resolve_effective_experience(job, body_text)

    if effective_level in {"SENIOR", "MID_LEVEL"}:
        exclusions.append(f"experience_level_{effective_level.lower()}")
        return MatchBucket.EXCLUDED, 0, effective_level, min_exp, reasons, exclusions

    if min_exp is not None and min_exp > 2.0:
        exclusions.append("min_experience_exceeds_2y")
        return MatchBucket.EXCLUDED, 0, effective_level, min_exp, reasons, exclusions

    if _SENIOR_TITLE_RE.search(title):
        exclusions.append("senior_or_lead_title")
        return MatchBucket.EXCLUDED, 0, effective_level, min_exp, reasons, exclusions

    if _PHD_TITLE_RE.search(title) and not _NON_PHD_DEGREE_HINT_RE.search(title):
        exclusions.append("phd_only_title")
        return MatchBucket.EXCLUDED, 0, effective_level, min_exp, reasons, exclusions

    first_body_line = next((ln.strip() for ln in body_text.splitlines() if ln.strip()), "")
    if (
        first_body_line
        and len(first_body_line) <= 60
        and not _EARLY_CAREER_TITLE_RE.search(title)
        and _SENIOR_TITLE_RE.search(first_body_line)
    ):
        exclusions.append("senior_or_lead_title")
        return MatchBucket.EXCLUDED, 0, effective_level, min_exp, reasons, exclusions

    title_exp_match = _EXPLICIT_TITLE_EXPERIENCE_RE.search(title)
    if title_exp_match and int(title_exp_match.group(1) or title_exp_match.group(2)) > 2:
        exclusions.append("min_experience_exceeds_2y")
        return MatchBucket.EXCLUDED, 0, effective_level, min_exp, reasons, exclusions

    if effective_level == "UNKNOWN" and min_exp is None and (
        _SPELLED_EXP_OVER_2_RE.search(title)
        or (body_text and _SPELLED_EXP_OVER_2_RE.search(body_text))
    ):
        exclusions.append("min_experience_exceeds_2y")
        return MatchBucket.EXCLUDED, 0, effective_level, min_exp, reasons, exclusions

    preferred_emp = {e.value for e in profile.employment_preferences}
    if job.employment_type not in {"UNKNOWN", *preferred_emp}:
        exclusions.append(f"employment_type_{job.employment_type.lower()}")
        return MatchBucket.EXCLUDED, 0, effective_level, min_exp, reasons, exclusions

    preferred_exp = {e.value for e in profile.experience_preferences}
    has_early_title = bool(_EARLY_CAREER_TITLE_RE.search(title))
    has_likely_entry_title = bool(_LIKELY_ENTRY_TITLE_RE.search(title))
    is_intern_or_apprentice = job.employment_type in {"INTERNSHIP", "APPRENTICESHIP"}
    is_preferred_exp = effective_level in preferred_exp
    is_fresher_eligible = job.fresher_eligible == "ELIGIBLE"

    if is_intern_or_apprentice or is_preferred_exp or has_early_title or is_fresher_eligible:
        if is_intern_or_apprentice or effective_level in {
            "INTERNSHIP",
            "STUDENT",
            "GRADUATE",
            "FRESHER",
        }:
            points = 30
        elif effective_level == "ENTRY_LEVEL" or (min_exp is not None and min_exp <= 2.0):
            points = 26
        else:
            points = 24
        if is_intern_or_apprentice:
            reasons.append(f"Employment type: {job.employment_type}")
        if is_preferred_exp:
            reasons.append(f"Experience level: {effective_level}")
        if fallback_reason:
            reasons.append(fallback_reason)
        if has_early_title and not (is_intern_or_apprentice or is_preferred_exp):
            reasons.append("Early-career title signal")
        return MatchBucket.ELIGIBLE_EARLY_CAREER, points, effective_level, min_exp, reasons, exclusions

    if has_likely_entry_title:
        reasons.append("Likely entry-level role title signal (YOE omitted on posting)")
        return MatchBucket.LIKELY_ENTRY_TITLE, 22, effective_level, min_exp, reasons, exclusions

    unknown_points = 12 if (min_exp is not None and min_exp <= 1.0) else 10
    if include_unknown_exp:
        reasons.append("Experience level unspecified (UNKNOWN); verify level before applying")
    else:
        exclusions.append("unknown_experience_excluded")
    return MatchBucket.UNKNOWN_EXPERIENCE, unknown_points, effective_level, min_exp, reasons, exclusions


def _compute_freshness(
    job: Job,
    as_of: datetime,
    freshness_policy: FreshnessPolicyConfig | None = None,
) -> tuple[float | None, FreshnessStatus, str | None]:
    from intern_tracker.services.lifecycle_service import classify_freshness_from_dates

    age_days, label, source = classify_freshness_from_dates(
        posted_at=getattr(job, "posted_at", None),
        published_at=job.published_at,
        source_updated_at=getattr(job, "source_updated_at", None),
        first_seen_at=getattr(job, "first_seen_at", None),
        last_seen_at=getattr(job, "last_seen_at", None),
        as_of=as_of,
        policy=freshness_policy,
    )
    return age_days, FreshnessStatus(label), source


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
    as_of: datetime | None = None,
    freshness_policy: FreshnessPolicyConfig | None = None,
    _compiled_matchers: list[tuple[str, str, re.Pattern[str]]] | None = None,
) -> JobMatchResult:
    """Evaluate hard eligibility first, then score suitability for a Job against CandidateProfile."""
    title = job.title or ""
    reasons: list[str] = []
    eval_time = as_of or datetime.now(timezone.utc)

    apply_url = job.application_url or job.job_url or job.canonical_url or job.source_url
    display_location = job.normalized_location or job.location
    body_raw = job.description_text or job.description or ""
    role_body = _extract_role_focused_body(body_raw)
    age_days, freshness, freshness_source = _compute_freshness(
        job, eval_time, freshness_policy=freshness_policy
    )
    lifecycle_state = getattr(job, "lifecycle_state", None) or (
        "CLOSED" if (not job.is_active or job.status in {"CLOSED", "EXPIRED"}) else "OPEN"
    )
    is_evergreen = bool(_EVERGREEN_TITLE_RE.search(title))
    is_tech_role, tech_reason = _assess_technical_role(job, role_body)

    def _excluded_result(
        reason_codes: list[str],
        *,
        bucket: MatchBucket = MatchBucket.EXCLUDED,
        effective_exp_level: str = job.experience_level,
        effective_min_exp: float | None = (
            float(job.min_experience_years) if job.min_experience_years is not None else None
        ),
        emp_cat: EmploymentCategory = EmploymentCategory.UNKNOWN,
    ) -> JobMatchResult:
        return JobMatchResult(
            job_id=str(job.id),
            company_id=str(job.company_id),
            company_name=company_name,
            title=title,
            canonical_role=job.canonical_role,
            role_family=job.role_family,
            employment_type=job.employment_type,
            employment_category=emp_cat,
            experience_level=effective_exp_level,
            min_experience_years=effective_min_exp,
            location=display_location,
            country=job.country,
            workplace_type=job.workplace_type,
            remote_eligibility=job.remote_eligibility,
            apply_url=apply_url,
            published_at=job.published_at,
            published_age_days=age_days,
            freshness_status=freshness,
            freshness_date_source=freshness_source,
            lifecycle_state=lifecycle_state,
            is_evergreen=is_evergreen,
            is_technical_role=is_tech_role,
            technical_classification_reason=tech_reason,
            eligible=False,
            bucket=bucket,
            tier=MatchTier.LOW,
            score=0,
            breakdown=ScoreBreakdown(),
            exclusion_reasons=reason_codes,
        )

    # --- Stage 1: Hard Eligibility Gates (zero score if any gate fails) ---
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

    if not include_non_tech and not is_tech_role:
        return _excluded_result(["non_tech_title"])

    bucket, exp_points, effective_exp_level, min_exp, exp_reasons, exp_exclusions = (
        _evaluate_experience_bucket(
            job,
            profile,
            body_raw,
            include_unknown_exp=include_unknown_exp,
        )
    )
    emp_category = _derive_employment_category(job, effective_exp_level, min_exp)

    if bucket == MatchBucket.EXCLUDED:
        return _excluded_result(
            exp_exclusions,
            bucket=MatchBucket.EXCLUDED,
            effective_exp_level=effective_exp_level,
            effective_min_exp=min_exp,
            emp_cat=emp_category,
        )
    if bucket == MatchBucket.UNKNOWN_EXPERIENCE and not include_unknown_exp:
        return _excluded_result(
            exp_exclusions,
            bucket=MatchBucket.UNKNOWN_EXPERIENCE,
            effective_exp_level=effective_exp_level,
            effective_min_exp=min_exp,
            emp_cat=emp_category,
        )
    reasons.extend(exp_reasons)

    # --- Stage 2: Suitability Scoring (relative fit ranking, NOT hiring probability) ---
    has_tech_title = bool(_PROTECTED_TECH_ROLE_RE.search(title) or _TECH_TITLE_HINT_RE.search(title))
    method = getattr(job, "role_classification_method", "unknown") or "unknown"
    conf = getattr(job, "role_classification_confidence", "Low") or "Low"

    role_points = _ROLE_FAMILY_SCORES.get(job.role_family, 6)
    if not is_tech_role:
        role_points = min(role_points, 4)
    elif job.role_family == "Other Technical Roles" and has_tech_title:
        role_points = 15
        reasons.append("Technical engineering keywords in job title")
    elif method == "DESCRIPTION_CUE" and conf == "Low" and not has_tech_title:
        role_points = min(role_points, 8)
        reasons.append(f"Low-confidence role family cue ({job.role_family}); capped alignment")
    elif job.role_family in {
        "AI_ML",
        "AI & Machine Learning",
        "SOFTWARE_ENGINEERING",
        "Software Engineering",
        "DATA_ENGINEERING_ANALYTICS",
        "Data Engineering & Analytics",
        "CLOUD_INFRASTRUCTURE",
        "CLOUD_INFRASTRUCTURE_PLATFORM",
        "DEVOPS_RELIABILITY",
        "Infrastructure, Cloud & Platform",
        "SOLUTIONS_FORWARD_DEPLOYED",
    }:
        reasons.append(f"Role family aligned: {job.role_family}")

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
    full_text = f"{meta_text}\n{role_body}"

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
    if not is_tech_role:
        skill_points = min(skill_points, 8)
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
        employment_category=emp_category,
        experience_level=effective_exp_level,
        min_experience_years=min_exp,
        location=display_location,
        country=job.country,
        workplace_type=job.workplace_type,
        remote_eligibility=job.remote_eligibility,
        apply_url=apply_url,
        published_at=job.published_at,
        published_age_days=age_days,
        freshness_status=freshness,
        freshness_date_source=freshness_source,
        lifecycle_state=lifecycle_state,
        is_evergreen=is_evergreen,
        is_technical_role=is_tech_role,
        technical_classification_reason=tech_reason,
        eligible=True,
        bucket=bucket,
        tier=tier,
        score=total_score,
        breakdown=breakdown,
        matched_skills=matched_skills,
        matched_skill_count=unique_count,
        reasons=reasons,
        exclusion_reasons=[],
    )


def match_jobs(
    jobs_with_companies: Iterable[tuple[Job, str]],
    profile: CandidateProfile | None = None,
    *,
    include_unknown_exp: bool = False,
    include_non_tech: bool = False,
    include_remote_global: bool = False,
    max_age_days: int | None = None,
    freshness_filter: set[FreshnessStatus] | None = None,
    exclude_stale: bool = False,
    exclude_evergreen: bool = False,
    min_score: int = 0,
    company_filter: str | None = None,
    role_family_filter: str | None = None,
    limit: int | None = None,
    as_of: datetime | None = None,
    freshness_policy: FreshnessPolicyConfig | None = None,
    collapse_variants: bool = False,
) -> MatchingReport:
    """Evaluate and rank an iterable of (Job, company_name) pairs."""
    active_profile = profile or get_candidate_profile()
    active_freshness = freshness_policy or get_automation_config().freshness
    compiled = _compile_skill_matchers(active_profile)
    eval_time = as_of or datetime.now(timezone.utc)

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
            as_of=eval_time,
            freshness_policy=active_freshness,
            _compiled_matchers=compiled,
        )

        if result.eligible and exclude_evergreen and result.is_evergreen:
            result = result.model_copy(
                update={
                    "eligible": False,
                    "bucket": MatchBucket.EXCLUDED,
                    "tier": MatchTier.LOW,
                    "score": 0,
                    "breakdown": ScoreBreakdown(),
                    "exclusion_reasons": ["evergreen_excluded"],
                }
            )
        if (
            result.eligible
            and max_age_days is not None
            and result.published_age_days is not None
            and result.published_age_days > max_age_days
        ):
            result = result.model_copy(
                update={
                    "eligible": False,
                    "bucket": MatchBucket.EXCLUDED,
                    "tier": MatchTier.LOW,
                    "score": 0,
                    "breakdown": ScoreBreakdown(),
                    "exclusion_reasons": ["stale_posting_excluded"],
                }
            )
        if result.eligible and exclude_stale and result.freshness_status == FreshnessStatus.STALE:
            result = result.model_copy(
                update={
                    "eligible": False,
                    "bucket": MatchBucket.EXCLUDED,
                    "tier": MatchTier.LOW,
                    "score": 0,
                    "breakdown": ScoreBreakdown(),
                    "exclusion_reasons": ["stale_freshness_excluded"],
                }
            )

        if not result.eligible:
            excluded_count += 1
            for reason in result.exclusion_reasons:
                exclusion_summary[reason] = exclusion_summary.get(reason, 0) + 1
            continue

        if freshness_filter and result.freshness_status not in freshness_filter:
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

    # Annotate legitimate multi-location variants non-destructively
    def _normalize_group_title(raw_title: str) -> str:
        cleaned = re.sub(
            r"\s*[-–|]\s*(?:bengaluru|bangalore|hyderabad|pune|chennai|mumbai|gurugram|gurgaon|noida|delhi|kolkata|india)\b.*$",
            "",
            raw_title.strip(),
            flags=re.I,
        )
        cleaned = re.sub(
            r"\s*\((?:bengaluru|bangalore|hyderabad|pune|chennai|mumbai|gurugram|gurgaon|noida|delhi|india)[^)]*\)\s*$",
            "",
            cleaned,
            flags=re.I,
        )
        return re.sub(r"\s+", " ", cleaned).strip().lower()

    freshness_order = {
        FreshnessStatus.FRESH: 0,
        FreshnessStatus.RECENT: 1,
        FreshnessStatus.AGING: 2,
        FreshnessStatus.STALE: 3,
        FreshnessStatus.UNKNOWN: 4,
    }

    loc_groups: dict[tuple[str, str], list[JobMatchResult]] = defaultdict(list)
    for res in eligible_results:
        norm_group = _normalize_group_title(res.title)
        res.canonical_group_title = norm_group
        loc_groups[(res.company_id, norm_group)].append(res)

    multi_loc_group_count = sum(1 for grp in loc_groups.values() if len(grp) > 1)
    collapsed_results: list[JobMatchResult] = []
    for grp in loc_groups.values():
        grp.sort(
            key=lambda item: (
                -item.score,
                freshness_order.get(item.freshness_status, 4),
                -item.matched_skill_count,
                -_sort_published_at(item.published_at),
            )
        )
        if len(grp) > 1:
            all_locs = [g.location or g.country or g.remote_eligibility for g in grp]
            url_map = {
                (g.location or g.country or g.remote_eligibility): g.apply_url
                for g in grp
                if g.apply_url and (g.location or g.country or g.remote_eligibility)
            }
            for g in grp:
                own_loc = g.location or g.country or g.remote_eligibility
                others = sorted({loc for loc in all_locs if loc and loc != own_loc})
                g.location_variant_count = len(grp)
                g.alternate_locations = others
                g.alternate_apply_urls = url_map
        collapsed_results.append(grp[0])

    output_results = collapsed_results if collapse_variants else eligible_results
    early_career_count = sum(1 for r in output_results if r.bucket == MatchBucket.ELIGIBLE_EARLY_CAREER)
    likely_entry_count = sum(1 for r in output_results if r.bucket == MatchBucket.LIKELY_ENTRY_TITLE)
    unknown_exp_count = sum(1 for r in output_results if r.bucket == MatchBucket.UNKNOWN_EXPERIENCE)

    freshness_summary: dict[str, int] = {}
    evergreen_count = 0
    for res in output_results:
        freshness_summary[res.freshness_status.value] = (
            freshness_summary.get(res.freshness_status.value, 0) + 1
        )
        if res.is_evergreen:
            evergreen_count += 1

    output_results.sort(
        key=lambda item: (
            -item.score,
            -item.matched_skill_count,
            -_sort_published_at(item.published_at),
            item.company_name.lower(),
            item.title.lower(),
        )
    )

    ranked = output_results[:limit] if limit is not None and limit >= 0 else output_results

    return MatchingReport(
        profile_version=active_profile.profile_version,
        total_jobs_evaluated=total_evaluated,
        india_or_remote_jobs=india_or_remote,
        eligible_count=len(output_results),
        early_career_count=early_career_count,
        likely_entry_count=likely_entry_count,
        unknown_experience_count=unknown_exp_count,
        excluded_count=excluded_count,
        evergreen_count=evergreen_count,
        multi_location_groups=multi_loc_group_count,
        freshness_summary=freshness_summary,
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
    max_age_days: int | None = None,
    freshness_filter: set[FreshnessStatus] | None = None,
    exclude_stale: bool = False,
    exclude_evergreen: bool = False,
    min_score: int = 0,
    company_filter: str | None = None,
    role_family_filter: str | None = None,
    limit: int | None = None,
    as_of: datetime | None = None,
    freshness_policy: FreshnessPolicyConfig | None = None,
    collapse_variants: bool = False,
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
        max_age_days=max_age_days,
        freshness_filter=freshness_filter,
        exclude_stale=exclude_stale,
        exclude_evergreen=exclude_evergreen,
        min_score=min_score,
        company_filter=company_filter,
        role_family_filter=role_family_filter,
        limit=limit,
        as_of=as_of,
        freshness_policy=freshness_policy,
        collapse_variants=collapse_variants,
    )
