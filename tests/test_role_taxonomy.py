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


def test_taxonomy_covers_all_15_families_and_role_independent_entries() -> None:
    tax = load_role_taxonomy()
    assert tax.version == "1.1"
    assert len(tax.families) == 15
    present_families = {r.role_family for r in tax.roles}
    assert present_families == {f for f in RoleFamily}

    role_ids = [r.role_id for r in tax.roles]
    assert len(role_ids) == len(set(role_ids))

    # Role definitions are independent of employment_type
    for role in tax.roles:
        assert role.employment_type is None

    for expected_id in (
        "software_engineer",
        "full_stack_engineer",
        "backend_engineer",
        "frontend_engineer",
        "mobile_engineer",
        "ai_ml_engineer",
        "generative_ai_engineer",
        "ai_research_engineer",
        "ai_platform_engineer",
        "data_engineer",
        "data_scientist",
        "mlops_engineer",
        "analytics_engineer",
        "data_analyst",
        "cloud_infrastructure_engineer",
        "devops_sre_engineer",
        "security_engineer",
        "qa_automation_engineer",
        "embedded_systems_engineer",
        "robotics_iot_engineer",
        "forward_deployed_solutions_engineer",
        "product_management",
        "business_technology_analyst",
        "enterprise_technology_consultant",
        "developer_relations_engineer",
        "other_technical_specialist",
    ):
        assert tax.by_id(expected_id) is not None


def test_role_entries_closed_schema_and_normalized_unique_aliases() -> None:
    raw = _raw_taxonomy()
    allowed_keys = set(RoleEntry.model_fields.keys()) - {"employment_type"}
    seen_aliases: set[str] = set()
    for raw_role in raw["roles"]:
        assert set(raw_role.keys()) == allowed_keys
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


def test_classifier_never_infers_employment_type_and_matches_aliases_cues_exclusions() -> None:
    tax = load_role_taxonomy()

    exact_titles = [
        ("Software Engineering Intern", "SOFTWARE_ENGINEERING", "Software Engineer"),
        ("SDE Intern", "SOFTWARE_ENGINEERING", "Software Engineer"),
        ("Software Engineer", "SOFTWARE_ENGINEERING", "Software Engineer"),
        ("AI/ML Intern", "AI_ML", "AI/ML Engineer"),
        ("Data Engineering Intern", "DATA_ENGINEERING_ANALYTICS", "Data Engineer"),
        ("Data Engineer", "DATA_ENGINEERING_ANALYTICS", "Data Engineer"),
        ("Cloud Engineer", "CLOUD_INFRASTRUCTURE", "Cloud & Infrastructure Engineer"),
        ("DevOps Engineer", "DEVOPS_RELIABILITY", "DevOps & Site Reliability Engineer"),
        ("Cybersecurity Intern", "CYBERSECURITY", "Security Engineer"),
        ("SDET", "QUALITY_ENGINEERING_TESTING", "QA & SDET Engineer"),
        ("Embedded Software Engineer", "EMBEDDED_SYSTEMS", "Embedded & Systems Engineer"),
        ("Forward Deployed Engineer", "SOLUTIONS_FORWARD_DEPLOYED", "Solutions & Forward Deployed Engineer"),
        ("Associate Product Manager", "PRODUCT_MANAGEMENT", "Product Manager / Product Analyst"),
    ]
    for title, family, canonical in exact_titles:
        res = classify_role(title, taxonomy=tax)
        assert res.confidence == "HIGH"
        assert res.classification_method == "ALIAS_EXACT"
        assert res.role_family == family
        assert res.canonical_role == canonical
        # Classifier must NEVER infer employment_type
        assert res.employment_type is None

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
        assert res.employment_type is None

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
        assert res.employment_type is None

    res_low = classify_role(
        "Technologist Fellow",
        "Collaborate with engineers to write code for internal tools.",
        taxonomy=tax,
    )
    assert res_low.confidence == "LOW"
    assert res_low.classification_method == "DESCRIPTION_CUE"
    assert len(res_low.matched_cues) == 1

    res_ex = classify_role("Senior Software Engineer I", "Requires 5+ years experience.", taxonomy=tax)
    assert res_ex.confidence == "UNKNOWN"
    assert res_ex.classification_method == "EXCLUDED"
    assert "senior" in res_ex.matched_exclusions

    res_unk = classify_role("Chief Happiness Ninja", None, taxonomy=tax)
    assert res_unk.confidence == "UNKNOWN"
    assert res_unk.classification_method == "INSUFFICIENT_EVIDENCE"
    assert res_unk.canonical_role is None

    # Generic 'customer' mention must not misclassify non-solutions roles as SOLUTIONS_FORWARD_DEPLOYED
    res_pm = classify_role(
        "Product Manager II",
        "Partner with customer research and product analytics teams.",
        taxonomy=tax,
    )
    assert res_pm.role_family != "SOLUTIONS_FORWARD_DEPLOYED"


