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
TITLE_INTERNSHIP_RX = re.compile(
    r"\b(?:internship|internships|intern|interns|summer intern|winter intern|spring intern|fall intern|\d+[- ]month internship)\b",
    re.I,
)
PRIOR_INTERNSHIP_CONTEXT_RX = re.compile(
    r"\b(?:"
    r"(?:excluding|exclude|does not include|doesn't include|not including)\s+(?:any\s+|prior\s+|past\s+|previous\s+)?intern(?:ship)?s?|"
    r"(?:not\s+(?:an?\s+)?internship(?:-shaped)?)|"
    r"(?:not\s+(?:applicable|eligible|open|intended|available)\s+(?:for|to)|(?:inapplicable|unavailable)\s+(?:for|to))\s+(?:an?\s+|[\w/-]+\s+){0,4}intern(?:ship)?s?|"
    r"(?:other\s+than|unlike|rather\s+than|instead\s+of|beyond)\s+(?:an?\s+)?intern(?:ship)?s?|"
    r"no\s+intern(?:ship)?s?(?:\s+available|\s+openings?)?|"
    r"intern(?:ship)?s?\s+(?:are|is)\s+(?:not|currently\s+paused|paused|closed)|"
    r"(?:previous|prior|past|earlier|completed|former)\s+intern(?:ship)?s?|"
    r"intern(?:ship)?\s+experience|"
    r"from\s+(?:either\s+)?(?:previous|prior|past)?\s*intern(?:ship)?s?|"
    r"mentor(?:ing)?(?:\s+[\w-]+){0,4}\s+intern(?:ship)?s?|"
    r"supervis(?:e|ing)(?:\s+[\w-]+){0,4}\s+intern(?:ship)?s?|"
    r"work(?:ing)?\s+with\s+interns?"
    r")\b",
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
    rf"\bbetween\s+({_NUM_TOKEN})\s+and\s+({_NUM_TOKEN})\s*\+?\s*(?:years?|yrs?|yoe)\b"
    rf"|(?<!\w)\(?\s*\b({_NUM_TOKEN})\s*(?:-|–|—|to)\s*({_NUM_TOKEN})\s*\)?\s*\+?\s*(?:years?|yrs?|yoe)\b",
    re.I,
)
YEARS_MIN_RX = re.compile(
    rf"\b({_NUM_TOKEN})\s*(?:\+|plus)\s*(?:years?|yrs?|yoe)\b"
    rf"|\b(?:minimum(?:\s+of)?|at\s+least|min\.?)\s+({_NUM_TOKEN})\s*\+?\s*(?:years?|yrs?|yoe)\b"
    rf"|(?:>|>=|≥)\s*({_NUM_TOKEN})\s*(?:years?|yrs?|yoe)\b"
    rf"|\badditional\s+information\s*(?::|-)?\s*(?:>|>=|≥)?\s*({_NUM_TOKEN})\s*\+?\s*$"
    rf"|\b(0|zero)\s+(?:years?|yrs?|yoe)(?:\s+(?:of\s+)?(?:[\w-]+\s+){{0,3}}experience)?\b"
    rf"|\b({_NUM_TOKEN})\s+(?:(?:years?|yrs?)\s+(?:of\s+)?(?:[\w/-]+\s+){{0,6}}(?:experience|background)|yoe\b)",
    re.I,
)

