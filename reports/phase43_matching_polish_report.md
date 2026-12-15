# Phase 4.3 — Matching Polish & Ranking Hygiene Report

**Generated:** 2026-12-15  
**Database:** `data/intern_tracker.db` (backup created prior to updates at `intern_tracker.db.bak_pre_phase43`, 184,258,560 bytes)  
**Evaluation Profile:** `data/candidate_profile.json`  
**Architecture Policy:** 100% deterministic (zero LLM dependencies; connectors and normalization remain isolated from matching and candidate profile).

---

## 1. Executive Summary

Phase 4.3 resolved the false-positive and extraction gaps exposed by the expanded Phase 4.2 dataset (**6,431** active jobs across **7** ATS platforms and **208** companies; **2,092** India / `REMOTE_INDIA` jobs).

| Metric | Before Phase 4.3 (Post-4.2) | After Phase 4.3 | Delta |
|---|---:|---:|---:|
| Active jobs in DB | 6,431 | 6,431 | 0 (preserved) |
| India / `REMOTE_INDIA` jobs | 2,092 | 2,092 | 0 |
| Global `experience_level == UNKNOWN` jobs | 869 | 594 | -275 |
| Global `experience_level == SENIOR` jobs | 3,469 | 3,686 | +217 |
| Global `experience_level == MID_LEVEL` jobs | 1,808 | 1,887 | +79 |
| Strict early-career matches (`--include-unknown-exp=False`) | 27 | **10** | -17 (all verified FPs / experienced / non-tech) |
| Relaxed total matches (`--include-unknown-exp=True`) | 136 (27 strict + 109 unknown) | **43** (10 strict + 33 unknown) | -93 |
| SQLite `PRAGMA integrity_check` | `ok` | **`ok`** | Preserved |
| SQLite `PRAGMA foreign_key_check` | 0 errors | **0 errors** | Preserved |
| Pytest suite (excluding 2 legacy unmodified tests) | 102 passed, 2 deselected | **104 passed, 2 deselected** | +2 Phase 4.3 tests |

---

## 2. Audit Root Causes Addressed

1. **PhonePe Employee Benefits Footer False `INTERNSHIP` & Conflicts (Workstreams A & E):**
   - SmartRecruiters PhonePe descriptions include `"Additional Information PhonePe Full Time Employee Benefits (Not applicable for Intern or Contract Roles) ..."`.
   - `EXPLICIT_INTERNSHIP_RX` previously matched `"Intern"` inside `"Not applicable for Intern"`, falsely classifying senior/experienced roles (`Zonal Head Premium`, `Risk Investigator, T&S Ops`, `System Admin 2`) as `INTERNSHIP`, and creating false `UNKNOWN` conflicts on `Software Engineer - Backend (5-7) YOE, Core` and `Platform Engineer 2`.
2. **Negated Internship Phrasing (`Composio - APM - integrations`):**
   - Explicitly states `"Experience: 2-4 years"` and `"It is not internship-shaped"`. `"internship"` previously triggered `EXPLICIT_INTERNSHIP_RX`, yielding `INTERNSHIP` + false `UNKNOWN` conflict, pushing a 2–4 year APM role into strict early-career matches.
3. **Parenthesized `YOE` / `Years` & Compatible Ranges (Workstream A):**
   - `(5-7) YOE`, `(2 to 4 Years)`, `5+ YOE`, `3+ yrs`, `Minimum 2 years`, `At least 4 years`, and `2–5 years of relevant experience` were partially missed.
   - Overlapping compatible bounds such as `"Minimum 1 year"` alongside `"1 to 3 Years"` triggered artificial `ENTRY_LEVEL` vs `MID_LEVEL` `UNKNOWN` conflicts instead of resolving to `(1.0, 3.0)` `MID_LEVEL`.
4. **Underscore/Delimiter Seniority Boundaries (Workstream B):**
   - `IN_RBIC_Senior Engineer_FLM_ChkP/MFO2.1` bypassed `\b...\b` boundaries adjacent to `_`, and `HOD - FnB Content` / `AVP - ...` / Grade-2 titles (`Platform Engineer 2`, `System Admin 2`, `Captain 2`) lacked coverage.
   - Collaborating phrases in descriptions (e.g. `"work closely with senior engineers"`) could trigger false `SENIOR` conflicts on internships, while `Junior Architect` needed explicit protection from `Architect` seniority exclusion.
