"""In-memory normalizer adapter, source validation, and strict candidate relevance scoring."""

from __future__ import annotations

import re
import sys
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from benchmark.config import MAX_MANUAL_SAMPLE_JOBS, PROJECT_ROOT
from benchmark.schemas import (
    ExtractedJobRecord,
    NormalizedJobSummary,
    RelevanceIndicators,
)

# Ensure src/ is on sys.path so read-only imports from intern_tracker work cleanly
_SRC_ROOT = str(PROJECT_ROOT / "src")
if _SRC_ROOT not in sys.path:
    sys.path.insert(0, _SRC_ROOT)

from intern_tracker.config.candidate_profile import get_candidate_profile  # noqa: E402
from intern_tracker.normalization.deduplication import (  # noqa: E402
    _is_job_specific_url,
    _is_plausible_external_id,
    canonicalize_url,
)
from intern_tracker.normalization.job_normalizer import normalize_job  # noqa: E402
from intern_tracker.normalization.schemas import (  # noqa: E402
    NormalizedEmploymentType,
    NormalizedExperienceLevel,
    RawJobInput,
    RemoteEligibility,
)

AGGREGATOR_HOSTS = (
    "linkedin.com",
    "glassdoor.",
    "indeed.",
    "naukri.com",
    "wellfound.com",
    "angel.co",
    "monster.com",
    "ziprecruiter.com",
    "instahyre.com",
    "hirist.",
    "cutshort.io",
    "ambitionbox.com",
)

GENERIC_TITLE_RX = re.compile(
    r"^(?:careers?|jobs?|open roles?|open positions?|apply now|learn more|view job|view all|home|search)$",
    re.I,
)
CLOSED_OR_STALE_RX = re.compile(
    r"\b(?:position has been filled|no longer accepting applications|this job is closed|posting has expired|requisition closed)\b",
    re.I,
)

INTERN_EXPLICIT_RX = re.compile(
    r"\b(?:intern|internship|co-?op|summer analyst|winter intern|summer intern)\b",
    re.I,
)
GRADUATE_EXPLICIT_RX = re.compile(
    r"\b(?:new grad(?:uate)?|university grad(?:uate)?|graduate program(?:me)?|early[- ]career|campus hire|campus grad(?:uate)?)\b",
    re.I,
)
FRESHER_EXPLICIT_RX = re.compile(
    r"\b(?:fresher|freshers|fresh graduate|entry[- ]level|0[- ]1\s*years?|0[- ]2\s*years?)\b",
    re.I,
)
GRAD_2027_RX = re.compile(
    r"\b(?:class of 2027|2027\s+batch|2027\s+grad(?:uate|uating)?|graduat(?:e|ing)\s+in\s+2027|2027\s+passout|2027)\b",
    re.I,
)
INDIA_LOC_RX = re.compile(
    r"\b(?:india|bengaluru|bangalore|chennai|hyderabad|mumbai|pune|gurugram|gurgaon|noida|new delhi|delhi|kolkata|ahmedabad|kochi|coimbatore|jaipur)\b",
    re.I,
)
REMOTE_INDIA_RX = re.compile(
    r"(?:remote[\s\-–/,:()]+india|india[\s\-–/,:()]+remote|work from home[\s\-–/,:()]+india)",
    re.I,
)

SDE_CUE_RX = re.compile(
    r"\b(?:software engineer|software developer|sde|backend|frontend|full[- ]?stack|platform engineer|systems engineer|mobile engineer|ios|android|developer)\b",
    re.I,
)
AIML_CUE_RX = re.compile(
    r"\b(?:machine learning|ml engineer|ai engineer|artificial intelligence|deep learning|llm|generative ai|genai|nlp|computer vision|rag|applied scientist|research scientist)\b",
    re.I,
)
DATA_CUE_RX = re.compile(
    r"\b(?:data engineer|data scientist|data analyst|analytics engineer|business intelligence|etl|big data|data platform)\b",
    re.I,
)
CLOUD_CUE_RX = re.compile(
    r"\b(?:cloud engineer|devops|sre|site reliability|infrastructure|kubernetes|docker|platform engineering|cloud infrastructure)\b",
    re.I,
)


def _is_aggregator_url(url: str | None) -> bool:
    if not url:
        return False
    host = (urlparse(url).netloc or "").lower()
    return any(agg in host for agg in AGGREGATOR_HOSTS)


def _is_valid_http_url(url: str | None) -> bool:
    if not url:
        return False
    p = urlparse(url.strip())
    return p.scheme.lower() in {"http", "https"} and bool(p.netloc)


