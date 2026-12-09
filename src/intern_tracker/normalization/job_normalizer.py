"""End-to-end deterministic job normalizer (offline; no DB, HTTP, or eligibility ranking)."""

from __future__ import annotations

from datetime import datetime

from intern_tracker.normalization.deduplication import (
    compute_content_hash,
    compute_deduplication_decision,
)
from intern_tracker.normalization.employment_normalizer import (
    normalize_employment_type,
    normalize_experience_level,
)
from intern_tracker.normalization.location_normalizer import normalize_location
from intern_tracker.normalization.schemas import (
    FieldProvenance,
    NormalizedJob,
    ProvenanceSourceType,
    RawJobInput,
)
from intern_tracker.normalization.title_normalizer import clean_description_html, normalize_title
from intern_tracker.taxonomy import classify_role


def _parse_optional_datetime(
    val: datetime | str | None, field_name: str, warnings: list[str]
) -> datetime | None:
    if val is None or val == "":
        return None
    if isinstance(val, datetime):
        return val
    try:
        return datetime.fromisoformat(str(val).strip().replace("Z", "+00:00"))
    except ValueError:
        warnings.append(f"Could not parse {field_name} datetime: {val!r}")
        return None


def normalize_job(raw: RawJobInput) -> NormalizedJob:
    """Transform a raw job payload into a deterministic NormalizedJob with full provenance."""
    warnings: list[str] = []
    source_provider = (raw.source_provider or "").strip() or "Unknown"
    source_scope = (raw.source_scope or "").strip() or "default"
    original_title = raw.original_title if raw.original_title is not None else ""
    if not original_title.strip():
        warnings.append("Missing or blank original_title")

    norm_title, title_prov = normalize_title(original_title)
    description_text = clean_description_html(raw.original_description)

    # Role classification via Checkpoint 2 deterministic classifier
    role_res = classify_role(original_title, description_text or None)

    # Independent employment & experience normalization
    emp_type, emp_prov = normalize_employment_type(
        norm_title or original_title,
        description_text,
        raw.employment_type_raw,
    )
    exp_level, min_yrs, max_yrs, exp_prov = normalize_experience_level(
        norm_title or original_title,
        description_text,
        raw.experience_raw,
    )

    # Location & separated workplace / remote eligibility
    norm_loc, loc_prov = normalize_location(
        raw.original_location,
        description_text=description_text,
        raw_workplace=raw.workplace_raw,
    )

    content_hash = compute_content_hash(
        norm_title,
        description_text,
        norm_loc.formatted_location or raw.original_location,
    )
    dedup_decision = compute_deduplication_decision(
        company_id=raw.company_id,
        source_provider=source_provider,
        connector_name=raw.connector_name,
        source_board_identifier=raw.source_board_identifier,
        source_scope=source_scope,
        external_job_id=raw.external_job_id,
        original_job_url=raw.original_job_url,
        normalized_title=norm_title,
        formatted_location=norm_loc.formatted_location or raw.original_location,
        content_hash=content_hash,
    )

    published_at = _parse_optional_datetime(raw.published_at, "published_at", warnings)
    deadline = _parse_optional_datetime(raw.application_deadline, "application_deadline", warnings)

    if min_yrs is not None or max_yrs is not None:
        exp_years_prov = FieldProvenance(
            value={"min_years": min_yrs, "max_years": max_yrs},
            source_type=ProvenanceSourceType.EXPLICIT,
            evidence=exp_prov.evidence,
            reason=f"Extracted numeric experience bounds ({min_yrs} to {max_yrs} years)",
        )
    else:
        exp_years_prov = FieldProvenance(
            value={"min_years": None, "max_years": None},
            source_type=ProvenanceSourceType.UNKNOWN,
            evidence=exp_prov.evidence,
            reason=(
                exp_prov.reason
                if "Conflicting" in exp_prov.reason
                else "No numeric experience bounds stated in posting"
            ),
        )

    if dedup_decision.canonical_url is not None:
        url_exact = dedup_decision.canonical_url == (raw.original_job_url or "").strip()
        canon_url_prov = FieldProvenance(
            value=dedup_decision.canonical_url,
            source_type=ProvenanceSourceType.EXPLICIT if url_exact else ProvenanceSourceType.INFERRED,
            evidence=raw.original_job_url,
            reason=(
                "Canonical URL matches supplied job URL"
                if url_exact
                else "Normalized scheme/host/path and stripped tracking parameters from supplied job URL"
            ),
        )
    else:
        canon_url_prov = FieldProvenance(
            value=None,
            source_type=ProvenanceSourceType.UNKNOWN,
            evidence=raw.original_job_url or None,
            reason="No valid HTTP/HTTPS job URL supplied",
        )

    provenance: dict[str, FieldProvenance] = {
        "normalized_title": title_prov,
        "role_classification": FieldProvenance(
            value={
                "role_family": role_res.role_family,
                "canonical_role": role_res.canonical_role,
                "confidence": role_res.confidence,
            },
            source_type=(
                ProvenanceSourceType.UNKNOWN
                if role_res.confidence == "UNKNOWN"
                else ProvenanceSourceType.INFERRED
            ),
            evidence=", ".join(role_res.matched_aliases or role_res.matched_cues) or None,
            reason=role_res.explanation,
        ),
        "employment_type": emp_prov,
        "experience_level": exp_prov,
        "experience_years": exp_years_prov,
        "canonical_url": canon_url_prov,
        **loc_prov,
    }

    extraction_meta = {
        **raw.extraction_metadata,
        "normalizer_version": "1.0",
        "role_classification_method": role_res.classification_method,
        "deduplication_method": dedup_decision.method.value,
        "db_workplace_type": norm_loc.db_workplace_type,
        "db_remote_eligibility": norm_loc.db_remote_eligibility,
    }

    return NormalizedJob(
        company_id=raw.company_id,
        source_provider=source_provider,
        connector_name=raw.connector_name,
        source_board_identifier=raw.source_board_identifier,
        source_scope=source_scope,
        external_job_id=raw.external_job_id,
        original_job_url=raw.original_job_url,
        application_url=raw.application_url,
        source_url=raw.source_url,
        canonical_url=dedup_decision.canonical_url,
        original_title=original_title,
        normalized_title=norm_title,
        canonical_role=role_res.canonical_role,
        role_family=role_res.role_family,
        specializations=list(role_res.specializations),
        role_classification_confidence=role_res.confidence,
        role_classification_method=role_res.classification_method,
        original_description=raw.original_description,
        description_text=description_text,
        department=raw.department,
        team=raw.team,
        category=raw.category,
        employment_type=emp_type,
        experience_level=exp_level,
        min_experience_years=min_yrs,
        max_experience_years=max_yrs,
        workplace_type=norm_loc.workplace_type,
        normalized_location=norm_loc,
        remote_eligibility=norm_loc.remote_eligibility,
        published_at=published_at,
        application_deadline=deadline,
        raw_payload=dict(raw.raw_payload),
        field_provenance=provenance,
        extraction_metadata=extraction_meta,
        content_hash=content_hash,
        deduplication_key=dedup_decision.deduplication_key,
        deduplication_decision=dedup_decision,
        normalization_warnings=warnings,
    )
