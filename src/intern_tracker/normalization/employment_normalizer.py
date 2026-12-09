"""Independent employment type and experience level normalization."""

from __future__ import annotations

import re

from intern_tracker.normalization.schemas import (
    FieldProvenance,
    NormalizedEmploymentType,
    NormalizedExperienceLevel,
    ProvenanceSourceType,
)

EXPLICIT_INTERNSHIP_RX = re.compile(
    r"\b(?:internship|intern|summer intern|winter intern|spring intern|fall intern|\d+[- ]month internship)\b",
    re.I,
)
COOP_RX = re.compile(r"\bco-?op\b", re.I)
APPRENTICE_RX = re.compile(r"\b(?:apprentice|apprenticeship)\b", re.I)
FULL_TIME_RX = re.compile(r"\b(?:full[- ]time|permanent role|permanent position|regular full[- ]time)\b", re.I)
PART_TIME_RX = re.compile(r"\bpart[- ]time\b", re.I)
CONTRACT_RX = re.compile(r"\b(?:contract|contractor|fixed[- ]term|temporary)\b", re.I)

WORD_NUMBERS: dict[str, float] = {
    "zero": 0.0,
    "one": 1.0,
    "two": 2.0,
    "three": 3.0,
    "four": 4.0,
    "five": 5.0,
    "six": 6.0,
    "seven": 7.0,
    "eight": 8.0,
    "nine": 9.0,
    "ten": 10.0,
}

_NUM_TOKEN = r"(?:\d+(?:\.\d+)?|zero|one|two|three|four|five|six|seven|eight|nine|ten)"

YEARS_RANGE_RX = re.compile(
    rf"\b({_NUM_TOKEN})\s*(?:-|–|to)\s*({_NUM_TOKEN})\s*\+?\s*(?:years?|yrs?)\b",
    re.I,
)
YEARS_MIN_RX = re.compile(
    rf"\b({_NUM_TOKEN})\s*\+\s*(?:years?|yrs?)\b"
    rf"|\b(?:minimum(?:\s+of)?|at\s+least)\s+({_NUM_TOKEN})\s*(?:years?|yrs?)\b"
    rf"|\b(0|zero)\s+(?:years?|yrs?)(?:\s+(?:of\s+)?experience)?\b",
    re.I,
)

SENIOR_RX = re.compile(
    r"\b(?:senior|staff engineer|staff software|principal|architect|director|lead engineer)\b",
    re.I,
)
GRADUATE_RX = re.compile(
    r"\b(?:new grad(?:uate)?|university grad(?:uate)?|graduate program(?:me)?|campus grad(?:uate)?|class of 20\d{2})\b",
    re.I,
)
FRESHER_RX = re.compile(
    r"\b(?:fresher|freshers|fresh graduate|fresh graduates welcome|no prior experience|no experience required)\b",
    re.I,
)
STUDENT_RX = re.compile(
    r"\b(?:currently enrolled|pursuing (?:a )?(?:bachelor|master|be|b\.?tech|degree)|student)\b",
    re.I,
)
ENTRY_LEVEL_RX = re.compile(r"\b(?:entry[- ]level|junior|0[- ]1 years?|0[- ]2 years?)\b", re.I)


def _parse_num_token(token: str) -> float:
    low = token.strip().lower()
    if low in WORD_NUMBERS:
        return WORD_NUMBERS[low]
    return float(low)


def _level_from_years(min_yrs: float, max_yrs: float | None) -> NormalizedExperienceLevel:
    if min_yrs >= 5.0:
        return NormalizedExperienceLevel.SENIOR
    if min_yrs >= 2.0 or (max_yrs is not None and max_yrs >= 3.0):
        return NormalizedExperienceLevel.MID_LEVEL
    return NormalizedExperienceLevel.ENTRY_LEVEL


