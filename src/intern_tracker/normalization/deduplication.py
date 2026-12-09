"""Conservative deterministic deduplication key and decision logic."""

from __future__ import annotations

import hashlib
import re
import uuid
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from intern_tracker.normalization.schemas import DeduplicationDecision, DeduplicationMethod

TRACKING_QUERY_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "utm_id",
    "ref",
    "source",
    "gh_src",
    "intlink",
    "inav",
    "fbclid",
    "gclid",
    "mc_cid",
    "mc_eid",
    "trk",
    "li_fat_id",
}

PAGINATION_NOISE_PARAMS = {"page", "sort", "order", "offset", "limit"}

GENERIC_CAREERS_PATHS = {
    "",
    "/",
    "/career",
    "/careers",
    "/job",
    "/jobs",
    "/company/careers",
    "/about/careers",
    "/join-us",
    "/joinus",
    "/work-with-us",
    "/open-roles",
    "/open-positions",
    "/openings",
    "/positions",
    "/opportunities",
    "/vacancies",
    "/all-jobs",
    "/careers/all-jobs",
    "/careers/open-positions",
    "/careers/openings",
    "/careers/search",
    "/jobs/search",
    "/jobs/all",
}

GENERIC_EXTERNAL_IDS = {
    "",
    "null",
    "none",
    "n/a",
    "na",
    "unknown",
    "tbd",
    "undefined",
    "test",
    "sample",
    "job",
    "default",
    "0",
    "-",
}

_LOCALE_PREFIX_RX = re.compile(r"^/(?:[a-z]{2}(?:[-_][a-z]{2})?)(?=/|$)", re.I)


def canonicalize_url(raw_url: str | None) -> str | None:
    """Normalize a job URL by lowercasing host/scheme and stripping tracking params."""
    if not raw_url or not isinstance(raw_url, str):
        return None
    url = raw_url.strip()
    if not url:
        return None
    parsed = urlparse(url)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return None

    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()
    collapsed_path = re.sub(r"/+", "/", parsed.path or "/")
    path = collapsed_path.rstrip("/") or "/"
    filtered_q = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in TRACKING_QUERY_PARAMS and not k.lower().startswith("utm_")
    ]
    filtered_q.sort(key=lambda kv: (kv[0].lower(), kv[1]))
    query = urlencode(filtered_q)
    return urlunparse((scheme, netloc, path, "", query, ""))


GENERIC_CAREERS_SUFFIXES = (
    "/career",
    "/careers",
    "/job",
    "/jobs",
    "/join-us",
    "/joinus",
    "/work-with-us",
    "/open-roles",
    "/open-positions",
    "/openings",
    "/positions",
    "/opportunities",
    "/vacancies",
    "/all-jobs",
    "/search",
)


def _strip_locale_prefix(path: str) -> str:
    stripped = _LOCALE_PREFIX_RX.sub("", path)
    if stripped != path:
        # Handle two-segment locale prefixes such as /us/en/careers
        stripped = _LOCALE_PREFIX_RX.sub("", stripped)
    return stripped or "/"


def _is_job_specific_url(canon_url: str | None) -> bool:
    if not canon_url:
        return False
    parsed = urlparse(canon_url)
    path = parsed.path.rstrip("/").lower() or "/"
    locale_stripped = _strip_locale_prefix(path).rstrip("/") or "/"
    query_keys = {k.lower() for k, _ in parse_qsl(parsed.query, keep_blank_values=False)}
    meaningful_query_keys = query_keys - PAGINATION_NOISE_PARAMS

    if not meaningful_query_keys and (
        path in GENERIC_CAREERS_PATHS
        or locale_stripped in GENERIC_CAREERS_PATHS
        or path.endswith(GENERIC_CAREERS_SUFFIXES)
    ):
        return False
    return True


def _is_plausible_external_id(ext_id: str | None) -> bool:
    if not ext_id:
        return False
    cleaned = ext_id.strip()
    if cleaned.lower() in GENERIC_EXTERNAL_IDS:
        return False
    return any(ch.isalnum() for ch in cleaned)


