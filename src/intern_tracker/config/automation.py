"""Externalized automation, scheduler, provider, freshness, and lifecycle policy config."""

from __future__ import annotations

import json
import os
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from intern_tracker.config.settings import DATA_DIR
from intern_tracker.logging_config import get_logger

logger = get_logger("automation_config")

DEFAULT_AUTOMATION_CONFIG_PATH = DATA_DIR / "automation_config.json"


class AutomationConfigError(ValueError):
    """Raised when automation configuration loading or validation fails."""


class SchedulerPolicyConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    default_interval_minutes: int = Field(default=60, ge=1, le=10080)
    min_interval_minutes: int = Field(default=30, ge=1, le=1440)
    lease_ttl_seconds: int = Field(default=1800, ge=30, le=86400)
    heartbeat_interval_seconds: int = Field(default=15, ge=1, le=300)
    shutdown_grace_seconds: int = Field(default=30, ge=1, le=300)


class FreshnessPolicyConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fresh_max_days: int = Field(default=7, ge=0, le=365)
    recent_max_days: int = Field(default=30, ge=1, le=365)
    aging_max_days: int = Field(default=60, ge=1, le=730)

    @model_validator(mode="after")
    def validate_ascending_thresholds(self) -> FreshnessPolicyConfig:
        if not (self.fresh_max_days <= self.recent_max_days <= self.aging_max_days):
            raise ValueError(
                "Freshness thresholds must satisfy fresh_max_days <= recent_max_days <= aging_max_days"
            )
        return self


class LifecyclePolicyConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dry_run: bool = True
    allow_auto_closure: bool = False
    missing_runs_before_closure: int = Field(default=2, ge=1, le=20)
    allow_empty_board_closure: bool = False
    snapshot_capable_providers: list[str] = Field(
        default_factory=lambda: ["Greenhouse", "Lever", "Ashby"]
    )


class ProviderScheduleConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    interval_minutes: int = Field(default=60, ge=1, le=10080)
    concurrency: int = Field(default=2, ge=1, le=16)
    host_concurrency: int = Field(default=1, ge=1, le=8)
    request_delay_seconds: float = Field(default=1.0, ge=0.0, le=60.0)
    inter_company_delay_seconds: float = Field(default=0.5, ge=0.0, le=60.0)
    max_retries: int = Field(default=3, ge=0, le=10)
    cooldown_minutes: int = Field(default=20, ge=1, le=10080)
    cooldown_failure_threshold: int = Field(default=3, ge=1, le=20)
    skip_unsupported: bool = False


class AutomationConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    config_version: str = "4.4.0"
    scheduler: SchedulerPolicyConfig = Field(default_factory=SchedulerPolicyConfig)
    freshness: FreshnessPolicyConfig = Field(default_factory=FreshnessPolicyConfig)
    lifecycle: LifecyclePolicyConfig = Field(default_factory=LifecyclePolicyConfig)
    providers: dict[str, ProviderScheduleConfig] = Field(default_factory=dict)

    def get_provider_policy(self, provider: str) -> ProviderScheduleConfig:
        if provider in self.providers:
            return self.providers[provider]
        for key, cfg in self.providers.items():
            if key.lower() == provider.lower():
                return cfg
        return ProviderScheduleConfig()


_CONFIG_CACHE: dict[Path, AutomationConfig] = {}


def clear_automation_config_cache() -> None:
    _CONFIG_CACHE.clear()


def load_automation_config(path: str | Path | None = None) -> AutomationConfig:
    env_override = os.getenv("AUTOMATION_CONFIG_PATH", "").strip()
    resolved = Path(path or env_override or DEFAULT_AUTOMATION_CONFIG_PATH).resolve()
    if not resolved.exists():
        if path is None and not env_override:
            return AutomationConfig()
        raise AutomationConfigError(f"Automation config file not found: {resolved}")

    try:
        raw = json.loads(resolved.read_text(encoding="utf-8"))
        return AutomationConfig.model_validate(raw)
    except (OSError, json.JSONDecodeError, ValidationError) as exc:
        raise AutomationConfigError(f"Invalid automation config at {resolved}: {exc}") from exc


def get_automation_config(path: str | Path | None = None) -> AutomationConfig:
    env_override = os.getenv("AUTOMATION_CONFIG_PATH", "").strip()
    resolved = Path(path or env_override or DEFAULT_AUTOMATION_CONFIG_PATH).resolve()
    if resolved not in _CONFIG_CACHE:
        _CONFIG_CACHE[resolved] = load_automation_config(resolved if resolved.exists() else path)
    return _CONFIG_CACHE[resolved]