def _extract_experience_clauses(
    text: str,
) -> list[tuple[float, float | None, str, NormalizedExperienceLevel]]:
    clauses: list[tuple[int, int, float, float | None, str, NormalizedExperienceLevel]] = []
    covered_spans: list[tuple[int, int]] = []

    for m in YEARS_RANGE_RX.finditer(text):
        low = _parse_num_token(m.group(1))
        high = _parse_num_token(m.group(2))
        if low <= high:
            covered_spans.append((m.start(), m.end()))
            clauses.append(
                (m.start(), m.end(), low, high, m.group(0), _level_from_years(low, high))
            )

    for m in YEARS_MIN_RX.finditer(text):
        if any(s <= m.start() and m.end() <= e for s, e in covered_spans):
            continue
        raw_num = m.group(1) or m.group(2) or m.group(3)
        if raw_num is not None:
            val = _parse_num_token(raw_num)
            clauses.append(
                (m.start(), m.end(), val, None, m.group(0), _level_from_years(val, None))
            )

    clauses.sort(key=lambda item: item[0])
    return [(mn, mx, ev, lvl) for _, _, mn, mx, ev, lvl in clauses]


def normalize_employment_type(
    title: str,
    description_text: str,
    raw_employment_type: str | None = None,
) -> tuple[NormalizedEmploymentType, FieldProvenance]:
    """Normalize employment type strictly from explicit source evidence.

    Never infers FULL_TIME merely because a role is not an internship
    (e.g., 'Graduate Software Engineer' without explicit full-time wording -> UNKNOWN).
    """
    # 1. Explicit structured field
    if raw_employment_type and raw_employment_type.strip():
        raw_clean = raw_employment_type.strip()
        if EXPLICIT_INTERNSHIP_RX.search(raw_clean) or COOP_RX.search(raw_clean):
            return NormalizedEmploymentType.INTERNSHIP, FieldProvenance(
                value=NormalizedEmploymentType.INTERNSHIP.value,
                source_type=ProvenanceSourceType.EXPLICIT,
                evidence=raw_clean,
                reason="Explicit internship value in structured employment field",
            )
        if APPRENTICE_RX.search(raw_clean):
            return NormalizedEmploymentType.APPRENTICESHIP, FieldProvenance(
                value=NormalizedEmploymentType.APPRENTICESHIP.value,
                source_type=ProvenanceSourceType.EXPLICIT,
                evidence=raw_clean,
                reason="Explicit apprenticeship value in structured employment field",
            )
        if FULL_TIME_RX.search(raw_clean):
            return NormalizedEmploymentType.FULL_TIME, FieldProvenance(
                value=NormalizedEmploymentType.FULL_TIME.value,
                source_type=ProvenanceSourceType.EXPLICIT,
                evidence=raw_clean,
                reason="Explicit full-time value in structured employment field",
            )
        if PART_TIME_RX.search(raw_clean):
            return NormalizedEmploymentType.PART_TIME, FieldProvenance(
                value=NormalizedEmploymentType.PART_TIME.value,
                source_type=ProvenanceSourceType.EXPLICIT,
                evidence=raw_clean,
                reason="Explicit part-time value in structured employment field",
            )
        if CONTRACT_RX.search(raw_clean):
            return NormalizedEmploymentType.CONTRACT, FieldProvenance(
                value=NormalizedEmploymentType.CONTRACT.value,
                source_type=ProvenanceSourceType.EXPLICIT,
                evidence=raw_clean,
                reason="Explicit contract value in structured employment field",
            )

    # 2. Explicit evidence in title/description
    combined = f"{title}\n{description_text}"
    if m := EXPLICIT_INTERNSHIP_RX.search(combined):
        return NormalizedEmploymentType.INTERNSHIP, FieldProvenance(
            value=NormalizedEmploymentType.INTERNSHIP.value,
            source_type=ProvenanceSourceType.EXPLICIT,
            evidence=m.group(0),
            reason="Explicit internship phrasing in title or description",
        )
    if m := COOP_RX.search(combined):
        return NormalizedEmploymentType.INTERNSHIP, FieldProvenance(
            value=NormalizedEmploymentType.INTERNSHIP.value,
            source_type=ProvenanceSourceType.INFERRED,
            evidence=m.group(0),
            reason="Mapped explicit co-op phrasing to INTERNSHIP",
        )
    if m := APPRENTICE_RX.search(combined):
        return NormalizedEmploymentType.APPRENTICESHIP, FieldProvenance(
            value=NormalizedEmploymentType.APPRENTICESHIP.value,
            source_type=ProvenanceSourceType.EXPLICIT,
            evidence=m.group(0),
            reason="Explicit apprenticeship phrasing in title or description",
        )
    if m := FULL_TIME_RX.search(combined):
        return NormalizedEmploymentType.FULL_TIME, FieldProvenance(
            value=NormalizedEmploymentType.FULL_TIME.value,
            source_type=ProvenanceSourceType.EXPLICIT,
            evidence=m.group(0),
            reason="Explicit full-time wording in title or description",
        )
    if m := PART_TIME_RX.search(combined):
        return NormalizedEmploymentType.PART_TIME, FieldProvenance(
            value=NormalizedEmploymentType.PART_TIME.value,
            source_type=ProvenanceSourceType.EXPLICIT,
            evidence=m.group(0),
            reason="Explicit part-time wording in title or description",
        )
    if m := CONTRACT_RX.search(combined):
        return NormalizedEmploymentType.CONTRACT, FieldProvenance(
            value=NormalizedEmploymentType.CONTRACT.value,
            source_type=ProvenanceSourceType.EXPLICIT,
            evidence=m.group(0),
            reason="Explicit contract wording in title or description",
        )

    return NormalizedEmploymentType.UNKNOWN, FieldProvenance(
        value=NormalizedEmploymentType.UNKNOWN.value,
        source_type=ProvenanceSourceType.UNKNOWN,
        evidence=None,
        reason="No explicit employment type found; refused to infer FULL_TIME by default",
    )