5. **Phase 4.2 Non-Technical False Positives vs Protected Tech Roles (Workstream C):**
   - Blocked `Legal Analyst`, `Growth Strategy`, `Event Marketing`, `CA Industrial Trainee`, `Graphic Designer`, `Videographer`, `Video Editor`, `Risk Investigator`, `City CEO`, `Tele-Sales`, `Visa Expert`, `CREW Captain`, `Captain 2`, `Motion Designer 1`, `Brand Designer I`, `Associate Designer`, `Talent Management Specialist`, `Talent Analytics Specialist`, `Operations Analyst, Programmatic Ads`, `Business Management Associate`, `ex-Founders`, etc.
   - Protected legitimate tech titles (`Growth Engineer`, `Technical Risk Engineer`, `Security Engineer`, `AI Engineer`, `AI Native Builder`, `Technical Solutions Engineer`, `Forward Deployed Engineer`, `QA Engineer Applied AI`, `Platform Engineer`, `Data Engineer`, `Developer Relations Engineer`, `Junior Architect`, `Embedded Software Developer`).
6. **Role Taxonomy & SmartRecruiters Boilerplate Hygiene (Workstreams D & F):**
   - Added missing role aliases in `data/role_taxonomy.json` (`Core Platform Engineer`, `Site Operations Engineer`, `Server Administrator Engineer`, `System Administrator`, `Embedded Software Developer`, `Embedded SW Developer`, `QA Engineer Applied AI`, `AI Native Builder`, `Exceptional Engineer`, `Software Engineer - Systems & Reliability` variants).
   - Scoped title-only seniority exclusions (`senior`, `principal`, `director`, `vp`, `manager`, `staff ...`) inside `src/intern_tracker/taxonomy/role_taxonomy.py` so mentioning collaborating `"senior engineers"` in a job description does not nuke valid `Software Engineer` / `AI Engineer` classifications.
   - Trimmed leading SmartRecruiters `Company Description ...` pitches (when followed by `Job Description` / `Responsibilities`) and trailing PhonePe/Swiggy benefits & company footers in `src/intern_tracker/matching/matcher.py`.

---

## 3. Code & Taxonomy Files Updated

| File | Workstreams | Summary of Changes |
|---|---|---|
| `src/intern_tracker/normalization/employment_normalizer.py` | A, B, E | Expanded `PRIOR_INTERNSHIP_CONTEXT_RX` (`not internship-shaped`, `not applicable for Intern`, `other than intern`, `no internships`); added `_strip_non_requirement_sections`; extended `YEARS_RANGE_RX`/`YEARS_MIN_RX` for `(5-7) YOE`, `(2 to 4 Years)`, `5+ YOE`, `3+ yrs`, `Minimum/At least`; expanded graduation/founding/duration boilerplate guards; resolved compatible overlapping 1–3 year bounds; delimiter-tolerant `SENIOR_RX` with collaboration-context & `Junior Architect` guards; prioritized title `INTERNSHIP` over description `Class of 20xx`. |
| `data/role_taxonomy.json` | D | Added verified aliases for `generative_ai_engineer` (`ai native builder`), `cloud_infrastructure_engineer` (`core platform engineer`, `site operations engineer`, `server administrator`, `server administrator engineer`, `system administrator`), `devops_sre_engineer` (`software engineer - systems & reliability` variants), `embedded_systems_engineer` (`embedded software developer`, `embedded sw developer`), `qa_automation_engineer` (`qa engineer applied ai`), `software_engineer` (`exceptional engineer`). |
| `src/intern_tracker/taxonomy/role_taxonomy.py` | D | Scoped seniority-title exclusions (`senior`, `staff ...`, `principal`, `director`, `vp`, `manager`) to `normalized_title` while preserving description-level numeric/functional exclusions (`5+ years`, `7+ years`, `network operations`, `incident response`). |
| `src/intern_tracker/matching/matcher.py` | B, C, E, F | Made `_PROTECTED_TECH_ROLE_RE`, `_NON_TECH_FUNCTION_RE`, `_TECH_TITLE_HINT_RE`, `_EXPLICIT_TITLE_EXPERIENCE_RE`, and `_SENIOR_TITLE_RE` delimiter-tolerant (`(?<![a-z0-9])...(?![a-z0-9])`); added `(5-7) YOE`, `HOD`, `AVP`, Grade-2 level titles, and Phase 4.2/4.3 FP rules while protecting all required engineering roles and `Junior Architect`; stripped SmartRecruiters `Company Description` & PhonePe/Swiggy footers; capped alignment/skills for non-tech if `include_non_tech=True`. |
| `tests/test_job_normalization.py` | G | Added `test_phase43_yoe_negation_and_boilerplate_guards`. |
| `tests/test_role_taxonomy.py` | G | Added Phase 4.3 role taxonomy & collaborative `"senior engineers"` assertions. |
| `tests/test_job_matching.py` | G | Added `test_phase43_false_positives_protected_tech_seniority_and_hygiene`. |