BOILERPLATE_RIGHT_RX = re.compile(
    r"^\s*(?:track record|history|heritage|legacy|in business|years? ago|years? old|"
    r"anniversary|celebrat\w*|vesting|cliff|warranty|degree|bachelor(?:'s)?|master(?:'s)?|"
    r"college|university|school|phd|course|curriculum|program(?:me)?\s+duration|"
    r"lock[- ]?in|non[- ]?compete|bond|probation|lease|subscription|membership|"
    r"internship\s+duration|contract\s+(?:length|duration|term)|"
    r"serving\s+(?:customers|clients|enterprises))\b",
    re.I,
)
BOILERPLATE_LEFT_RX = re.compile(
    r"\b(?:founded|established|incorporated|in operation|operating|for over|serving customers for|"
    r"celebrating|company has a|firm has a|have a|bachelor(?:'s)?|master(?:'s)?|"
    r"graduation|graduat(?:e|ing)\s+in|class of|batch of)\s*$",
    re.I,
)
PREFERRED_CLAUSE_PREFIX_RX = re.compile(
    r"(?:\[\s*preferred\s*\]|\b(?:preferred|nice[- ]to[- ]have|bonus|desired|optional)\s*:\s*[^.;\n]*$)",
    re.I,
)
PREFERRED_CLAUSE_SUFFIX_RX = re.compile(
    r"^[^.;\n]{0,35}\b(?:preferred|is a plus|a plus|nice to have|desired)\b",
    re.I,
)
EXTENSIVE_EXP_RX = re.compile(
    r"\b(?:"
    r"extensive\s+years\s+of(?:\s+[\w-]+){0,5}\s+experience|"
    r"extensive\s+(?:hands-on|industry|professional|relevant|commercial|work)(?:\s+[\w-]+){0,4}\s+experience|"
    r"significant\s+(?:industry|professional|relevant|work)(?:\s+[\w-]+){0,3}\s+experience|"
    r"deep\s+(?:industry|production|hands-on)\s+experience"
    r")\b",
    re.I,
)