def normalize_experience_level(
    title: str,
    description_text: str,
    raw_experience: str | None = None,
) -> tuple[NormalizedExperienceLevel, float | None, float | None, FieldProvenance]:
    """Normalize experience level independently of employment type and eligibility."""
    combined = f"{raw_experience or ''}\n{title}\n{description_text}"
    clauses = _extract_experience_clauses(combined)

    senior_hit = SENIOR_RX.search(combined)
    fresher_hit = FRESHER_RX.search(combined)
    graduate_hit = GRADUATE_RX.search(combined)
    intern_hit = EXPLICIT_INTERNSHIP_RX.search(combined)
    student_hit = STUDENT_RX.search(combined)
    entry_kw_hit = ENTRY_LEVEL_RX.search(combined)
    entry_side_hit = fresher_hit or graduate_hit or intern_hit or student_hit

    if clauses:
        distinct_levels = {lvl for _, _, _, lvl in clauses}
        if len(distinct_levels) > 1:
            ev = "; ".join(c[2] for c in clauses)
            return NormalizedExperienceLevel.UNKNOWN, None, None, FieldProvenance(
                value=NormalizedExperienceLevel.UNKNOWN.value,
                source_type=ProvenanceSourceType.UNKNOWN,
                evidence=ev,
                reason=f"Conflicting numeric experience requirements ({ev}); resolved conservatively to UNKNOWN",
            )

        min_yrs, max_yrs, yr_evidence, clause_level = clauses[0]
        if clause_level in {NormalizedExperienceLevel.MID_LEVEL, NormalizedExperienceLevel.SENIOR} and entry_side_hit:
            return NormalizedExperienceLevel.UNKNOWN, None, None, FieldProvenance(
                value=NormalizedExperienceLevel.UNKNOWN.value,
                source_type=ProvenanceSourceType.UNKNOWN,
                evidence=f"{yr_evidence} vs {entry_side_hit.group(0)}",
                reason=(
                    f"Conflicting experience signals: '{yr_evidence}' contradicts "
                    f"'{entry_side_hit.group(0)}'; resolved conservatively to UNKNOWN"
                ),
            )
        if clause_level == NormalizedExperienceLevel.ENTRY_LEVEL and senior_hit:
            return NormalizedExperienceLevel.UNKNOWN, None, None, FieldProvenance(
                value=NormalizedExperienceLevel.UNKNOWN.value,
                source_type=ProvenanceSourceType.UNKNOWN,
                evidence=f"{yr_evidence} vs {senior_hit.group(0)}",
                reason=(
                    f"Conflicting experience signals: '{yr_evidence}' contradicts "
                    f"'{senior_hit.group(0)}'; resolved conservatively to UNKNOWN"
                ),
            )

        return clause_level, min_yrs, max_yrs, FieldProvenance(
            value=clause_level.value,
            source_type=ProvenanceSourceType.INFERRED,
            evidence=yr_evidence,
            reason=f"Derived {clause_level.value} from explicit experience requirement '{yr_evidence}'",
        )

    # Non-numeric conflict check: senior indicator vs fresher/graduate/intern/student/entry-level
    opposing_entry = entry_side_hit or entry_kw_hit
    if senior_hit and opposing_entry:
        return NormalizedExperienceLevel.UNKNOWN, None, None, FieldProvenance(
            value=NormalizedExperienceLevel.UNKNOWN.value,
            source_type=ProvenanceSourceType.UNKNOWN,
            evidence=f"{senior_hit.group(0)} vs {opposing_entry.group(0)}",
            reason=(
                f"Conflicting experience signals: '{senior_hit.group(0)}' contradicts "
                f"'{opposing_entry.group(0)}'; resolved conservatively to UNKNOWN"
            ),
        )

    if senior_hit:
        return NormalizedExperienceLevel.SENIOR, None, None, FieldProvenance(
            value=NormalizedExperienceLevel.SENIOR.value,
            source_type=ProvenanceSourceType.EXPLICIT,
            evidence=senior_hit.group(0),
            reason="Explicit senior/staff/principal level indicator",
        )

    if fresher_hit:
        return NormalizedExperienceLevel.FRESHER, None, None, FieldProvenance(
            value=NormalizedExperienceLevel.FRESHER.value,
            source_type=ProvenanceSourceType.EXPLICIT,
            evidence=fresher_hit.group(0),
            reason="Explicit fresher phrasing in posting",
        )

    if graduate_hit:
        return NormalizedExperienceLevel.GRADUATE, None, None, FieldProvenance(
            value=NormalizedExperienceLevel.GRADUATE.value,
            source_type=ProvenanceSourceType.EXPLICIT,
            evidence=graduate_hit.group(0),
            reason="Explicit new-graduate / graduate program wording",
        )

    if intern_hit:
        return NormalizedExperienceLevel.INTERNSHIP, None, None, FieldProvenance(
            value=NormalizedExperienceLevel.INTERNSHIP.value,
            source_type=ProvenanceSourceType.EXPLICIT,
            evidence=intern_hit.group(0),
            reason="Explicit internship level wording",
        )

    if student_hit:
        return NormalizedExperienceLevel.STUDENT, None, None, FieldProvenance(
            value=NormalizedExperienceLevel.STUDENT.value,
            source_type=ProvenanceSourceType.EXPLICIT,
            evidence=student_hit.group(0),
            reason="Explicit student / enrolled-degree requirement",
        )

    if entry_kw_hit:
        return NormalizedExperienceLevel.ENTRY_LEVEL, None, None, FieldProvenance(
            value=NormalizedExperienceLevel.ENTRY_LEVEL.value,
            source_type=ProvenanceSourceType.INFERRED,
            evidence=entry_kw_hit.group(0),
            reason="Inferred ENTRY_LEVEL from explicit entry-level/junior wording",
        )

    return NormalizedExperienceLevel.UNKNOWN, None, None, FieldProvenance(
        value=NormalizedExperienceLevel.UNKNOWN.value,
        source_type=ProvenanceSourceType.UNKNOWN,
        evidence=None,
        reason="No explicit experience level or year requirement found",
    )
