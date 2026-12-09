"""Tests for Master Role Taxonomy validation and deterministic offline role classifier."""

from __future__ import annotations

import copy
import json
import time
from pathlib import Path

import pytest

from intern_tracker.config import DATA_DIR
from intern_tracker.taxonomy import (
    RoleEntry,
    RoleFamily,
    TaxonomyError,
    classify_role,
    clear_role_taxonomy_cache,
    get_role_taxonomy,
    load_role_taxonomy,
    normalize_text_token,
)


def _raw_taxonomy() -> dict:
    return json.loads((DATA_DIR / "role_taxonomy.json").read_text(encoding="utf-8"))


def test_taxonomy_covers_all_15_families_and_required_roles() -> None:
    tax = load_role_taxonomy()
    assert tax.version == "1.0"
    assert len(tax.families) == 15
    present_families = {r.role_family for r in tax.roles}
    assert present_families == {f for f in RoleFamily}

    role_ids = [r.role_id for r in tax.roles]
    assert len(role_ids) == len(set(role_ids))

    # Required internship roles
    for req_intern in (
        "software_engineer_intern",
        "sde_intern",
        "full_stack_developer_intern",
        "backend_engineer_intern",
        "frontend_engineer_intern",
        "mobile_engineer_intern",
        "ai_ml_intern",
        "generative_ai_intern",
        "ai_research_intern",
        "data_science_intern",
        "data_engineering_intern",
        "data_analyst_intern",
        "mlops_intern",
        "cloud_devops_intern",
        "sre_platform_intern",
        "cybersecurity_intern",
        "sdet_qa_intern",
        "embedded_systems_intern",
        "forward_deployed_engineer_intern",
        "solutions_engineering_intern",
        "product_management_intern",
    ):
        entry = tax.by_id(req_intern)
        assert entry.employment_type.value == "INTERNSHIP"

    # Required full-time roles
    for req_ft in (
        "graduate_software_engineer_new_grad",
        "software_engineer_1",
        "software_engineer_new_grad",
        "sde_1_new_grad",
        "associate_software_engineer_new_grad",
        "associate_product_engineer_new_grad",
        "entry_level_full_stack_engineer",
        "junior_backend_engineer",
        "junior_frontend_engineer",
        "system_engineer",
        "forward_deployed_engineer",
        "applied_ai_engineer",
        "generative_ai_engineer",
        "associate_ai_ml_engineer",
        "machine_learning_engineer_1",
        "ai_research_engineer_new_grad",
        "associate_solutions_engineer",
        "junior_data_engineer",
        "junior_data_scientist",
        "junior_mlops_engineer",
        "junior_analytics_engineer",
        "data_analyst",
        "product_analyst",
        "business_intelligence_analyst",
    ):
        entry = tax.by_id(req_ft)
        assert entry.employment_type.value == "FULL_TIME"


def test_role_entries_closed_schema_and_normalized_unique_aliases() -> None:
    raw = _raw_taxonomy()
    expected_keys = set(RoleEntry.model_fields.keys())
    seen_aliases: set[str] = set()
    for raw_role in raw["roles"]:
        assert set(raw_role.keys()) == expected_keys
        assert isinstance(raw_role["employment_type"], str)
        for alias in raw_role["title_aliases"]:
            assert alias == normalize_text_token(alias)
            assert alias not in seen_aliases
            seen_aliases.add(alias)


def test_duplicate_alias_raises_taxonomy_error(tmp_path: Path) -> None:
    raw = _raw_taxonomy()
    raw["roles"][1]["title_aliases"].append(raw["roles"][0]["title_aliases"][0])
    bad = tmp_path / "dup_alias.json"
    bad.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(TaxonomyError) as exc_info:
        load_role_taxonomy(bad)
    msg = str(exc_info.value)
    assert raw["roles"][0]["role_id"] in msg
    assert raw["roles"][1]["role_id"] in msg