---

## 4. Database Re-Normalization & Integrity Results

All **6,431** jobs were deterministically re-normalized offline using their original connector mappers (`_map_greenhouse_job`, `_map_lever_job`, `_map_ashby_job`, `_map_sr_job`, `_map_oracle_job`, `_map_workday_job`, `_map_workable_job`) preserving raw structured metadata (`experienceLevel`, `typeOfEmployment`, `ManagerLevel`, `workplaceType`).

- **Key-field rows updated:** **1,120 / 6,431**
- **`PRAGMA integrity_check`:** `ok`
- **`PRAGMA foreign_key_check`:** `0` errors
- **Table row counts preserved:** `companies=208`, `company_enrichments=208`, `jobs=6,431`, `job_status_history=6,431`, `job_discovery_runs=115`, `enrichment_field_evidence=1,401`, `enrichment_audit_logs=404`.
- **India / `REMOTE_INDIA` Experience Transitions (2,092 jobs):**
  - `UNKNOWN -> SENIOR`: **82**
  - `UNKNOWN -> MID_LEVEL`: **75**
  - `INTERNSHIP -> SENIOR`: **8** (all PhonePe benefits-footer false internships eliminated)
  - `INTERNSHIP -> UNKNOWN`: **2** (includes `Composio - APM - integrations` -> `UNKNOWN` employment, `MID_LEVEL` `2.0–4.0` yrs -> excluded)
  - `ENTRY_LEVEL -> UNKNOWN`: **12** (primarily `IN_RBIC_Senior Engineer_...` & sales/ops roles without numeric floors or conflicted PhonePe `Platform Engineer 1` metadata)
  - `SENIOR -> MID_LEVEL`: **2**
- **India / `REMOTE_INDIA` Employment Transition:** `INTERNSHIP -> UNKNOWN`: **1** (`Composio - APM - integrations`)

---

## 5. Matching Results — Before vs After (Actual `candidate_profile.json`)

### 5.1 Strict Early-Career Matches (**10** Total; Down from 27)

All 10 strict matches fall in the `STRONG` tier (score 72–98), with all Phase 4.2 false-positive interns/seniors/non-tech removed:

| # | Company | Title | Role Family | Category / Exp | Score | Tier |
|---:|---|---|---|---|---:|---|
| 1 | TrueFoundry | Backend Interns | `SOFTWARE_ENGINEERING` | Internship / `INTERNSHIP` | 98 | STRONG |
| 2 | Rubrik | Software Engineer (UI) - Winter Intern | `SOFTWARE_ENGINEERING` | Internship / `INTERNSHIP` | 98 | STRONG |
| 3 | TrueFoundry | Frontend Intern | `SOFTWARE_ENGINEERING` | Internship / `INTERNSHIP` | 98 | STRONG |
| 4 | Stripe | Software Engineer, New Grad | `SOFTWARE_ENGINEERING` | New Grad Full-time / `GRADUATE` | 98 | STRONG |
| 5 | CRED | fraud analytics engineer | `DATA_ENGINEERING_ANALYTICS` | Fresher Full-time / `ENTRY_LEVEL` | 91 | STRONG |
| 6 | PhonePe | Platform Engineer 1 | `CLOUD_INFRASTRUCTURE` | Fresher Full-time / `ENTRY_LEVEL` | 75 | STRONG |
| 7 | PhonePe | Site Operations Engineer | `CLOUD_INFRASTRUCTURE` | Fresher Full-time / `ENTRY_LEVEL` | 75 | STRONG |
| 8 | Composio | Product Ops Intern | `Other Technical Roles` | Internship / `INTERNSHIP` | 73 | STRONG |
| 9 | Rubrik | Product Management Intern | `PRODUCT_MANAGEMENT` | Internship / `UNKNOWN` | 72 | STRONG |
| 10 | Innovaccer | Apprentice - Clinical Informatics | `BUSINESS_TECHNOLOGY_ANALYSIS` | Apprenticeship / `UNKNOWN` | 72 | STRONG |