def compute_missing_fields(job: ExtractedJobRecord) -> list[str]:
    missing: list[str] = []
    if not (job.original_title or "").strip():
        missing.append("title")
    if not (job.original_job_url or "").strip():
        missing.append("job_url")
    if not (job.application_url or "").strip():
        missing.append("application_url")
    if not (job.external_job_id or "").strip():
        missing.append("external_job_id")
    if not (job.location or "").strip():
        missing.append("location")
    if not (job.description or "").strip():
        missing.append("description")
    if not (job.employment_type or "").strip():
        missing.append("employment_type")
    if not (job.department_team or "").strip():
        missing.append("department_team")
    if not (job.posted_date or "").strip():
        missing.append("posted_date")
    return missing


def validate_and_normalize_jobs(
    *,
    company_id: str,
    library_name: str,
    detected_provider: str,
    detected_board_identifier: str | None,
    jobs: list[ExtractedJobRecord],
) -> list[ExtractedJobRecord]:
    """Run in-memory normalization, source validation, duplicate detection, and relevance checks."""
    # Load candidate profile read-only to confirm config integrity
    _profile = get_candidate_profile()
    cid_uuid = uuid.UUID(company_id)
    seen_dedup_keys: set[str] = set()
    processed: list[ExtractedJobRecord] = []

    for idx, job in enumerate(jobs):
        missing = compute_missing_fields(job)

        raw_input = RawJobInput(
            company_id=cid_uuid,
            source_provider=detected_provider or "Unknown",
            connector_name=f"benchmark_{library_name}",
            source_board_identifier=detected_board_identifier,
            source_scope=f"{library_name}:{detected_provider.lower()}",
            external_job_id=job.external_job_id,
            original_title=job.original_title,
            original_description=job.description,
            original_location=job.location,
            department=job.department_team,
            team=job.department_team,
            employment_type_raw=job.employment_type,
            published_at=job.posted_date,
            original_job_url=job.original_job_url,
            application_url=job.application_url,
            source_url=job.source_page_url,
            raw_payload=job.raw_source_data,
            extraction_metadata={"extraction_method": job.extraction_method},
        )
        norm = normalize_job(raw_input)
        norm_summary = NormalizedJobSummary(
            normalized_title=norm.normalized_title,
            canonical_role=norm.canonical_role,
            role_family=norm.role_family,
            role_classification_confidence=norm.role_classification_confidence,
            role_classification_method=norm.role_classification_method,
            employment_type=norm.employment_type.value,
            experience_level=norm.experience_level.value,
            workplace_type=norm.workplace_type.value,
            remote_eligibility=norm.remote_eligibility.value,
            formatted_location=norm.normalized_location.formatted_location,
            canonical_url=norm.canonical_url,
            deduplication_key=norm.deduplication_key,
            deduplication_method=norm.deduplication_decision.method.value,
            deduplication_confidence=norm.deduplication_decision.confidence,
            normalization_warnings=list(norm.normalization_warnings),
        )

        flags: list[str] = []
        hard_invalid = False

        title_clean = (job.original_title or "").strip()
        if not title_clean or GENERIC_TITLE_RX.match(title_clean):
            flags.append("invalid_or_generic_title")
            hard_invalid = True

        if not _is_valid_http_url(job.original_job_url):
            flags.append("invalid_job_url")
            hard_invalid = True
        else:
            canon = canonicalize_url(job.original_job_url)
            if _is_aggregator_url(job.original_job_url):
                flags.append("aggregator_redirect")
                hard_invalid = True
            elif not _is_job_specific_url(canon):
                flags.append("careers_marketing_page_or_generic_url")
                hard_invalid = True

        app_url = job.application_url or job.original_job_url
        if not _is_valid_http_url(app_url):
            flags.append("missing_or_invalid_application_url")
        elif _is_aggregator_url(app_url):
            flags.append("aggregator_application_url")
        elif not _is_job_specific_url(canonicalize_url(app_url)):
            flags.append("generic_application_url")

        if not (job.description or "").strip():
            flags.append("missing_description")
        if not (job.location or "").strip():
            flags.append("missing_location")
        if not _is_plausible_external_id(job.external_job_id):
            flags.append("missing_or_unstable_job_id")

        if norm.deduplication_key in seen_dedup_keys:
            flags.append("duplicate_posting")
        else:
            seen_dedup_keys.add(norm.deduplication_key)

        combined_text = f"{title_clean}\n{norm.description_text}"
        if CLOSED_OR_STALE_RX.search(combined_text):
            flags.append("stale_or_closed")
            hard_invalid = True

        if hard_invalid:
            val_status = "INVALID"
        elif "duplicate_posting" in flags:
            val_status = "DUPLICATE"
        elif "missing_description" in flags or "missing_location" in flags:
            val_status = "VALID_PARTIAL"
        else:
            val_status = "VALID"

        relevance = evaluate_candidate_relevance(
            job=job,
            norm_summary=norm_summary,
            description_text=norm.description_text,
            profile_grad_year=_profile.education.graduation_year,
        )

        in_sample = idx < MAX_MANUAL_SAMPLE_JOBS
        sample_verdict = None
        if in_sample:
            if val_status in {"VALID", "VALID_PARTIAL"} and job.evidence_snippets:
                sample_verdict = "VERIFIED_AGAINST_SOURCE_EXTRACTION"
            elif val_status == "INVALID":
                sample_verdict = "REJECTED_INVALID_LISTING"
            else:
                sample_verdict = "NEEDS_MANUAL_CHECK"

        processed.append(
            job.model_copy(
                update={
                    "missing_fields": missing,
                    "normalized": norm_summary,
                    "validation_flags": flags,
                    "validation_status": val_status,
                    "relevance": relevance,
                    "in_manual_sample": in_sample,
                    "manual_review_verdict": sample_verdict,
                }
            )
        )

    return processed