def test_duplicate_role_id_raises_taxonomy_error(tmp_path: Path) -> None:
    raw = _raw_taxonomy()
    dup = copy.deepcopy(raw["roles"][0])
    dup["title_aliases"] = ["completely unique test alias"]
    raw["roles"].append(dup)
    bad = tmp_path / "dup_id.json"
    bad.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(TaxonomyError, match="Duplicate role_id"):
        load_role_taxonomy(bad)


def test_missing_family_raises_taxonomy_error(tmp_path: Path) -> None:
    raw = _raw_taxonomy()
    raw["roles"] = [r for r in raw["roles"] if r["role_family"] != "OTHER_TECHNICAL"]
    bad = tmp_path / "missing_family.json"
    bad.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(TaxonomyError, match="OTHER_TECHNICAL"):
        load_role_taxonomy(bad)


def test_alias_exact_and_partial_and_cue_and_exclusion_matching() -> None:
    tax = load_role_taxonomy()

    # 10+ ALIAS_EXACT cases
    exact_titles = [
        ("Software Engineering Intern", "SOFTWARE_ENGINEERING"),
        ("SDE Intern", "SOFTWARE_ENGINEERING"),
        ("AI/ML Intern", "AI_ML"),
        ("Data Engineering Intern", "DATA_ENGINEERING_ANALYTICS"),
        ("Cloud Engineer", "CLOUD_INFRASTRUCTURE"),
        ("DevOps Engineer", "DEVOPS_RELIABILITY"),
        ("Cybersecurity Intern", "CYBERSECURITY"),
        ("SDET", "QUALITY_ENGINEERING_TESTING"),
        ("Embedded Software Engineer", "EMBEDDED_SYSTEMS"),
        ("Forward Deployed Engineer", "SOLUTIONS_FORWARD_DEPLOYED"),
        ("Associate Product Manager", "PRODUCT_MANAGEMENT"),
    ]
    for title, family in exact_titles:
        res = classify_role(title, taxonomy=tax)
        assert res.confidence == "HIGH"
        assert res.classification_method == "ALIAS_EXACT"
        assert res.role_family == family

    # 3+ ALIAS_PARTIAL cases
    partial_cases = [
        ("Backend Engineer Intern - Cloud Team (Bengaluru)", "SOFTWARE_ENGINEERING"),
        ("University Graduate Software Engineer — Core Infra", "SOFTWARE_ENGINEERING"),
        ("Junior Data Engineer (Remote-India)", "DATA_ENGINEERING_ANALYTICS"),
    ]
    for title, family in partial_cases:
        res = classify_role(title, taxonomy=tax)
        assert res.confidence == "HIGH"
        assert res.classification_method == "ALIAS_PARTIAL"
        assert res.role_family == family

    # 3+ DESCRIPTION_CUE MEDIUM cases (>=2 distinct cues)
    cue_medium = [
        ("Early Career Rotational Program", "You will build llm pipelines, use a vector database, and test rag architecture.", "AI_ML"),
        ("New Grad Rotational Track", "Focus on automated tests, test frameworks, and a regression suite.", "QUALITY_ENGINEERING_TESTING"),
        ("Graduate Apprentice", "Work on siem alerts, soc triage, and vulnerability scanning.", "CYBERSECURITY"),
    ]
    for title, desc, family in cue_medium:
        res = classify_role(title, desc, taxonomy=tax)
        assert res.confidence == "MEDIUM"
        assert res.classification_method == "DESCRIPTION_CUE"
        assert res.role_family == family
        assert len(res.matched_cues) >= 2

    # 1 DESCRIPTION_CUE LOW case (exactly 1 cue)
    res_low = classify_role(
        "Technologist Fellow",
        "Collaborate with engineers to write code for internal tools.",
        taxonomy=tax,
    )
    assert res_low.confidence == "LOW"
    assert res_low.classification_method == "DESCRIPTION_CUE"
    assert len(res_low.matched_cues) == 1

    # Exclusion keyword triggers EXCLUDED
    res_ex = classify_role("Senior Software Engineer I", "Requires 5+ years experience.", taxonomy=tax)
    assert res_ex.confidence == "UNKNOWN"
    assert res_ex.classification_method == "EXCLUDED"
    assert "senior" in res_ex.matched_exclusions

    # Unknown title with no description
    res_unk = classify_role("Chief Happiness Ninja", None, taxonomy=tax)
    assert res_unk.confidence == "UNKNOWN"
    assert res_unk.classification_method == "INSUFFICIENT_EVIDENCE"
    assert res_unk.canonical_role is None