def compute_content_hash(
    normalized_title: str,
    description_text: str,
    normalized_location: str | None,
) -> str:
    """Compute SHA-256 hash of normalized job content for change detection."""
    payload = "|".join(
        [
            normalized_title.strip().lower(),
            (normalized_location or "").strip().lower(),
            description_text.strip().lower(),
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def compute_deduplication_decision(
    *,
    company_id: uuid.UUID,
    source_provider: str | None,
    connector_name: str,
    source_board_identifier: str | None,
    source_scope: str | None,
    external_job_id: str | None,
    original_job_url: str | None,
    normalized_title: str,
    formatted_location: str | None,
    content_hash: str,
) -> DeduplicationDecision:
    """Compute deterministic deduplication key following conservative precedence.

    Precedence:
      1. Stable external_job_id scoped by company + source identity.
      2. Job-specific canonical URL scoped by company.
      3. Fallback fingerprint including company, source identity, title, location, and content hash
         (never merges solely on title + location).
    """
    provider_norm = (source_provider or "").strip() or "Unknown"
    connector_norm = (connector_name or "").strip() or "unknown"
    board_norm = (source_board_identifier or "").strip() or None
    scope_norm = (source_scope or "").strip() or "default"
    ext_id_norm = (external_job_id or "").strip() or None
    canon_url = canonicalize_url(original_job_url)

    source_identity: dict[str, str | None] = {
        "company_id": str(company_id),
        "source_provider": provider_norm,
        "connector_name": connector_norm,
        "source_board_identifier": board_norm,
        "source_scope": scope_norm,
    }

    extra_limitations: list[str] = []
    if ext_id_norm and not _is_plausible_external_id(ext_id_norm):
        extra_limitations.append(
            f"Ignored generic or non-unique external_job_id '{ext_id_norm}'; requiring stronger evidence."
        )
        ext_id_norm = None

    # 1. External ID precedence (scoped by complete source identity)
    if ext_id_norm:
        raw_parts = [
            str(company_id),
            provider_norm.lower(),
            connector_norm.lower(),
            board_norm.lower() if board_norm else "__no_board__",
            scope_norm.lower(),
            ext_id_norm,
        ]
        digest = hashlib.sha256("|".join(raw_parts).encode("utf-8")).hexdigest()[:40]

        missing_identity: list[str] = []
        if provider_norm.lower() == "unknown":
            missing_identity.append("source_provider")
        if connector_norm.lower() == "unknown":
            missing_identity.append("connector_name")
        if board_norm is None:
            missing_identity.append("source_board_identifier")

        if "source_provider" in missing_identity or "connector_name" in missing_identity:
            confidence = "LOW"
            limitations = [
                f"Insufficient source identity ({', '.join(missing_identity)} missing/unknown); "
                "external_job_id uniqueness across boards or scrapers cannot be guaranteed."
            ]
        elif "source_board_identifier" in missing_identity:
            confidence = "MEDIUM"
            limitations = [
                "source_board_identifier is missing; external_job_id scoping relies on "
                "provider, connector, and source_scope."
            ]
        else:
            confidence = "HIGH"
            limitations = []

        return DeduplicationDecision(
            deduplication_key=f"ext:{digest}",
            method=DeduplicationMethod.EXTERNAL_ID,
            confidence=confidence,
            source_identity=source_identity,
            canonical_url=canon_url,
            explanation=(
                f"Matched using external_job_id '{ext_id_norm}' scoped to "
                f"provider='{provider_norm}', connector='{connector_norm}', "
                f"board='{board_norm or '__no_board__'}', scope='{scope_norm}'."
            ),
            limitations=limitations,
        )

    # 2. Job-specific Canonical URL precedence
    if _is_job_specific_url(canon_url):
        assert canon_url is not None
        url_digest = hashlib.sha256(f"{company_id}:{canon_url}".encode("utf-8")).hexdigest()[:40]
        return DeduplicationDecision(
            deduplication_key=f"url:{url_digest}",
            method=DeduplicationMethod.CANONICAL_URL,
            confidence="MEDIUM",
            source_identity=source_identity,
            canonical_url=canon_url,
            explanation=f"No valid external_job_id; deduplicating via job-specific canonical URL '{canon_url}'.",
            limitations=[
                *extra_limitations,
                "Relies on URL stability; if ATS changes slug or host without external_job_id, a new record may be created.",
            ],
        )

    # 3. Conservative fallback fingerprint (never title + location alone!)
    title_clean = normalized_title.strip().lower() or "__missing_title__"
    loc_clean = (formatted_location or "").strip().lower() or "__unknown_location__"
    fp_parts = [
        str(company_id),
        provider_norm.lower(),
        connector_norm.lower(),
        board_norm.lower() if board_norm else "__no_board__",
        scope_norm.lower(),
        title_clean,
        loc_clean,
        content_hash[:24],
    ]
    fp_digest = hashlib.sha256("|".join(fp_parts).encode("utf-8")).hexdigest()[:40]
    fp_limitations = [
        *extra_limitations,
        "Fallback fingerprint cannot distinguish multiple identical requisitions that share title, location, and description on the same board.",
        "Edited job descriptions without an external_job_id or canonical URL produce a different content hash and will not merge.",
    ]
    empty_content_hash = compute_content_hash("", "", None)
    if (
        title_clean == "__missing_title__"
        or loc_clean == "__unknown_location__"
        or content_hash == empty_content_hash
    ):
        fp_limitations.append(
            "Low-information posting (missing title, location, or description); fallback fingerprint has heightened collision/separation uncertainty."
        )

    return DeduplicationDecision(
        deduplication_key=f"fp:{fp_digest}",
        method=DeduplicationMethod.FALLBACK_FINGERPRINT,
        confidence="LOW",
        source_identity=source_identity,
        canonical_url=canon_url,
        explanation=(
            "Neither valid external_job_id nor job-specific URL available; built conservative fallback "
            "fingerprint from company, complete source identity, title, location, and content hash."
        ),
        limitations=fp_limitations,
    )