def test_reviewed_broad_and_ambiguous_titles() -> None:
    tax = load_role_taxonomy()

    # Broad generic titles without description MUST return UNKNOWN
    for broad_title in (
        "Graduate Engineer Trainee",
        "Product Engineer",
        "System Engineer",
        "Customer Engineer",
        "Member of Technical Staff",
        "Associate Member of Technical Staff",
        "Technology Analyst",
        "Research Engineer",
    ):
        r = classify_role(broad_title, None, taxonomy=tax)
        assert r.confidence == "UNKNOWN", f"{broad_title} should be UNKNOWN without description"
        assert r.classification_method == "INSUFFICIENT_EVIDENCE"
        assert r.employment_type is None

    # Disambiguated via description responsibilities -> MEDIUM
    r_mts_swe = classify_role(
        "Member of Technical Staff",
        "Work on backend development, build REST API, and write code.",
        taxonomy=tax,
    )
    assert r_mts_swe.role_family == "SOFTWARE_ENGINEERING"
    assert r_mts_swe.confidence == "MEDIUM"

    r_mts_ai = classify_role(
        "Member of Technical Staff",
        "Build machine learning pipelines, train models, and deploy LLM services.",
        taxonomy=tax,
    )
    assert r_mts_ai.role_family == "AI_ML"
    assert r_mts_ai.confidence == "MEDIUM"

    r_tech_analyst = classify_role(
        "Technology Analyst",
        "Use SQL for application development and gather requirements.",
        taxonomy=tax,
    )
    assert r_tech_analyst.role_family in {"BUSINESS_TECHNOLOGY_ANALYSIS", "SOFTWARE_ENGINEERING"}
    assert r_tech_analyst.confidence == "MEDIUM"

    r_sys_sre = classify_role(
        "System Engineer",
        "Manage network operations and incident response across production clusters.",
        taxonomy=tax,
    )
    assert r_sys_sre.role_family in {"DEVOPS_RELIABILITY", "CLOUD_INFRASTRUCTURE"}
    assert r_sys_sre.confidence == "MEDIUM"

    r_cust = classify_role(
        "Customer Engineer",
        "Lead deployment, customer workshops, and technical integration.",
        taxonomy=tax,
    )
    assert r_cust.role_family == "SOLUTIONS_FORWARD_DEPLOYED"
    assert r_cust.confidence == "MEDIUM"

    r_prod_swe = classify_role(
        "Product Engineer",
        "Develop software features, build REST API endpoints, and write code.",
        taxonomy=tax,
    )
    assert r_prod_swe.role_family == "SOFTWARE_ENGINEERING"
    assert r_prod_swe.confidence == "MEDIUM"

    r_get_ent = classify_role(
        "Graduate Engineer Trainee",
        "Complete enterprise delivery rotation supporting ERP configuration and SAP modules.",
        taxonomy=tax,
    )
    assert r_get_ent.role_family == "ENTERPRISE_TECHNOLOGY_CONSULTING"
    assert r_get_ent.confidence == "MEDIUM"

    r_res = classify_role(
        "Research Engineer",
        "Conduct deep learning research, author publications, and run experiments.",
        taxonomy=tax,
    )
    assert r_res.role_family == "AI_ML"
    assert r_res.confidence == "MEDIUM"

    # Associate Software Engineer classifies role family from explicit 'Software Engineer', without inferring employment/level
    r_ase = classify_role("Associate Software Engineer", None, taxonomy=tax)
    assert r_ase.role_family == "SOFTWARE_ENGINEERING"
    assert r_ase.confidence == "HIGH"
    assert r_ase.employment_type is None

    # Phase 4.3: New-ATS role aliases and non-exclusion when 'senior' only appears in collaborative JD text
    r_phase43_cases = [
        (
            "Software Engineer - Systems & Reliability",
            "Collaborate with senior engineers on scalable services and incident response.",
            {"SOFTWARE_ENGINEERING", "DEVOPS_RELIABILITY"},
        ),
        ("Core Platform Engineer", "Build distributed cloud infrastructure.", {"CLOUD_INFRASTRUCTURE"}),
        ("Site Operations Engineer", "Operate cloud servers.", {"CLOUD_INFRASTRUCTURE"}),
        ("Server Administrator Engineer", "Manage Linux hosts.", {"CLOUD_INFRASTRUCTURE"}),
        ("Embedded Software Developer", "Write C firmware.", {"EMBEDDED_SYSTEMS"}),
        ("QA Engineer Applied AI", "Write automated tests for LLM pipelines.", {"QUALITY_ENGINEERING_TESTING"}),
        ("AI Native Builder", "Ship agentic AI workflows.", {"AI_ML"}),
        ("Associate Product Manager", "Define roadmap and product specs.", {"PRODUCT_MANAGEMENT"}),
    ]
    for title, desc, allowed_families in r_phase43_cases:
        res = classify_role(title, desc, taxonomy=tax)
        assert res.role_family in allowed_families, f"{title} got {res.role_family} ({res.classification_method})"
        assert res.confidence in {"HIGH", "MEDIUM"}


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
        assert res.employment_type is None


def test_performance_bounds() -> None:
    clear_role_taxonomy_cache()
    t0 = time.perf_counter()
    tax = get_role_taxonomy()
    load_ms = (time.perf_counter() - t0) * 1000
    assert load_ms < 600.0, f"Taxonomy load took {load_ms:.2f} ms"

    desc_200_words = " ".join(
        ["We build scalable backend services using Python, FastAPI, PostgreSQL, and REST APIs."] * 16
    )
    classify_role("Early Career Engineering Fellow", desc_200_words, taxonomy=tax)
    t1 = time.perf_counter()
    for _ in range(20):
        classify_role("Early Career Engineering Fellow", desc_200_words, taxonomy=tax)
    avg_ms = ((time.perf_counter() - t1) * 1000) / 20
    assert avg_ms < 15.0, f"classify_role averaged {avg_ms:.2f} ms"