def test_all_14_ambiguous_title_cases() -> None:
    tax = load_role_taxonomy()

    # 1. Member of Technical Staff (no desc) -> UNKNOWN
    r1 = classify_role("Member of Technical Staff", None, taxonomy=tax)
    assert r1.confidence == "UNKNOWN"
    assert r1.classification_method == "INSUFFICIENT_EVIDENCE"

    # 2. Member of Technical Staff + backend/rest api/write code -> SOFTWARE_ENGINEERING, MEDIUM
    r2 = classify_role(
        "Member of Technical Staff",
        "Work on backend development, build REST API, and write code.",
        taxonomy=tax,
    )
    assert r2.role_family == "SOFTWARE_ENGINEERING"
    assert r2.confidence == "MEDIUM"

    # 3. Member of Technical Staff + machine learning/train models/llm -> AI_ML, MEDIUM
    r3 = classify_role(
        "Member of Technical Staff",
        "Build machine learning pipelines, train models, and deploy LLM services.",
        taxonomy=tax,
    )
    assert r3.role_family == "AI_ML"
    assert r3.confidence == "MEDIUM"

    # 4. Associate Member of Technical Staff (no desc) -> UNKNOWN
    r4 = classify_role("Associate Member of Technical Staff", None, taxonomy=tax)
    assert r4.confidence == "UNKNOWN"

    # 5. Technology Analyst + sql/application development/requirements -> BUSINESS_TECHNOLOGY_ANALYSIS or SOFTWARE_ENGINEERING, MEDIUM
    r5 = classify_role(
        "Technology Analyst",
        "Use SQL for application development and gather requirements.",
        taxonomy=tax,
    )
    assert r5.role_family in {"BUSINESS_TECHNOLOGY_ANALYSIS", "SOFTWARE_ENGINEERING"}
    assert r5.confidence == "MEDIUM"

    # 6. Associate Software Engineer (no desc) -> SOFTWARE_ENGINEERING, HIGH via ALIAS_EXACT
    r6 = classify_role("Associate Software Engineer", None, taxonomy=tax)
    assert r6.role_family == "SOFTWARE_ENGINEERING"
    assert r6.confidence == "HIGH"
    assert r6.classification_method == "ALIAS_EXACT"

    # 7. Software Engineer I (no desc) -> SOFTWARE_ENGINEERING, HIGH via ALIAS_EXACT
    r7 = classify_role("Software Engineer I", None, taxonomy=tax)
    assert r7.role_family == "SOFTWARE_ENGINEERING"
    assert r7.confidence == "HIGH"
    assert r7.classification_method == "ALIAS_EXACT"

    # 8. SDE-1 (no desc) -> SOFTWARE_ENGINEERING, HIGH via ALIAS_EXACT
    r8 = classify_role("SDE-1", None, taxonomy=tax)
    assert r8.role_family == "SOFTWARE_ENGINEERING"
    assert r8.confidence == "HIGH"
    assert r8.classification_method == "ALIAS_EXACT"

    # 9. Graduate Engineer Trainee (no desc) -> ENTERPRISE_TECHNOLOGY_CONSULTING or SOFTWARE_ENGINEERING, HIGH
    r9 = classify_role("Graduate Engineer Trainee", None, taxonomy=tax)
    assert r9.role_family in {"ENTERPRISE_TECHNOLOGY_CONSULTING", "SOFTWARE_ENGINEERING"}
    assert r9.confidence == "HIGH"

    # 10. System Engineer + network operations/incident response -> DEVOPS_RELIABILITY or CLOUD_INFRASTRUCTURE, MEDIUM
    r10 = classify_role(
        "System Engineer",
        "Manage network operations and incident response across production clusters.",
        taxonomy=tax,
    )
    assert r10.role_family in {"DEVOPS_RELIABILITY", "CLOUD_INFRASTRUCTURE"}
    assert r10.confidence == "MEDIUM"

    # 11. Customer Engineer + deployment/customer/integration -> SOLUTIONS_FORWARD_DEPLOYED, MEDIUM
    r11 = classify_role(
        "Customer Engineer",
        "Lead deployment, customer workshops, and technical integration.",
        taxonomy=tax,
    )
    assert r11.role_family == "SOLUTIONS_FORWARD_DEPLOYED"
    assert r11.confidence == "MEDIUM"

    # 12. Product Engineer (no desc) -> SOFTWARE_ENGINEERING or PRODUCT_MANAGEMENT, HIGH or MEDIUM
    r12 = classify_role("Product Engineer", None, taxonomy=tax)
    assert r12.role_family in {"SOFTWARE_ENGINEERING", "PRODUCT_MANAGEMENT"}
    assert r12.confidence in {"HIGH", "MEDIUM"}

    # 13. Research Engineer + deep learning/publications/experiments -> AI_ML, MEDIUM
    r13 = classify_role(
        "Research Engineer",
        "Conduct deep learning research, author publications, and run experiments.",
        taxonomy=tax,
    )
    assert r13.role_family == "AI_ML"
    assert r13.confidence == "MEDIUM"

    # 14. Research Engineer (no desc) -> UNKNOWN
    r14 = classify_role("Research Engineer", None, taxonomy=tax)
    assert r14.confidence == "UNKNOWN"


