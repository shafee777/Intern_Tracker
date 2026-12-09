"""Pydantic v2 schema and strict validation for Master Role Taxonomy."""

from __future__ import annotations

import re
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, PrivateAttr, StrictStr, field_validator


class TaxonomyError(ValueError):
    """Raised when loading or validating role_taxonomy.json fails."""


class RoleFamily(str, Enum):
    SOFTWARE_ENGINEERING = "SOFTWARE_ENGINEERING"
    AI_ML = "AI_ML"
    DATA_ENGINEERING_ANALYTICS = "DATA_ENGINEERING_ANALYTICS"
    CLOUD_INFRASTRUCTURE = "CLOUD_INFRASTRUCTURE"
    DEVOPS_RELIABILITY = "DEVOPS_RELIABILITY"
    CYBERSECURITY = "CYBERSECURITY"
    QUALITY_ENGINEERING_TESTING = "QUALITY_ENGINEERING_TESTING"
    EMBEDDED_SYSTEMS = "EMBEDDED_SYSTEMS"
    ROBOTICS_IOT = "ROBOTICS_IOT"
    SOLUTIONS_FORWARD_DEPLOYED = "SOLUTIONS_FORWARD_DEPLOYED"
    PRODUCT_MANAGEMENT = "PRODUCT_MANAGEMENT"
    BUSINESS_TECHNOLOGY_ANALYSIS = "BUSINESS_TECHNOLOGY_ANALYSIS"
    ENTERPRISE_TECHNOLOGY_CONSULTING = "ENTERPRISE_TECHNOLOGY_CONSULTING"
    DEVELOPER_RELATIONS_EXPERIENCE = "DEVELOPER_RELATIONS_EXPERIENCE"
    OTHER_TECHNICAL = "OTHER_TECHNICAL"


class EmploymentType(str, Enum):
    INTERNSHIP = "INTERNSHIP"
    FULL_TIME = "FULL_TIME"
    APPRENTICESHIP = "APPRENTICESHIP"
    CONTRACT = "CONTRACT"
    PART_TIME = "PART_TIME"


GENERIC_SINGLE_WORD_CUES = {"software", "engineer", "developer", "engineering", "technical", "data"}
ROLE_ID_REGEX = re.compile(r"^[a-z0-9]+(?:_[a-z0-9]+)*$")
EDGE_PUNCT = " \t\n\r.,;:!?/\\|-–—()[]{}\"'`~"


def normalize_text_token(text: str) -> str:
    """Lowercase, collapse internal whitespace, and strip leading/trailing punctuation."""
    collapsed = re.sub(r"\s+", " ", text.lower()).strip()
    return collapsed.strip(EDGE_PUNCT).strip()


def _compile_word_boundary_pattern(phrase: str) -> re.Pattern[str]:
    norm = normalize_text_token(phrase)
    escaped = re.escape(norm)
    return re.compile(rf"(?<![a-z0-9]){escaped}(?![a-z0-9])", re.I)


class RoleEntry(BaseModel):
    """Closed schema for one canonical role taxonomy entry (independent of employment type)."""

    model_config = ConfigDict(extra="forbid")

    role_id: StrictStr
    role_family: RoleFamily
    canonical_role: StrictStr
    employment_type: EmploymentType | None = None
    title_aliases: list[StrictStr]
    include_keywords: list[StrictStr]
    exclusion_keywords: list[StrictStr]
    responsibility_cues: list[StrictStr]
    specializations: list[StrictStr]
    description: StrictStr

    _normalized_aliases: tuple[str, ...] = PrivateAttr(default=())
    _exclusion_set: frozenset[str] = PrivateAttr(default=frozenset())
    _alias_set: tuple[str, ...] = PrivateAttr(default=())
    _single_cues: frozenset[str] = PrivateAttr(default=frozenset())
    _phrase_cues: tuple[str, ...] = PrivateAttr(default=())

    @field_validator("role_id")
    @classmethod
    def check_role_id(cls, value: str) -> str:
        if not ROLE_ID_REGEX.fullmatch(value):
            raise ValueError(f"role_id {value!r} must be snake_case")
        return value

    @field_validator("title_aliases")
    @classmethod
    def check_aliases_normalized(cls, aliases: list[str]) -> list[str]:
        normalized: list[str] = []
        for a in aliases:
            norm = normalize_text_token(a)
            if not norm:
                raise ValueError("title_aliases cannot contain empty strings")
            normalized.append(norm)
        return normalized

    @field_validator("responsibility_cues")
    @classmethod
    def check_cues_non_generic(cls, cues: list[str]) -> list[str]:
        cleaned: list[str] = []
        for cue in cues:
            norm = normalize_text_token(cue)
            if not norm:
                raise ValueError("responsibility_cues cannot contain empty strings")
            if " " not in norm and norm in GENERIC_SINGLE_WORD_CUES:
                raise ValueError(
                    f"Single-word generic cue {norm!r} is forbidden in responsibility_cues"
                )
            cleaned.append(norm)
        return cleaned

    def compile_patterns(self) -> None:
        self._normalized_aliases = tuple(self.title_aliases)
        self._exclusion_set = frozenset(
            normalize_text_token(kw) for kw in self.exclusion_keywords if normalize_text_token(kw)
        )
        self._alias_set = tuple(a for a in self.title_aliases if len(a) >= 4)
        self._single_cues = frozenset(c for c in self.responsibility_cues if " " not in c)
        self._phrase_cues = tuple(c for c in self.responsibility_cues if " " in c)


