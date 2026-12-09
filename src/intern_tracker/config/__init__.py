"""Configuration package preserving original config.py exports plus candidate profile loader."""

from intern_tracker.config.candidate_profile import (
    CandidateProfile,
    CandidateProfileError,
    EmploymentPreference,
    ExperiencePreference,
    ExperienceStatus,
    RemotePreference,
    clear_candidate_profile_cache,
    get_candidate_profile,
    load_candidate_profile,
    validate_candidate_profile,
)
from intern_tracker.config.settings import (
    DATA_DIR,
    DEFAULT_SQLITE_PATH,
    PROJECT_ROOT,
    Settings,
    get_settings,
)

__all__ = [
    "CandidateProfile",
    "CandidateProfileError",
    "DATA_DIR",
    "DEFAULT_SQLITE_PATH",
    "EmploymentPreference",
    "ExperiencePreference",
    "ExperienceStatus",
    "PROJECT_ROOT",
    "RemotePreference",
    "Settings",
    "clear_candidate_profile_cache",
    "get_candidate_profile",
    "get_settings",
    "load_candidate_profile",
    "validate_candidate_profile",
]