def test_determinism_original_title_preservation_and_fixtures() -> None:
    tax = load_role_taxonomy()
    raw_title = "  Software   Engineering   Intern (Bengaluru)!!  "
    first = classify_role(raw_title, "Develop software and rest api endpoints.", taxonomy=tax)
    assert first.original_title == raw_title
    for _ in range(20):
        again = classify_role(raw_title, "Develop software and rest api endpoints.", taxonomy=tax)
        assert again == first

    fixtures = json.loads(
        (Path(__file__).parent / "fixtures" / "role_titles.json").read_text(encoding="utf-8")
    )
    assert len(fixtures) >= 30
    for item in fixtures:
        res = classify_role(item["title"], item["description"], taxonomy=tax)
        assert res.original_title == item["title"]
        assert res.role_family == item["expected_family"], item
        assert res.confidence == item["expected_confidence"], item


def test_performance_bounds() -> None:
    clear_role_taxonomy_cache()
    t0 = time.perf_counter()
    tax = get_role_taxonomy()
    load_ms = (time.perf_counter() - t0) * 1000
    # Spec bound: < 200 ms with 3x CI headroom (< 600 ms)
    assert load_ms < 600.0, f"Taxonomy load took {load_ms:.2f} ms"

    desc_200_words = " ".join(
        ["We build scalable backend services using Python, FastAPI, PostgreSQL, and REST APIs."] * 16
    )
    # Warm run + timed run
    classify_role("Early Career Engineering Fellow", desc_200_words, taxonomy=tax)
    t1 = time.perf_counter()
    for _ in range(20):
        classify_role("Early Career Engineering Fellow", desc_200_words, taxonomy=tax)
    avg_ms = ((time.perf_counter() - t1) * 1000) / 20
    # Spec bound: < 5 ms with 3x CI headroom (< 15 ms)
    assert avg_ms < 15.0, f"classify_role averaged {avg_ms:.2f} ms"
