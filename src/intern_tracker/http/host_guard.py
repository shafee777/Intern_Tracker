"""Persistent per-host-family circuit breaker and adaptive throttling store."""

from __future__ import annotations

import json
import os
import random
import threading
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class HostRatePolicy:
    """Rate-limit and circuit-breaker policy for a host family."""

    min_interval_seconds: float = 0.5
    max_interval_seconds: float = 45.0
    base_backoff_seconds: float = 2.0
    max_backoff_seconds: float = 60.0
    trip_after_exhausted_429: int = 2
    cooldown_seconds: float = 1800.0


WORKDAY_HOST_POLICY = HostRatePolicy(
    min_interval_seconds=2.5,
    max_interval_seconds=45.0,
    base_backoff_seconds=4.0,
    max_backoff_seconds=60.0,
    trip_after_exhausted_429=2,
    cooldown_seconds=1800.0,
)
DEFAULT_HOST_POLICY = HostRatePolicy()


def policy_for_host_family(family: str) -> HostRatePolicy:
    if family.endswith("myworkdayjobs.com"):
        return WORKDAY_HOST_POLICY
    return DEFAULT_HOST_POLICY


class HostCircuitStore:
    """Thread-safe persisted per-host-family interval, strike, and cooldown store."""

    def __init__(
        self,
        state_file: str | Path | None = None,
        *,
        now_fn=time.time,
        rng: random.Random | None = None,
    ) -> None:
        self._path = Path(state_file) if state_file is not None else None
        self._now = now_fn
        self._rng = rng or random.Random()
        self._lock = threading.Lock()
        self._families: dict[str, dict[str, float | int | None]] = {}
        self._load()

    def _load(self) -> None:
        if self._path is None:
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(raw, dict):
            return
        for fam, vals in raw.items():
            if not isinstance(vals, dict):
                continue
            interval_val = float(vals.get("interval", 0) or 0)
            self._families[str(fam)] = {
                "interval": interval_val if interval_val > 0 else None,
                "next_ok": 0.0,
                "strikes": int(vals.get("strikes", 0) or 0),
                "open_until": float(vals.get("open_until", 0.0) or 0.0),
            }

    def _save_locked(self) -> None:
        if self._path is None:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            serializable = {
                fam: {k: v for k, v in state.items() if k != "next_ok"}
                for fam, state in self._families.items()
            }
            tmp.write_text(json.dumps(serializable, indent=2), encoding="utf-8")
            os.replace(tmp, self._path)
        except OSError:
            pass

    def _entry_locked(
        self, family: str, min_interval_override: float | None = None
    ) -> dict[str, float | int | None]:
        pol = policy_for_host_family(family)
        default_interval = (
            min_interval_override if min_interval_override is not None else pol.min_interval_seconds
        )
        st = self._families.setdefault(
            family,
            {
                "interval": default_interval,
                "next_ok": 0.0,
                "strikes": 0,
                "open_until": 0.0,
            },
        )
        if st.get("interval") is None:
            st["interval"] = default_interval
        return st

    def check_cooldown(self, family: str) -> float | None:
        """Return unix epoch `open_until` if circuit is currently open, else None."""
        with self._lock:
            until = float(self._families.get(family, {}).get("open_until") or 0.0)
            if until > self._now():
                return until
            return None

    def reserve_delay(self, family: str, *, min_interval_override: float | None = None) -> float:
        """Reserve next request slot and return seconds the caller should sleep."""
        with self._lock:
            st = self._entry_locked(family, min_interval_override=min_interval_override)
            now = self._now()
            interval = float(st.get("interval") or 0.0)
            next_ok = float(st.get("next_ok") or 0.0)
            start = max(now, next_ok)
            jitter = self._rng.uniform(0.0, interval * 0.25) if interval > 0 else 0.0
            st["next_ok"] = start + interval + jitter
            return max(0.0, start - now)

    def record_success(self, family: str, *, min_interval_override: float | None = None) -> None:
        with self._lock:
            pol = policy_for_host_family(family)
            floor = (
                min_interval_override
                if min_interval_override is not None
                else pol.min_interval_seconds
            )
            st = self._entry_locked(family, min_interval_override=min_interval_override)
            current = float(st.get("interval") or floor)
            st["interval"] = max(floor, round(current * 0.9, 3))
            st["strikes"] = 0
            st["open_until"] = 0.0
            self._save_locked()

    def record_rate_limit_step(
        self, family: str, *, min_interval_override: float | None = None
    ) -> float:
        """Double adaptive interval after a 429/503 Retry-After response."""
        with self._lock:
            pol = policy_for_host_family(family)
            st = self._entry_locked(family, min_interval_override=min_interval_override)
            current = max(float(st.get("interval") or 0.5), 0.5)
            new_interval = min(pol.max_interval_seconds, current * 2.0)
            st["interval"] = new_interval
            self._save_locked()
            return new_interval

    def open_circuit(self, family: str, seconds: float) -> float:
        """Park host family for `seconds` and persist to disk."""
        with self._lock:
            st = self._entry_locked(family)
            until = self._now() + max(1.0, float(seconds))
            prev = float(st.get("open_until") or 0.0)
            st["open_until"] = max(prev, until)
            st["strikes"] = 0
            self._save_locked()
            return float(st["open_until"])

    def record_exhausted_429(
        self, family: str, *, cooldown_seconds_override: float | None = None
    ) -> tuple[bool, float | None]:
        """Increment strike counter after retries are exhausted; open circuit if threshold reached."""
        with self._lock:
            pol = policy_for_host_family(family)
            st = self._entry_locked(family)
            strikes = int(st.get("strikes") or 0) + 1
            st["strikes"] = strikes
            if strikes >= pol.trip_after_exhausted_429:
                cd = (
                    float(cooldown_seconds_override)
                    if cooldown_seconds_override is not None
                    else pol.cooldown_seconds
                )
                until = self._now() + max(1.0, cd)
                st["open_until"] = until
                st["strikes"] = 0
                self._save_locked()
                return True, until
            self._save_locked()
            return False, None
