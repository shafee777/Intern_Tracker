"""Configuration package preserving original config.py exports plus candidate profile loader."""

from intern_tracker.config.automation import (
    AutomationConfig,
    AutomationConfigError,
    FreshnessPolicyConfig,
    LifecyclePolicyConfig,
    ProviderScheduleConfig,
    SchedulerPolicyConfig,
    clear_automation_config_cache,
    get_automation_config,
    load_automation_config,
)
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
    "AutomationConfig",
    "AutomationConfigError",
    "CandidateProfile",
    "CandidateProfileError",
    "DATA_DIR",
    "DEFAULT_SQLITE_PATH",
    "EmploymentPreference",
    "ExperiencePreference",
    "ExperienceStatus",
    "FreshnessPolicyConfig",
    "LifecyclePolicyConfig",
    "PROJECT_ROOT",
    "ProviderScheduleConfig",
    "RemotePreference",
    "SchedulerPolicyConfig",
    "Settings",
    "clear_automation_config_cache",
    "clear_candidate_profile_cache",
    "get_automation_config",
    "get_candidate_profile",
    "get_settings",
    "load_automation_config",
    "load_candidate_profile",
    "validate_candidate_profile",
]
