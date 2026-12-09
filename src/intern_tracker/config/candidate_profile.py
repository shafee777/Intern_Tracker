"""Candidate profile schema, strict validation, and cached loader."""

from __future__ import annotations

import json
from enum import Enum
from pathlib import Path
from typing import Any

from pydantic import (
    BaseModel,
    ConfigDict,
    StrictBool,
    StrictInt,
    StrictStr,
    ValidationError,
    field_validator,
)

from intern_tracker.config.settings import DATA_DIR
from intern_tracker.logging_config import get_logger

logger = get_logger("candidate_profile")

DEFAULT_PROFILE_PATH = DATA_DIR / "candidate_profile.json"


class CandidateProfileError(ValueError):
    """Raised when candidate profile loading or validation fails."""


class ExperienceStatus(str, Enum):
    FRESHER = "FRESHER"
    STUDENT = "STUDENT"
    GRADUATE = "GRADUATE"
    PROFESSIONAL = "PROFESSIONAL"


class RemotePreference(str, Enum):
    REMOTE_INDIA = "REMOTE_INDIA"
    REMOTE_GLOBAL = "REMOTE_GLOBAL"
    ONSITE = "ONSITE"
    HYBRID = "HYBRID"


class EmploymentPreference(str, Enum):
    INTERNSHIP = "INTERNSHIP"
    FULL_TIME = "FULL_TIME"
    APPRENTICESHIP = "APPRENTICESHIP"
    CONTRACT = "CONTRACT"
    PART_TIME = "PART_TIME"


class ExperiencePreference(str, Enum):
    INTERNSHIP = "INTERNSHIP"
    STUDENT = "STUDENT"
    GRADUATE = "GRADUATE"
    FRESHER = "FRESHER"
    ENTRY_LEVEL = "ENTRY_LEVEL"


def _validate_enum_value(field: str, raw: Any, enum_cls: type[Enum]) -> Enum:
    accepted = [m.value for m in enum_cls]
    if not isinstance(raw, str):
        raise ValueError(
            f"Invalid type for '{field}': expected str in {accepted}, got {type(raw).__name__}"
        )
    try:
        return enum_cls(raw)
    except ValueError as exc:
        raise ValueError(
            f"Invalid enum value for '{field}': received {raw!r}; accepted values are {accepted}"
        ) from exc


class EducationConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    degree: StrictStr
    field: StrictStr
    graduation_year: StrictInt
    institution: StrictStr
    experience_status: ExperienceStatus

    @field_validator("graduation_year", mode="before")
    @classmethod
    def check_graduation_year(cls, value: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(
                f"Invalid type for 'education.graduation_year': expected int, got {type(value).__name__}"
            )
        if not (2000 <= value <= 2100):
            raise ValueError(
                f"Invalid value for 'education.graduation_year': {value} must be in [2000, 2100]"
            )
        return value

    @field_validator("experience_status", mode="before")
    @classmethod
    def check_experience_status(cls, value: Any) -> ExperienceStatus:
        return _validate_enum_value("education.experience_status", value, ExperienceStatus)  # type: ignore[return-value]


class GeographyConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    home_country: StrictStr
    preferred_countries: list[StrictStr]
    remote_preferences: list[RemotePreference]
    relocation_open: StrictBool | None

    @field_validator("relocation_open", mode="before")
    @classmethod
    def check_relocation_open(cls, value: Any) -> bool | None:
        if value is not None and not isinstance(value, bool):
            raise ValueError(
                f"Invalid value for 'geography.relocation_open': expected bool or null, got {value!r} ({type(value).__name__})"
            )
        return value

    @field_validator("remote_preferences", mode="before")
    @classmethod
    def check_remote_preferences(cls, value: Any) -> list[RemotePreference]:
        if not isinstance(value, list):
            raise ValueError(
                f"Invalid type for 'geography.remote_preferences': expected list, got {type(value).__name__}"
            )
        return [
            _validate_enum_value("geography.remote_preferences", item, RemotePreference)  # type: ignore[misc]
            for item in value
        ]


class SkillAreasConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    programming: list[StrictStr]
    software_engineering: list[StrictStr]
    ai_ml: list[StrictStr]
    data: list[StrictStr]
    infrastructure: list[StrictStr]


class CandidateProfile(BaseModel):
    """Closed-schema candidate profile model."""

    model_config = ConfigDict(extra="forbid")

    profile_version: StrictStr
    education: EducationConfig
    geography: GeographyConfig
    employment_preferences: list[EmploymentPreference]
    experience_preferences: list[ExperiencePreference]
    skill_areas: SkillAreasConfig

    @field_validator("employment_preferences", mode="before")
    @classmethod
    def check_employment_preferences(cls, value: Any) -> list[EmploymentPreference]:
        if not isinstance(value, list):
            raise ValueError(
                f"Invalid type for 'employment_preferences': expected list, got {type(value).__name__}"
            )
        return [
            _validate_enum_value("employment_preferences", item, EmploymentPreference)  # type: ignore[misc]
            for item in value
        ]

    @field_validator("experience_preferences", mode="before")
    @classmethod
    def check_experience_preferences(cls, value: Any) -> list[ExperiencePreference]:
        if not isinstance(value, list):
            raise ValueError(
                f"Invalid type for 'experience_preferences': expected list, got {type(value).__name__}"
            )
        return [
            _validate_enum_value("experience_preferences", item, ExperiencePreference)  # type: ignore[misc]
            for item in value
        ]


_PROFILE_CACHE: dict[Path, CandidateProfile] = {}


def _format_validation_error(exc: ValidationError) -> str:
    parts: list[str] = []
    for err in exc.errors():
        loc = ".".join(str(x) for x in err.get("loc", ())) or "<root>"
        msg = err.get("msg", "validation error")
        parts.append(f"{loc}: {msg}")
    return "; ".join(parts)


def _warn_on_empty_lists(model: CandidateProfile) -> None:
    list_checks = {
        "geography.preferred_countries": model.geography.preferred_countries,
        "geography.remote_preferences": model.geography.remote_preferences,
        "employment_preferences": model.employment_preferences,
        "experience_preferences": model.experience_preferences,
        "skill_areas.programming": model.skill_areas.programming,
        "skill_areas.software_engineering": model.skill_areas.software_engineering,
        "skill_areas.ai_ml": model.skill_areas.ai_ml,
        "skill_areas.data": model.skill_areas.data,
        "skill_areas.infrastructure": model.skill_areas.infrastructure,
    }
    for field_name, items in list_checks.items():
        if len(items) == 0:
            logger.warning(
                "Candidate profile field is an empty list",
                extra={"field": field_name},
            )


def _parse_and_validate(profile: dict[str, Any]) -> CandidateProfile:
    if not isinstance(profile, dict):
        raise CandidateProfileError(
            f"Candidate profile root must be a JSON object (dict), got {type(profile).__name__}"
        )
    try:
        model = CandidateProfile.model_validate(profile)
    except ValidationError as exc:
        raise CandidateProfileError(
            f"Candidate profile validation failed: {_format_validation_error(exc)}"
        ) from exc
    _warn_on_empty_lists(model)
    return model


def validate_candidate_profile(profile: dict[str, Any]) -> None:
    """Validate a candidate profile dictionary; raises CandidateProfileError on failure."""
    _parse_and_validate(profile)


def load_candidate_profile(path: str | Path | None = None) -> CandidateProfile:
    """Load and validate candidate profile JSON from disk."""
    target = Path(path) if path is not None else DEFAULT_PROFILE_PATH
    if not target.exists():
        raise CandidateProfileError(f"Candidate profile file not found: {target}")

    raw_text = target.read_text(encoding="utf-8")
    try:
        raw_obj = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise CandidateProfileError(
            f"Malformed JSON in candidate profile '{target}': {exc.msg} (byte offset {exc.pos})"
        ) from exc

    return _parse_and_validate(raw_obj)


def get_candidate_profile(path: str | Path | None = None) -> CandidateProfile:
    """Return cached CandidateProfile keyed by resolved file path."""
    target = (Path(path) if path is not None else DEFAULT_PROFILE_PATH).resolve()
    cached = _PROFILE_CACHE.get(target)
    if cached is not None:
        return cached
    loaded = load_candidate_profile(target)
    _PROFILE_CACHE[target] = loaded
    return loaded


def clear_candidate_profile_cache() -> None:
    """Clear the cached candidate profiles."""
    _PROFILE_CACHE.clear()


get_candidate_profile.cache_clear = clear_candidate_profile_cache  # type: ignore[attr-defined]