class RoleTaxonomy(BaseModel):
    """Top-level validated role taxonomy container."""

    model_config = ConfigDict(extra="forbid")

    taxonomy_version: StrictStr
    role_families: list[RoleFamily]
    roles: list[RoleEntry]

    _by_id_map: dict[str, RoleEntry] = PrivateAttr(default_factory=dict)
    _by_alias_map: dict[str, list[RoleEntry]] = PrivateAttr(default_factory=dict)
    _all_exclusions_regex: re.Pattern[str] | None = PrivateAttr(default=None)
    _all_single_cues_regex: re.Pattern[str] | None = PrivateAttr(default=None)
    _all_partial_aliases_regex: re.Pattern[str] | None = PrivateAttr(default=None)
    _alias_to_entry: dict[str, RoleEntry] = PrivateAttr(default_factory=dict)

    @property
    def version(self) -> str:
        return self.taxonomy_version

    @property
    def families(self) -> list[str]:
        return [f.value for f in self.role_families]

    def by_id(self, role_id: str) -> RoleEntry:
        entry = self._by_id_map.get(role_id)
        if entry is None:
            raise TaxonomyError(f"Unknown role_id: {role_id!r}")
        return entry

    def by_alias(self, normalized_alias: str) -> list[RoleEntry]:
        key = normalize_text_token(normalized_alias)
        return list(self._by_alias_map.get(key, []))

    def build_indexes_and_validate(self) -> None:
        expected_families = {f for f in RoleFamily}
        declared_families = set(self.role_families)
        missing_declared = sorted(f.value for f in (expected_families - declared_families))
        if missing_declared:
            raise TaxonomyError(
                f"Taxonomy missing required role_families: {missing_declared}"
            )

        id_map: dict[str, RoleEntry] = {}
        alias_owner: dict[str, str] = {}
        alias_map: dict[str, list[RoleEntry]] = {}
        seen_families: set[RoleFamily] = set()

        for role in self.roles:
            if role.role_id in id_map:
                raise TaxonomyError(
                    f"Duplicate role_id {role.role_id!r} in field 'role_id'"
                )
            id_map[role.role_id] = role
            seen_families.add(role.role_family)

            for alias in role.title_aliases:
                if alias in alias_owner:
                    other_id = alias_owner[alias]
                    raise TaxonomyError(
                        f"Duplicate normalized alias {alias!r} in field 'title_aliases' "
                        f"between role_ids {other_id!r} and {role.role_id!r}"
                    )
                alias_owner[alias] = role.role_id
                alias_map.setdefault(alias, []).append(role)

            role.compile_patterns()

        missing_role_families = sorted(f.value for f in (expected_families - seen_families))
        if missing_role_families:
            raise TaxonomyError(
                f"Taxonomy 'roles' missing entries for role_family: {missing_role_families}"
            )

        self._by_id_map = id_map
        self._by_alias_map = alias_map

        # Precompile single combined regexes across all roles for <1 ms classification
        all_exclusions = sorted(
            {kw for role in self.roles for kw in role._exclusion_set},
            key=len,
            reverse=True,
        )
        self._all_exclusions_regex = (
            re.compile(
                r"(?<![a-z0-9])(" + "|".join(re.escape(k) for k in all_exclusions) + r")(?![a-z0-9])",
                re.I,
            )
            if all_exclusions
            else None
        )

        all_single_cues = sorted(
            {c for role in self.roles for c in role._single_cues},
            key=len,
            reverse=True,
        )
        self._all_single_cues_regex = (
            re.compile(
                r"(?<![a-z0-9])(" + "|".join(re.escape(c) for c in all_single_cues) + r")(?![a-z0-9])",
                re.I,
            )
            if all_single_cues
            else None
        )

        partial_aliases = sorted(
            {a for role in self.roles for a in role._alias_set},
            key=len,
            reverse=True,
        )
        self._all_partial_aliases_regex = (
            re.compile(
                r"(?<![a-z0-9])(" + "|".join(re.escape(a) for a in partial_aliases) + r")(?![a-z0-9])",
                re.I,
            )
            if partial_aliases
            else None
        )
        self._alias_to_entry = {
            a: role for role in self.roles for a in role._normalized_aliases
        }
