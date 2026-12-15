"""Role taxonomy loader, cache, and deterministic offline role classifier."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from bs4 import BeautifulSoup
from pydantic import ValidationError

from intern_tracker.config import DATA_DIR
from intern_tracker.taxonomy.schema import (
    RoleEntry,
    RoleTaxonomy,
    TaxonomyError,
    normalize_text_token,
)

DEFAULT_TAXONOMY_PATH = DATA_DIR / "role_taxonomy.json"
_TAXONOMY_CACHE: dict[Path, RoleTaxonomy] = {}


@dataclass(frozen=True)
class RoleClassificationResult:
    """Deterministic role classification output."""

    original_title: str
    canonical_role: str | None
    role_family: str | None
    employment_type: str | None
    role_id: str | None
    specializations: list[str]
    confidence: str
    classification_method: str
    matched_aliases: list[str]
    matched_cues: list[str]
    matched_exclusions: list[str]
    explanation: str


def _format_pydantic_error(exc: ValidationError, raw_obj: object) -> str:
    roles_raw = raw_obj.get("roles", []) if isinstance(raw_obj, dict) else []
    details: list[str] = []
    for err in exc.errors():
        loc = err.get("loc", ())
        role_id_hint = "<unknown>"
        if len(loc) >= 2 and loc[0] == "roles" and isinstance(loc[1], int) and isinstance(roles_raw, list):
            if 0 <= loc[1] < len(roles_raw) and isinstance(roles_raw[loc[1]], dict):
                role_id_hint = str(roles_raw[loc[1]].get("role_id", "<unknown>"))
        field_path = ".".join(str(x) for x in loc) or "<root>"
        details.append(f"role_id={role_id_hint} field={field_path}: {err.get('msg', 'invalid')}")
    return "; ".join(details)


def load_role_taxonomy(path: str | Path | None = None) -> RoleTaxonomy:
    """Load, validate, and precompile role taxonomy JSON from disk."""
    target = Path(path) if path is not None else DEFAULT_TAXONOMY_PATH
    if not target.exists():
        raise TaxonomyError(f"Role taxonomy file not found: {target}")

    try:
        raw_obj = json.loads(target.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise TaxonomyError(
            f"Malformed JSON in role taxonomy '{target}': {exc.msg} (byte offset {exc.pos})"
        ) from exc

    try:
        taxonomy = RoleTaxonomy.model_validate(raw_obj)
    except ValidationError as exc:
        raise TaxonomyError(
            f"Role taxonomy validation failed: {_format_pydantic_error(exc, raw_obj)}"
        ) from exc

    taxonomy.build_indexes_and_validate()
    return taxonomy


def get_role_taxonomy(path: str | Path | None = None) -> RoleTaxonomy:
    """Return cached RoleTaxonomy keyed by resolved file path."""
    target = (Path(path) if path is not None else DEFAULT_TAXONOMY_PATH).resolve()
    cached = _TAXONOMY_CACHE.get(target)
    if cached is not None:
        return cached
    loaded = load_role_taxonomy(target)
    _TAXONOMY_CACHE[target] = loaded
    return loaded


def clear_role_taxonomy_cache() -> None:
    """Clear the cached role taxonomies."""
    _TAXONOMY_CACHE.clear()


get_role_taxonomy.cache_clear = clear_role_taxonomy_cache  # type: ignore[attr-defined]


def _normalize_description(description: str | None) -> str:
    if not description:
        return ""
    text = BeautifulSoup(description, "lxml").get_text(" ") if "<" in description else description
    return re.sub(r"\s+", " ", text.lower()).strip()


def _unknown_result(
    *,
    original_title: str,
    method: str,
    matched_exclusions: list[str],
    explanation: str,
) -> RoleClassificationResult:
    return RoleClassificationResult(
        original_title=original_title,
        canonical_role=None,
        role_family=None,
        employment_type=None,
        role_id=None,
        specializations=[],
        confidence="UNKNOWN",
        classification_method=method,
        matched_aliases=[],
        matched_cues=[],
        matched_exclusions=matched_exclusions,
        explanation=explanation,
    )


def classify_role(
    title: str,
    description: str | None = None,
    *,
    taxonomy: RoleTaxonomy | None = None,
) -> RoleClassificationResult:
    """Deterministically classify a job title and optional description against the role taxonomy."""
    tax = taxonomy or get_role_taxonomy()
    normalized_title = normalize_text_token(title)
    normalized_desc = _normalize_description(description)

    # Step 2: Fast combined exclusion check across title and description
    # Seniority-level words (senior/principal/director/vp/manager/staff) inside a description
    # often refer to mentors or collaborating teams, so only apply them when matched in the title.
    _TITLE_ONLY_EXCLUSIONS = {
        "senior",
        "staff engineer",
        "staff software",
        "staff developer",
        "staff ai",
        "staff ml",
        "staff data",
        "principal",
        "director",
        "vp",
        "manager",
    }
    triggered_exclusions: set[str] = set()
    if tax._all_exclusions_regex is not None:
        if normalized_title:
            triggered_exclusions.update(
                m.group(1).lower() for m in tax._all_exclusions_regex.finditer(normalized_title)
            )
        if normalized_desc:
            triggered_exclusions.update(
                kw
                for m in tax._all_exclusions_regex.finditer(normalized_desc)
                if (kw := m.group(1).lower()) not in _TITLE_ONLY_EXCLUSIONS
            )

    remaining: list[RoleEntry] = []
    excluded_hits: dict[str, list[str]] = {}
    for entry in tax.roles:
        hits = sorted(entry._exclusion_set & triggered_exclusions)
        if hits:
            excluded_hits[entry.role_id] = hits
        else:
            remaining.append(entry)

    # Step 3: Exact and partial alias matching on non-excluded candidates
    exact_matches: list[tuple[RoleEntry, list[str]]] = []
    partial_matches: list[tuple[RoleEntry, list[str]]] = []

    exact_entry = tax._alias_to_entry.get(normalized_title) if normalized_title else None
    if exact_entry is not None and exact_entry.role_id not in excluded_hits:
        exact_matches.append((exact_entry, [normalized_title]))
    elif normalized_title and tax._all_partial_aliases_regex is not None:
        # Match all overlapping partial aliases via lookahead or simple pass per non-excluded entry
        found_aliases: dict[str, list[str]] = {}
        for m in tax._all_partial_aliases_regex.finditer(normalized_title):
            alias = m.group(1).lower()
            owner = tax._alias_to_entry.get(alias)
            if owner is not None and owner.role_id not in excluded_hits:
                found_aliases.setdefault(owner.role_id, []).append(alias)
        for rid, aliases in found_aliases.items():
            partial_matches.append((tax.by_id(rid), sorted(set(aliases))))

    # Step 4: Fast description cue matching (only if description provided)
    cue_hits_by_id: dict[str, list[str]] = {}
    if normalized_desc:
        matched_single_cues: set[str] = set()
        if tax._all_single_cues_regex is not None:
            matched_single_cues = {
                m.group(1).lower() for m in tax._all_single_cues_regex.finditer(normalized_desc)
            }
        for entry in remaining:
            matched_cues = sorted(entry._single_cues & matched_single_cues)
            for phrase in entry._phrase_cues:
                if phrase in normalized_desc:
                    matched_cues.append(phrase)
            if matched_cues:
                cue_hits_by_id[entry.role_id] = matched_cues

    # Step 5 & 6: Resolve deterministically
    if len(exact_matches) == 1:
        entry, aliases = exact_matches[0]
        cues = cue_hits_by_id.get(entry.role_id, [])
        return RoleClassificationResult(
            original_title=title,
            canonical_role=entry.canonical_role,
            role_family=entry.role_family.value,
            employment_type=None,
            role_id=entry.role_id,
            specializations=list(entry.specializations),
            confidence="HIGH",
            classification_method="ALIAS_EXACT",
            matched_aliases=aliases,
            matched_cues=cues,
            matched_exclusions=[],
            explanation=f"Matched exact alias '{aliases[0]}' for {entry.role_id}. No exclusion keywords triggered.",
        )

    if partial_matches:
        ranked = sorted(
            partial_matches,
            key=lambda pair: (
                len(pair[1]),
                max(len(a) for a in pair[1]),
                len(cue_hits_by_id.get(pair[0].role_id, [])),
            ),
            reverse=True,
        )
        best_entry, best_aliases = ranked[0]
        best_cues = cue_hits_by_id.get(best_entry.role_id, [])
        if len(ranked) > 1:
            second_entry, second_aliases = ranked[1]
            second_cues = cue_hits_by_id.get(second_entry.role_id, [])
            best_score = (len(best_aliases), max(len(a) for a in best_aliases), len(best_cues))
            second_score = (len(second_aliases), max(len(a) for a in second_aliases), len(second_cues))
            if best_score == second_score:
                return _unknown_result(
                    original_title=title,
                    method="AMBIGUOUS",
                    matched_exclusions=[],
                    explanation=(
                        f"Ambiguous partial alias match tied between '{best_entry.role_id}' "
                        f"and '{second_entry.role_id}'."
                    ),
                )
        return RoleClassificationResult(
            original_title=title,
            canonical_role=best_entry.canonical_role,
            role_family=best_entry.role_family.value,
            employment_type=None,
            role_id=best_entry.role_id,
            specializations=list(best_entry.specializations),
            confidence="HIGH",
            classification_method="ALIAS_PARTIAL",
            matched_aliases=best_aliases,
            matched_cues=best_cues,
            matched_exclusions=[],
            explanation=(
                f"Matched partial alias(es) {best_aliases} for {best_entry.role_id}. "
                "No exclusion keywords triggered."
            ),
        )

    if normalized_desc and cue_hits_by_id:
        ranked_cues = sorted(
            ((tax.by_id(rid), cues) for rid, cues in cue_hits_by_id.items()),
            key=lambda pair: (len(pair[1]), pair[0].role_id),
            reverse=True,
        )
        top_count = len(ranked_cues[0][1])
        tied_top = [pair for pair in ranked_cues if len(pair[1]) == top_count]
        best_entry, best_cues = tied_top[0]
        if len(tied_top) > 1 and len({e.role_family for e, _ in tied_top}) > 1:
            return _unknown_result(
                original_title=title,
                method="AMBIGUOUS",
                matched_exclusions=[],
                explanation=(
                    f"Ambiguous description cue tie ({top_count} cues) across multiple role families: "
                    f"{', '.join(e.role_id for e, _ in tied_top[:3])}."
                ),
            )
        confidence = "MEDIUM" if top_count >= 2 else "LOW"
        return RoleClassificationResult(
            original_title=title,
            canonical_role=best_entry.canonical_role,
            role_family=best_entry.role_family.value,
            employment_type=None,
            role_id=best_entry.role_id,
            specializations=list(best_entry.specializations),
            confidence=confidence,
            classification_method="DESCRIPTION_CUE",
            matched_aliases=[],
            matched_cues=best_cues,
            matched_exclusions=[],
            explanation=(
                f"No exact alias; matched {top_count} responsibility cue(s) "
                f"({', '.join(best_cues[:4])}) for {best_entry.role_id}."
            ),
        )

    # Check if an excluded entry would have matched by alias or cues
    if excluded_hits:
        would_match_exclusions: list[str] = []
        for entry in tax.roles:
            if entry.role_id not in excluded_hits:
                continue
            alias_hit = normalized_title in entry._normalized_aliases or any(
                re.search(rf"(?<![a-z0-9]){re.escape(a)}(?![a-z0-9])", normalized_title)
                for a in entry._alias_set
            )
            cue_hit = bool(
                normalized_desc
                and (
                    any(c in normalized_desc for c in entry._phrase_cues)
                    or any(
                        re.search(rf"(?<![a-z0-9]){re.escape(c)}(?![a-z0-9])", normalized_desc)
                        for c in entry._single_cues
                    )
                )
            )
            if alias_hit or cue_hit:
                would_match_exclusions.extend(excluded_hits[entry.role_id])

        if would_match_exclusions:
            unique_ex = sorted(set(would_match_exclusions))
            return _unknown_result(
                original_title=title,
                method="EXCLUDED",
                matched_exclusions=unique_ex,
                explanation=(
                    f"All candidate role matches were excluded by keyword(s): {', '.join(unique_ex)}."
                ),
            )

    return _unknown_result(
        original_title=title,
        method="INSUFFICIENT_EVIDENCE",
        matched_exclusions=[],
        explanation=(
            f"Checked normalized title '{normalized_title}' and description; "
            "no matching alias or responsibility cues found."
        ),
    )
