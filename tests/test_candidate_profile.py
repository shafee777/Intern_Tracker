"""Tests for candidate profile schema, validation, caching, and preserved config exports."""

from __future__ import annotations

import copy
import json
import logging
from pathlib import Path

import pytest

from intern_tracker import config as config_pkg
from intern_tracker.config import (
    DATA_DIR,
    DEFAULT_SQLITE_PATH,
    PROJECT_ROOT,
    CandidateProfile,
    CandidateProfileError,
    Settings,
    clear_candidate_profile_cache,
    get_candidate_profile,
    get_settings,
    load_candidate_profile,
    validate_candidate_profile,
)


def _valid_dict() -> dict:
    return json.loads((DATA_DIR / "candidate_profile.json").read_text(encoding="utf-8"))


def test_valid_candidate_profile_loads() -> None:
    profile = load_candidate_profile()
    assert isinstance(profile, CandidateProfile)
    assert profile.profile_version == "1.0"
    assert profile.education.degree == "BE"
    assert profile.education.field == "Computer Science and Engineering"
    assert profile.education.graduation_year == 2027
    assert profile.education.institution == "Chennai Institute of Technology"
    assert profile.education.experience_status.value == "FRESHER"
    assert profile.geography.home_country == "India"
    assert profile.geography.preferred_countries == ["India"]
    assert [p.value for p in profile.geography.remote_preferences] == ["REMOTE_INDIA"]
    assert profile.geography.relocation_open is None


def test_missing_file_raises_with_path(tmp_path: Path) -> None:
    missing = tmp_path / "nonexistent_profile.json"
    with pytest.raises(CandidateProfileError) as exc_info:
        load_candidate_profile(missing)
    assert "nonexistent_profile.json" in str(exc_info.value)


def test_malformed_json_raises_with_parser_msg_and_offset(tmp_path: Path) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text('{"profile_version": "1.0", "education": ', encoding="utf-8")
    with pytest.raises(CandidateProfileError) as exc_info:
        load_candidate_profile(bad)
    msg = str(exc_info.value)
    assert "byte offset" in msg


def test_missing_required_top_level_key_raises() -> None:
    data = _valid_dict()
    del data["education"]
    with pytest.raises(CandidateProfileError, match="education"):
        validate_candidate_profile(data)


def test_wrong_type_raises() -> None:
    data = _valid_dict()
    data["education"]["graduation_year"] = "2027"
    with pytest.raises(CandidateProfileError, match="graduation_year"):
        validate_candidate_profile(data)


def test_invalid_enum_names_field_value_and_accepted_set() -> None:
    data = _valid_dict()
    data["employment_preferences"] = ["BOGUS"]
    with pytest.raises(CandidateProfileError) as exc_info:
        validate_candidate_profile(data)
    msg = str(exc_info.value)
    assert "employment_preferences" in msg
    assert "BOGUS" in msg
    assert "INTERNSHIP" in msg


def test_graduation_year_bool_rejected() -> None:
    data = _valid_dict()
    data["education"]["graduation_year"] = True
    with pytest.raises(CandidateProfileError, match="graduation_year"):
        validate_candidate_profile(data)


def test_relocation_open_string_rejected() -> None:
    data = _valid_dict()
    data["geography"]["relocation_open"] = "yes"
    with pytest.raises(CandidateProfileError, match="relocation_open"):
        validate_candidate_profile(data)


def test_unknown_top_level_and_nested_keys_rejected() -> None:
    data = _valid_dict()
    data["unexpected_key"] = 123
    with pytest.raises(CandidateProfileError, match="unexpected_key"):
        validate_candidate_profile(data)

    data2 = copy.deepcopy(_valid_dict())
    data2["education"]["gpa"] = 9.0
    with pytest.raises(CandidateProfileError, match="gpa"):
        validate_candidate_profile(data2)


def test_empty_preferred_countries_allowed_with_warning(caplog: pytest.LogCaptureFixture) -> None:
    data = _valid_dict()
    data["geography"]["preferred_countries"] = []
    with caplog.at_level(logging.WARNING, logger="intern_tracker.candidate_profile"):
        validate_candidate_profile(data)
    assert any("preferred_countries" in rec.message or getattr(rec, "field", "") == "geography.preferred_countries" for rec in caplog.records)


def test_cached_accessor_and_invalidation(tmp_path: Path) -> None:
    clear_candidate_profile_cache()
    p1 = tmp_path / "p1.json"
    d1 = _valid_dict()
    p1.write_text(json.dumps(d1), encoding="utf-8")

    loaded1 = get_candidate_profile(p1)
    loaded1_again = get_candidate_profile(p1)
    assert loaded1 is loaded1_again

    # Edit on disk -> cached until cleared
    d2 = copy.deepcopy(d1)
    d2["education"]["graduation_year"] = 2028
    p1.write_text(json.dumps(d2), encoding="utf-8")
    assert get_candidate_profile(p1).education.graduation_year == 2027

    clear_candidate_profile_cache()
    assert get_candidate_profile(p1).education.graduation_year == 2028

    # Different path misses cache cleanly
    p2 = tmp_path / "p2.json"
    d3 = copy.deepcopy(d1)
    d3["education"]["graduation_year"] = 2026
    p2.write_text(json.dumps(d3), encoding="utf-8")
    assert get_candidate_profile(p2).education.graduation_year == 2026


def test_preserved_config_public_symbols() -> None:
    assert PROJECT_ROOT.name == "Intern_Tracker"
    assert DATA_DIR == PROJECT_ROOT / "data"
    assert DEFAULT_SQLITE_PATH == DATA_DIR / "intern_tracker.db"
    assert callable(get_settings)
    assert isinstance(get_settings(), Settings)
    for sym in ("PROJECT_ROOT", "DATA_DIR", "DEFAULT_SQLITE_PATH", "Settings", "get_settings"):
        assert hasattr(config_pkg, sym)