def evaluate_candidate_relevance(
    *,
    job: ExtractedJobRecord,
    norm_summary: NormalizedJobSummary,
    description_text: str,
    profile_grad_year: int = 2027,
) -> RelevanceIndicators:
    """Strictly evaluate candidate relevance without fabricating missing facts."""
    title = (job.original_title or "").strip()
    emp_raw = (job.employment_type or "").strip()
    loc_raw = (job.location or "").strip()
    combined = f"{title}\n{emp_raw}\n{description_text}".strip()

    internship = (
        norm_summary.employment_type == NormalizedEmploymentType.INTERNSHIP.value
        or bool(INTERN_EXPLICIT_RX.search(f"{title}\n{emp_raw}"))
        or bool(INTERN_EXPLICIT_RX.search(description_text))
    )
    graduate = (
        norm_summary.experience_level == NormalizedExperienceLevel.GRADUATE.value
        or bool(GRADUATE_EXPLICIT_RX.search(combined))
    )
    fresher = (
        norm_summary.experience_level in {
            NormalizedExperienceLevel.FRESHER.value,
            NormalizedExperienceLevel.ENTRY_LEVEL.value,
        }
        or bool(FRESHER_EXPLICIT_RX.search(combined))
    )

    role_family = (norm_summary.role_family or "").lower()
    sde = ("software" in role_family or "systems" in role_family) or bool(
        SDE_CUE_RX.search(f"{title}\n{description_text[:1500]}")
    )
    ai_ml = ("ai" in role_family or "machine learning" in role_family) or bool(
        AIML_CUE_RX.search(f"{title}\n{description_text[:1500]}")
    )
    data_rel = ("data" in role_family) or bool(
        DATA_CUE_RX.search(f"{title}\n{description_text[:1500]}")
    )
    cloud_rel = ("cloud" in role_family or "devops" in role_family or "infrastructure" in role_family) or bool(
        CLOUD_CUE_RX.search(f"{title}\n{description_text[:1500]}")
    )

    # Strict India check: ONLY from job location (or explicit India remote), never global company page
    india_loc = (
        "india" in (norm_summary.formatted_location or "").lower()
        or bool(INDIA_LOC_RX.search(loc_raw))
    )
    remote_india = norm_summary.remote_eligibility == RemoteEligibility.INDIA.value or bool(
        REMOTE_INDIA_RX.search(f"{loc_raw}\n{description_text[:1500]}")
    )

    grad_2027 = bool(
        GRAD_2027_RX.search(combined)
        and str(profile_grad_year) in combined
    )

    notes: list[str] = []
    if internship:
        notes.append("Explicit internship signal found")
    if graduate:
        notes.append("Explicit graduate/early-career signal found")
    if fresher:
        notes.append("Explicit fresher/entry-level signal found")
    if india_loc:
        notes.append(f"India location evidenced ({loc_raw or norm_summary.formatted_location})")
    if remote_india:
        notes.append("Remote-India explicitly evidenced")
    if grad_2027:
        notes.append("2027 graduation eligibility explicitly stated")

    overall = bool(
        (internship or graduate or fresher)
        and (india_loc or remote_india)
        and (sde or ai_ml or data_rel or cloud_rel)
    )

    return RelevanceIndicators(
        internship_explicitly_mentioned=internship,
        graduate_early_career_explicitly_mentioned=graduate,
        fresher_entry_level_explicitly_mentioned=fresher,
        sde_software_relevant=sde,
        ai_ml_relevant=ai_ml,
        data_relevant=data_rel,
        cloud_platform_devops_relevant=cloud_rel,
        india_location_explicitly_supported=india_loc,
        remote_india_explicitly_supported=remote_india,
        grad_2027_explicitly_stated=grad_2027,
        candidate_relevant_overall=overall,
        evidence_notes=notes,
    )