SENIOR_RX = re.compile(
    r"(?<![a-z0-9])(?:"
    r"senior|sr\.?|"
    r"(?<!technical\s)staff\s+(?:[\w/-]+\s+){0,2}(?:engineer|software|developer|data|ml|ai|platform|security|sre)|"
    r"principal(?:\s+(?:engineer|developer|software|scientist|architect|platform))?|"
    r"(?<!junior\s)(?<!associate\s)architect|"
    r"director|vice\s+president|zonal\s+head|\bdgm\b|executive|"
    r"lead\s+(?:engineer|developer|software|data|ml|ai)"
    r")(?![a-z0-9])",
    re.I,
)
SENIOR_COLLAB_LEFT_RX = re.compile(
    r"\b(?:with|alongside|report(?:s|ing)?\s+to(?:\s+the)?|mentor(?:ed)?\s+by|from)\s+(?:our\s+|the\s+|existing\s+|experienced\s+)?$",
    re.I,
)
SENIOR_COLLAB_RIGHT_RX = re.compile(
    r"^\s*(?:engineers?|developers?|members?|team|leadership|stakeholders?|management|leaders?|of\s+engineering)\b",
    re.I,
)
BENEFITS_FOOTER_RX = re.compile(
    r"(?:^|\n|\s)Additional\s+Information\s+PhonePe\s+Full\s+Time\s+Employee\s+Benefits\b.*"
    r"|(?:^|\n|\s)(?:PhonePe\s+)?Full[\s-]+Time\s+Employee\s+Benefits\s*\(\s*Not\s+applicable\s+for\s+Intern[^)]*\).*",
    re.I | re.S,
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


def _is_boilerplate_year_match(text: str, start: int, end: int) -> bool:
    left = text[max(0, start - 35) : start]
    right = text[end : min(len(text), end + 30)]
    return bool(BOILERPLATE_RIGHT_RX.search(right) or BOILERPLATE_LEFT_RX.search(left))


def _is_preferred_year_match(text: str, start: int, end: int) -> bool:
    left = text[max(0, start - 90) : start]
    right = text[end : min(len(text), end + 45)]
    clause_left = re.split(r"[.!?\n;]", left)[-1]
    clause_right = re.split(r"[.!?\n;]", right)[0]
    return bool(
        PREFERRED_CLAUSE_PREFIX_RX.search(clause_left)
        or PREFERRED_CLAUSE_SUFFIX_RX.search(clause_right)
    )


def _strip_non_requirement_sections(text: str) -> str:
    """Remove trailing employee-benefits boilerplate that creates false Intern/Full-Time conflicts."""
    if not text:
        return ""
    if m := BENEFITS_FOOTER_RX.search(text):
        return text[: m.start()].strip()
    return text


def _find_non_prior_internship(text: str, *, allow_plural: bool = False) -> re.Match[str] | None:
    rx = TITLE_INTERNSHIP_RX if allow_plural else EXPLICIT_INTERNSHIP_RX
    for m in rx.finditer(text):
        window = text[max(0, m.start() - 65) : min(len(text), m.end() + 45)]
        if PRIOR_INTERNSHIP_CONTEXT_RX.search(window):
            continue
        return m
    return None


def _find_senior_indicator(raw_experience: str | None, title: str, description_text: str) -> re.Match[str] | None:
    """Find seniority markers in raw/title, or in description outside reporting/collaboration phrases."""
    header = f"{raw_experience or ''}\n{title}".strip()
    if m := SENIOR_RX.search(header):
        return m
    for m in SENIOR_RX.finditer(description_text):
        left = description_text[max(0, m.start() - 40) : m.start()]
        right = description_text[m.end() : min(len(description_text), m.end() + 35)]
        if SENIOR_COLLAB_LEFT_RX.search(left) and SENIOR_COLLAB_RIGHT_RX.search(right):
            continue
        return m
    return None


def _extract_experience_clauses(
    text: str,
) -> tuple[
    list[tuple[float, float | None, str, NormalizedExperienceLevel]],
    list[tuple[float, float | None, str, NormalizedExperienceLevel]],
]:
    mandatory: list[tuple[int, int, float, float | None, str, NormalizedExperienceLevel]] = []
    preferred: list[tuple[int, int, float, float | None, str, NormalizedExperienceLevel]] = []
    covered_spans: list[tuple[int, int]] = []

    for m in YEARS_RANGE_RX.finditer(text):
        if _is_boilerplate_year_match(text, m.start(), m.end()):
            continue
        raw_low = m.group(1) or m.group(3)
        raw_high = m.group(2) or m.group(4)
        if raw_low is None or raw_high is None:
            continue
        low = _parse_num_token(raw_low)
        high = _parse_num_token(raw_high)
        if low <= high <= 35.0:
            covered_spans.append((m.start(), m.end()))
            item = (m.start(), m.end(), low, high, m.group(0), _level_from_years(low, high))
            if _is_preferred_year_match(text, m.start(), m.end()):
                preferred.append(item)
            else:
                mandatory.append(item)

    for m in YEARS_MIN_RX.finditer(text):
        if any(not (m.end() <= s or e <= m.start()) for s, e in covered_spans):
            continue
        if _is_boilerplate_year_match(text, m.start(), m.end()):
            continue
        raw_num = next((g for g in m.groups() if g is not None), None)
        if raw_num is not None:
            val = _parse_num_token(raw_num)
            if val > 35.0:
                continue
            item = (m.start(), m.end(), val, None, m.group(0), _level_from_years(val, None))
            if _is_preferred_year_match(text, m.start(), m.end()):
                preferred.append(item)
            else:
                mandatory.append(item)

    mandatory.sort(key=lambda item: item[0])
    preferred.sort(key=lambda item: item[0])
    return (
        [(mn, mx, ev, lvl) for _, _, mn, mx, ev, lvl in mandatory],
        [(mn, mx, ev, lvl) for _, _, mn, mx, ev, lvl in preferred],
    )


def normalize_employment_type(
    title: str,
    description_text: str,
    raw_employment_type: str | None = None,
) -> tuple[NormalizedEmploymentType, FieldProvenance]:
    """Normalize employment type strictly from explicit source evidence.

    Never infers FULL_TIME merely because a role is not an internship
    (e.g., 'Graduate Software Engineer' without explicit full-time wording -> UNKNOWN).
    """
    # 1. Explicit structured field (except generic FULL_TIME when title explicitly says Intern/Apprentice)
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

    # 2. Explicit evidence in title first (so 'Social Media Intern' overrides structured 'Full-time')
    if m := _find_non_prior_internship(title, allow_plural=True):
        return NormalizedEmploymentType.INTERNSHIP, FieldProvenance(
            value=NormalizedEmploymentType.INTERNSHIP.value,
            source_type=ProvenanceSourceType.EXPLICIT,
            evidence=m.group(0),
            reason="Explicit internship phrasing in job title",
        )
    if m := COOP_RX.search(title):
        return NormalizedEmploymentType.INTERNSHIP, FieldProvenance(
            value=NormalizedEmploymentType.INTERNSHIP.value,
            source_type=ProvenanceSourceType.INFERRED,
            evidence=m.group(0),
            reason="Mapped explicit co-op phrasing in job title to INTERNSHIP",
        )
    if m := APPRENTICE_RX.search(title):
        return NormalizedEmploymentType.APPRENTICESHIP, FieldProvenance(
            value=NormalizedEmploymentType.APPRENTICESHIP.value,
            source_type=ProvenanceSourceType.EXPLICIT,
            evidence=m.group(0),
            reason="Explicit apprenticeship phrasing in job title",
        )
    if raw_employment_type and raw_employment_type.strip():
        raw_clean = raw_employment_type.strip()
        if FULL_TIME_RX.search(raw_clean):
            return NormalizedEmploymentType.FULL_TIME, FieldProvenance(
                value=NormalizedEmploymentType.FULL_TIME.value,
                source_type=ProvenanceSourceType.EXPLICIT,
                evidence=raw_clean,
                reason="Explicit full-time value in structured employment field",
            )
    if m := FULL_TIME_RX.search(title):
        return NormalizedEmploymentType.FULL_TIME, FieldProvenance(
            value=NormalizedEmploymentType.FULL_TIME.value,
            source_type=ProvenanceSourceType.EXPLICIT,
            evidence=m.group(0),
            reason="Explicit full-time wording in job title",
        )
    if m := PART_TIME_RX.search(title):
        return NormalizedEmploymentType.PART_TIME, FieldProvenance(
            value=NormalizedEmploymentType.PART_TIME.value,
            source_type=ProvenanceSourceType.EXPLICIT,
            evidence=m.group(0),
            reason="Explicit part-time wording in job title",
        )
    if m := CONTRACT_RX.search(title):
        return NormalizedEmploymentType.CONTRACT, FieldProvenance(
            value=NormalizedEmploymentType.CONTRACT.value,
            source_type=ProvenanceSourceType.EXPLICIT,
            evidence=m.group(0),
            reason="Explicit contract wording in job title",
        )

    cleaned_desc = _strip_non_requirement_sections(description_text)

    if m := _find_non_prior_internship(cleaned_desc):
        return NormalizedEmploymentType.INTERNSHIP, FieldProvenance(
            value=NormalizedEmploymentType.INTERNSHIP.value,
            source_type=ProvenanceSourceType.EXPLICIT,
            evidence=m.group(0),
            reason="Explicit internship phrasing in description (excluding prior-experience references)",
        )
    if m := COOP_RX.search(cleaned_desc):
        coop_win = cleaned_desc[max(0, m.start() - 55) : min(len(cleaned_desc), m.end() + 30)]
        if not PRIOR_INTERNSHIP_CONTEXT_RX.search(coop_win) and not re.search(
            r"\b(?:does not include|excluding|previous|prior)\b", coop_win, re.I
        ):
            return NormalizedEmploymentType.INTERNSHIP, FieldProvenance(
                value=NormalizedEmploymentType.INTERNSHIP.value,
                source_type=ProvenanceSourceType.INFERRED,
                evidence=m.group(0),
                reason="Mapped explicit co-op phrasing in description to INTERNSHIP",
            )
    if m := APPRENTICE_RX.search(cleaned_desc):
        return NormalizedEmploymentType.APPRENTICESHIP, FieldProvenance(
            value=NormalizedEmploymentType.APPRENTICESHIP.value,
            source_type=ProvenanceSourceType.EXPLICIT,
            evidence=m.group(0),
            reason="Explicit apprenticeship phrasing in description",
        )
    if m := FULL_TIME_RX.search(cleaned_desc):
        return NormalizedEmploymentType.FULL_TIME, FieldProvenance(
            value=NormalizedEmploymentType.FULL_TIME.value,
            source_type=ProvenanceSourceType.EXPLICIT,
            evidence=m.group(0),
            reason="Explicit full-time wording in description",
        )
    if m := PART_TIME_RX.search(cleaned_desc):
        return NormalizedEmploymentType.PART_TIME, FieldProvenance(
            value=NormalizedEmploymentType.PART_TIME.value,
            source_type=ProvenanceSourceType.EXPLICIT,
            evidence=m.group(0),
            reason="Explicit part-time wording in description",
        )
    if m := CONTRACT_RX.search(cleaned_desc):
        return NormalizedEmploymentType.CONTRACT, FieldProvenance(
            value=NormalizedEmploymentType.CONTRACT.value,
            source_type=ProvenanceSourceType.EXPLICIT,
            evidence=m.group(0),
            reason="Explicit contract wording in description",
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
    cleaned_desc = _strip_non_requirement_sections(description_text)
    combined = f"{raw_experience or ''}\n{title}\n{cleaned_desc}"
    clauses, preferred_clauses = _extract_experience_clauses(combined)

    senior_hit = _find_senior_indicator(raw_experience, title, cleaned_desc)
    extensive_exp_hit = next(
        (
            m
            for m in EXTENSIVE_EXP_RX.finditer(combined)
            if not _is_preferred_year_match(combined, m.start(), m.end())
        ),
        None,
    )
    fresher_hit = FRESHER_RX.search(combined)
    graduate_hit = GRADUATE_RX.search(combined)
    intern_hit = _find_non_prior_internship(combined)
    student_hit = STUDENT_RX.search(combined)
    entry_kw_hit = ENTRY_LEVEL_RX.search(combined)
    entry_side_hit = fresher_hit or graduate_hit or intern_hit or student_hit

    if clauses:
        distinct_levels = {lvl for _, _, _, lvl in clauses}
        experienced_only = distinct_levels <= {
            NormalizedExperienceLevel.MID_LEVEL,
            NormalizedExperienceLevel.SENIOR,
        }
        bounded_maxes = [mx for _, mx, _, _ in clauses if mx is not None]
        overlapping_entry_mid = (
            distinct_levels == {NormalizedExperienceLevel.ENTRY_LEVEL, NormalizedExperienceLevel.MID_LEVEL}
            and bool(bounded_maxes)
            and max(mn for mn, _, _, _ in clauses) <= min(bounded_maxes)
        )
        if len(distinct_levels) > 1 and not experienced_only and not overlapping_entry_mid:
            ev = "; ".join(c[2] for c in clauses)
            return NormalizedExperienceLevel.UNKNOWN, None, None, FieldProvenance(
                value=NormalizedExperienceLevel.UNKNOWN.value,
                source_type=ProvenanceSourceType.UNKNOWN,
                evidence=ev,
                reason=f"Conflicting numeric experience requirements ({ev}); resolved conservatively to UNKNOWN",
            )

        if overlapping_entry_mid:
            # e.g., "Minimum 1 year" + "1 to 3 Years": compatible bounds -> take tighter bounded range
            bounded = [c for c in clauses if c[1] is not None]
            sorted_bounded = sorted(bounded, key=lambda c: (c[0], c[1]))
            min_yrs, max_yrs, yr_evidence, clause_level = sorted_bounded[0]
        else:
            # Pick minimum experienced floor when clauses span MID_LEVEL and SENIOR
            sorted_clauses = sorted(clauses, key=lambda c: (c[0], 0.0 if c[1] is None else c[1]))
            min_yrs, max_yrs, yr_evidence, clause_level = sorted_clauses[0]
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

    if extensive_exp_hit:
        if opposing_entry:
            return NormalizedExperienceLevel.UNKNOWN, None, None, FieldProvenance(
                value=NormalizedExperienceLevel.UNKNOWN.value,
                source_type=ProvenanceSourceType.UNKNOWN,
                evidence=f"{extensive_exp_hit.group(0)} vs {opposing_entry.group(0)}",
                reason=(
                    f"Conflicting experience signals: '{extensive_exp_hit.group(0)}' contradicts "
                    f"'{opposing_entry.group(0)}'; resolved conservatively to UNKNOWN"
                ),
            )
        return NormalizedExperienceLevel.SENIOR, None, None, FieldProvenance(
            value=NormalizedExperienceLevel.SENIOR.value,
            source_type=ProvenanceSourceType.INFERRED,
            evidence=extensive_exp_hit.group(0),
            reason="Inferred SENIOR from explicit extensive/seasoned industry experience requirement",
        )

    if fresher_hit:
        return NormalizedExperienceLevel.FRESHER, None, None, FieldProvenance(
            value=NormalizedExperienceLevel.FRESHER.value,
            source_type=ProvenanceSourceType.EXPLICIT,
            evidence=fresher_hit.group(0),
            reason="Explicit fresher phrasing in posting",
        )

    title_intern_hit = _find_non_prior_internship(title, allow_plural=True)
    if title_intern_hit:
        return NormalizedExperienceLevel.INTERNSHIP, None, None, FieldProvenance(
            value=NormalizedExperienceLevel.INTERNSHIP.value,
            source_type=ProvenanceSourceType.EXPLICIT,
            evidence=title_intern_hit.group(0),
            reason="Explicit internship level wording in job title",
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