> Note: All 6 original baseline strict matches (`TrueFoundry` x2, `Rubrik SWE Intern`, `Stripe New Grad`, `CRED fraud analytics engineer`, `Rubrik PM Intern`) remain intact. Meanwhile all 17 removed strict items were confirmed experienced/non-tech/false-intern postings (PhonePe `Zonal Head Premium`, `Risk Investigator`, `System Admin 2`, `Business Manager`, `Composio - APM - integrations` 2–4 yrs, Swiggy `Captain 2`, `City CEO`, `CREW Captain`, `Visa Expert`, etc.).

### 5.2 Relaxed Unknown-Experience Matches (**33** Unknown + **10** Strict = **43** Total; Down from 136)

Top ranked `UNKNOWN_EXPERIENCE` matches show accurate role taxonomy and clean separation (`early_career = 10` points):

- **STRONG (80–73):** `Atlan - AI Native Builder - Frontend` (`AI_ML`, 80), `Lyzr - Core Platform Engineer – Platform – India` (`CLOUD_INFRASTRUCTURE`, 76), `Smallest.ai - Software Engineer - Systems and Reliablity` (`DEVOPS_RELIABILITY`, 76), `Lyzr - QA Engineer – Applied AI – India` (`QUALITY_ENGINEERING_TESTING`, 73)
- **GOOD (69–50):** `SigNoz - Exceptional Engineer` (`SOFTWARE_ENGINEERING`, 69), `WorldQuant - Data Scientist` (67), `WorldQuant - Quantitative Researcher` (67 & 58), `Bosch - EAD2-JD003 Drive Software Developer` (61), `Rubrik - Software Engineer` / `Software Engineer - IAM` (61), `Oracle - Cloud Support Engineer` (57), `Bosch - Embedded software developer` (56), `JPMorgan Chase - CB Risk Reporting Analyst` (56), `Sarvam AI - Technical Writer` (53), `Uber - Security Specialist` (50), `Bosch - 2026/03: HW Developer` (50)
- **FAIR (48–40):** `Bosch` (`Integration expert`, `Embedded SW Developer` x2, `VM Brakes BSW CAN Developer` x2, `CSW Integration Specialist` x4, `VM Brakes Diagnostic Communication SW`), `Graviton Research Capital - Quantitative Researcher` (44), `Honeywell` (`Advanced R&D Engr/Scientist`, `Advanced Project Engr` x2, `Advanced Cyber Sec Archt/Engr`), `JPMorgan Chase - Commercial & Investment Bank and Firmwide Strategy Head` (41).

### 5.3 Exclusion Distribution (Strict Mode, 6,421 Excluded)

- `outside_preferred_geography`: **4,331**
- `experience_level_senior`: **908**
- `experience_level_mid_level`: **620**
- `non_tech_title`: **298**
- `senior_or_lead_title`: **221**
- `unknown_experience_excluded`: **33**
- `placeholder_posting`: **10**

---

## 6. Test Verification

Executed after all code, taxonomy, test, and database updates:

```powershell
$env:PYTHONPATH="src"; python -m pytest -k "not untouched and not unmodified" -q
```

- **Result:** **104 passed, 2 deselected** in `28.33s` (exit code `0`).
- **Deselected:** Only the 2 pre-existing legacy snapshot guard tests (`*untouched*`, `*unmodified*`).

---

## 7. Remaining Known Limitations

1. **SmartRecruiters Metadata Mismatch (`PhonePe - Platform Engineer 1`):** One of two `Platform Engineer 1` records carries `experienceLevel.label = "Executive"` in SmartRecruiters metadata while its description states `"0–2 years"`. Conservatively flagged as `UNKNOWN` conflict (`0–2 years vs Executive`) rather than silently trusting either field.
2. **Broad `"Staff"` Substring in `"Member of Technical Staff"`:** `_SENIOR_TITLE_RE` matches standalone `staff` inside `Composio - Member of Technical Staff - Enterprise Platform` and `Member Technical Staff - Cloud Infrastructure` (where experience is `UNKNOWN`). In startups using Anthropic/Oracle MTS conventions, MTS can span IC2 through Principal.
3. **Abbreviated Grade Titles Without Explicit Years:** Roles like `Honeywell - Advanced Project Engr` and `JPMorgan Chase - Commercial & Investment Bank and Firmwide Strategy Head (India` sit in `UNKNOWN_EXPERIENCE` (`FAIR` tier, scores 41) when neither title nor description specifies numeric years and `"Head"` sits inside a parenthetical/company-division clause.
4. **Unstructured PDF / JS-Gated Career Portals:** Companies without active connectors remain excluded from ingestion until Phase 5/future connector onboarding.
