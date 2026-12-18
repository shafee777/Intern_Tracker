# Phase 45 — Company Coverage, Job Quality & Matching Readiness Audit Report

**Date:** `2026-12-18`  
**Database Audited (Read-Only):** `data/intern_tracker.db` (`PRAGMA integrity_check` = `ok`, `PRAGMA foreign_key_check` = `0` violations, `6,431` active jobs, `0` mutations performed)  
**Candidate Profile Source of Truth:** `data/candidate_profile.json` (`2027` BE CSE, India / `REMOTE_INDIA`, Fresher, `INTERNSHIP` / `FULL_TIME` / `APPRENTICESHIP`)  
**Post-Fix Test Suite:** `python -m pytest -q` → **`120 passed in 129.25s`** (`0` deselected, `0` failed)

---

## Executive Summary

Phase 45 audited all **7 workstreams (45.1–45.7)** across the local Windows repository and read-only SQLite baseline (`208` verified companies, `6,431` active `OPEN` jobs, `115` historical discovery runs) before expanding company counts or building Phase 5 features:

1. **45.1 Critical Dry-Run Fix Synced:** Ported the `lifecycle_dry_run` insert/update guard into `src/intern_tracker/services/job_repository.py` (`persist_discovery_result()` and `_apply_existing_job_update()`) and added `test_lifecycle_dry_run_never_persists_lifecycle_mutations` in `tests/test_phase44_automation_lifecycle.py` (`117 -> 118` tests). Verified `lifecycle.dry_run = true` produces **0** `JobLifecycleEvent` rows and **0** `lifecycle_state` / `status` / `consecutive_missing_count` mutations.
2. **45.2 & 45.3 Coverage & Provider Reliability:** `57` companies are `SUCCESS`, `6` are `EMPTY_SUCCESS` (verified boards with zero openings—not failures), `7` are `PARTIAL` (caps/detail 429s), `7` are `BLOCKED` (historical pre-Phase 4.4 Workday 429s), `1` is `FAILED` (ThoughtSpot Workday HTTP `422`), `36` are `UNSUPPORTED` (`26` Workday missing site IDs, `4` Oracle vanity portals, `6` iCIMS anti-bot portals), and `94` `Other` companies have never been attempted on ATS connectors.
3. **45.4 Data Quality Defects Found & Fixed:** Read-only audit found `0` dedup/external-ID/canonical-URL duplicates, `0` missing URLs, `0` invalid dates, `83` empty descriptions (upstream Oracle/SmartRecruiters omissions), and **6 code bugs** in normalization & matching (title parenthesis stripping in `title_normalizer.py`, missing `Chandigarh` in `location_normalizer.py`, `FULL_TIME` overriding title `Intern`, missed `Staff Product Security Engineer` and Bosch `> 3 yrs` / `Additional Information 5+` patterns in `employment_normalizer.py`, and non-engineering/senior leakage in `matcher.py`).
4. **45.5 & 45.6 Matching Precision Improved:** Post-fix matching on the `6,431` local jobs reduced false positives without weakening any eligibility gate:
   - **Strict early-career:** `10 -> 9` matches (`RECENT: 6`, `AGING: 2`, `STALE: 1`) — removed `Innovaccer | Apprentice - Clinical Informatics`.
   - **Relaxed (`--include-unknown-exp`):** `43 -> 25` matches (`19` excluding `STALE`) — eliminated **18** false positives (`11` experienced Bosch roles with `Additional Information 3..7+` / `> 3 yrs` / `Integration expert`, `3` Honeywell `Advanced` senior roles, `1` Oracle `Technical support engineer 2`, `1` `Technical Writer`, and `1` `Clinical Informatics` apprentice, etc.).
   - Added 2 new regression test suites (`test_phase45_audit_normalization_fixes` and `test_phase45_audit_matching_false_positive_regressions`), bringing the full suite to **`120 passed`**.

---

## 45.1 Local Baseline & Dry-Run Sync

- **Environment Verified:** Python `3.12.10`, SQLite integrity `ok`, `0` FK violations, `208` companies, `6,431` active `OPEN` jobs, `115` historical `job_discovery_runs`, `0` `discovery_batch_runs`, `0` `job_lifecycle_events`.
- **Dry-Run Bugfix Ported (`src/intern_tracker/services/job_repository.py`):**
  - `persist_discovery_result()` now computes `effective_lifecycle_dry_run = active_config.lifecycle.dry_run if lifecycle_dry_run is None else lifecycle_dry_run`.
  - When `effective_lifecycle_dry_run=True`, newly inserted jobs stay `lifecycle_state="OPEN"` with `lifecycle_changed_at=None` and write zero `JobLifecycleEvent` rows.
  - `_apply_existing_job_update(..., lifecycle_dry_run=...)` preserves `existing.status`, `existing.is_active`, `existing.lifecycle_state`, `existing.lifecycle_changed_at`, and `existing.consecutive_missing_count` while writing zero `JobStatusHistory` / `JobLifecycleEvent` mutations when `lifecycle_dry_run=True`.
- **Verification:**
  - `python scripts/discover_jobs.py lifecycle-dry-run` exited `0` (`evaluated_jobs: 6431`, `FRESH: 860`, `RECENT: 4351`, `AGING: 589`, `STALE: 631`, `marked_closed: 0`, zero DB writes).
  - `test_lifecycle_dry_run_never_persists_lifecycle_mutations` passed in `tests/test_phase44_automation_lifecycle.py`.

---

## 45.2 Company Coverage Audit (`208` Verified Companies)

All `208` companies in `companies` are `100% VERIFIED` in `company_enrichments`. Latest status per company:

| Latest Status | Companies | Meaning & Actionability |
|---|---:|---|
| **`SUCCESS`** | `57` | Complete or India-filtered API sync succeeded with active jobs (`Greenhouse` 28, `Ashby` 9, `Lever` 5, `Oracle` 5, `SmartRecruiters` 4, `Workday` 4, `Other/Workable` 2). |
| **`EMPTY_SUCCESS`** | `6` | Valid board reachable (`HTTP 200`), currently 0 open roles (`Thoughtworks`, `Fi Money`, `DTCC`, `Ford`, `Icertis`, `HyperVerge`). **Not failures.** |
| **`PARTIAL`** | `7` | Partial coverage due to job/page caps (`SmartRecruiters` Bosch 250/690 cap, `Workable` Tiger Analytics `max_pages=10`) or Workday detail `429` (`Caterpillar`, `Fidelity Investments`, `Flexera`, `Lowe's India`, `Visa`). |
| **`BLOCKED`** | `7` | Historical Workday `HTTP 429` rate-limit blocks (`Aptiv`, `EZE Soft`, `Fractal Analytics`, `HP`, `Target in India`, `UPS`, `Wells Fargo`) captured *before* Phase 4.4 `wdN` cluster serialization. |
| **`FAILED`** | `1` | `ThoughtSpot` (`Workday` `HTTP 422` unprocessable payload). |
| **`UNSUPPORTED`** | `36` | `26` Workday companies lacking verified `*.myworkdayjobs.com` host/site coordinates, `4` Oracle vanity portals (`American Express`, `Dell`, `Goldman Sachs`, `Texas Instruments`), and `6` `iCIMS` anti-bot portals (`AMD`, `Atlassian`, `Hyland`, `Principal Global Services`, `Prodapt`, `ZS Associates`). |
| **`NEVER_ATTEMPTED`** | `94` | `Other` ATS providers without an integrated JSON connector (custom HTML, Polymer, Workable-unmigrated, etc.). |
| **Total** | **`208`** | — |

> **Registry Hygiene Observation:** `4` companies stored with `companies.ats_provider = 'Other'` (`Tiger Analytics`, `Leena AI`, `HyperVerge`, `Innovaccer`) already resolve to `Workable` via `careers_url` / `ConnectorRegistry` (`58` active jobs). Keeping `companies` untouched during Phase 45; can be reconciled cleanly in registry metadata later.

---

## 45.3 Provider Reliability Analysis (`115` Historical Discovery Runs)

| Provider | Runs | `SUCCESS` + `EMPTY` Rate | `PARTIAL` | `FAILED` | `BLOCKED` | `UNSUPPORTED` | Active Jobs (`India`) | Avg Duration | Notes |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| **Ashby** | 10 | **100.0%** (`9` + `1`) | 0 | 0 | 0 | 0 | 123 (123) | 692 ms | Rock-solid JSON API |
| **Lever** | 6 | **100.0%** (`5` + `1`) | 0 | 0 | 0 | 0 | 308 (279) | 4,940 ms | Rock-solid JSON API |
| **Greenhouse** | 29 | **96.6%** (`28` + `0`) | 0 | 1 (`404`) | 0 | 0 | 5,016 (707) | 2,950 ms | Latest `28/28` (`100%`) |
| **SmartRecruiters** | 5 | **80.0%** (`4` + `0`) | 1 (Bosch) | 0 | 0 | 0 | 600 (600) | 130,165 ms | Slow detail fan-out; Bosch capped at `250/690` |
| **Workable** *(via `Other`)* | 4 | **75.0%** (`2` + `1`) | 1 (`max_pages=10`) | 0 | 0 | 0 | 58 (58) | 19,316 ms | Cursor-paginated; Tiger Analytics capped |
| **Oracle** | 12 | **66.7%** (`5` + `3`) | 0 | 0 | 0 | 4 | 243 (243) | 1,274 ms | `8/8` (`100%`) when coordinates known |
| **Workday** | 43 | **9.3%** (`4` + `0`) | 5 (`429`) | 1 (`422`) | 7 (`429`) | 26 | 83 (82) | 7,698 ms | Pre-Phase 4.4 runs; `wdN` cluster throttling now active |
| **iCIMS** | 6 | **0.0%** | 0 | 0 | 0 | 6 | 0 (0) | 0 ms | Intentionally disabled (`skip_unsupported=true`) |

- **Pacing Decision:** No concurrency increases are warranted (`AGENTS.md` rule preserved). Phase 4.4's Workday cluster throttling (`wd*.myworkdayjobs.com`, `concurrency=1`, `request_delay_seconds=2.5`, `inter_company_delay_seconds=3.0`) remains untested in a local persisted batch and is covered in **45.7** soak-test criteria.

---

## 45.4 Job Data Quality Audit (`6,431` Active Jobs, Read-Only)

| Check | Count | Assessment & Action |
|---|---:|---|
| Exact `deduplication_key` / `external_job_id` / `canonical_url` duplicates | **0 / 0 / 0** | Clean DB uniqueness invariants |
| Same `(company, title, normalized_location)` groups | 244 groups (419 extra rows) | Distinct upstream req IDs across teams (e.g., multiple `Staff Software Engineer` reqs) — valid |
| Missing/non-HTTP URLs (`job_url`, `application_url`, `source_url`, `canonical_url`) | **0** | 100% URL completeness |
| Empty descriptions (`description` & `description_text` both empty) | **83** (`1.29%`) | Upstream omissions: `EXL Analytics` (Oracle: 48), `PhonePe` (SR: 24), `Uber` (Oracle: 8), `Honeywell` (Oracle: 2), `Paytm` (Lever: 1) |
| Ultra-short (`<50` chars) / Short (`<150` chars) descriptions | 10 / 65 | Includes `Oracle | Cloud Support Engineer` (`"Technical support engineer 2"`) |
| Invalid dates (future, `<2020`, missing `published_at`) | **0 / 0 / 0** | 100% valid `published_at` |
| Past `application_deadline` (`< 2026-12-18`) | 5 | Barclays (2), Salesforce (3) — advisory signal for future syncs |
| **Title parenthesis/bracket truncation bug** | **Fixed in code** | `title_normalizer.py` `EDGE_PUNCT` stripped `()[]{}`, turning `(SDET)` into `(SDET` and `[Indian OEM]` into `[Indian OEM` |
| **Missing Indian city mapping (`Chandigarh, Punjab`)** | **2 rows** (**Fixed in code**) | `Chandigarh` missing from `INDIAN_CITY_MAP` in `location_normalizer.py`, leaving `country=None` |
| **Employment override (`Swiggy | Social Media Intern`)** | **1 row** (**Fixed in code**) | `employment_normalizer.py` let structured `Full-time` override explicit `Intern` in title |
| **Experience extraction gaps (`Staff Product Security`, `> 3 yrs`, Bosch `Additional Information 3..7+`)** | **Fixed in code** | `SENIOR_RX` and `YEARS_MIN_RX` updated in `employment_normalizer.py` |

> **DB Backfill Note:** Existing rows in `data/intern_tracker.db` were left untouched during this read-only audit; the next persisted discovery run or a dedicated controlled re-normalization pass (after explicit backup) will update stored normalized fields for existing rows.

---

## 45.5 Candidate Relevance Audit (`2,092` India / `REMOTE_INDIA` Jobs)

Measured against `data/candidate_profile.json` (`2027` BE CSE, India, Fresher, `INTERNSHIP` / `FULL_TIME` / `APPRENTICESHIP`):

- **Geography Pool:** `2,092` of `6,431` active jobs (`32.5%`) are `India` or `REMOTE_INDIA`.
- **India Breakdown by Experience Level:** `SENIOR: 1,008` (`48.2%`), `MID_LEVEL: 710` (`33.9%`), `UNKNOWN: 284` (`13.6%`), `ENTRY_LEVEL: 70` (`3.3%`), `INTERNSHIP: 16`, `FRESHER: 2`, `STUDENT: 1`, `GRADUATE: 1`.
- **India Breakdown by Employment Type:** `FULL_TIME: 1,050`, `UNKNOWN: 959`, `CONTRACT: 55`, `INTERNSHIP: 23`, `APPRENTICESHIP: 5`.
- **India Exclusion Breakdown (Post-Fix Relaxed Mode):**
  - `experience_level_senior`: `914`
  - `experience_level_mid_level`: `624`
  - `non_tech_title`: `303` (HR/TA/Recruiting, Finance/Accounting/CA, Sales/Marketing/Content, Legal, Design, Clinical Informatics, Technical Writer)
  - `senior_or_lead_title`: `224`
  - `placeholder_posting`: `2`
- **Missed Eligible Check:** All `41` India jobs matching early-career title keywords (`intern`, `grad`, `fresher`, `trainee`, `associate`, `junior`, etc.) that were excluded were manually reviewed — **100% are genuine exclusions** (HR/TA/Content/Design/Finance/Clinical/Event-Marketing interns or Junior Area Sales Managers / 1–4 yr experienced roles). **Zero** missed eligible SWE/AI/Data internships or new-grad roles were found.

---

## 45.6 Matching Evaluation (Before vs After Phase 45 Fixes)

| Metric | Before Phase 45 | After Phase 45 | Delta / Notes |
|---|---:|---:|---|
| **Strict Eligible (`match_jobs.py --limit 0`)** | `10` | **`9`** | Excluded `Innovaccer | Apprentice - Clinical Informatics` (healthcare/clinical coding) |
| **Strict Freshness (`FRESH / RECENT / AGING / STALE`)** | `—` | `0 / 6 / 2 / 1` | Top roles: `TrueFoundry Backend Interns` (98), `Rubrik SWE UI Winter Intern` (98), `TrueFoundry Frontend Intern` (98), `Stripe SWE New Grad` (98), `CRED fraud analytics engineer` (91) |
| **Relaxed Eligible (`--include-unknown-exp`)** | `43` | **`25`** | Eliminated **18** false positives (no eligibility gates weakened) |
| **Relaxed Excluding `STALE` (`--exclude-stale`)** | `37` | **`19`** | `FRESH: 2`, `RECENT: 13`, `AGING: 4` |

### Remaining Strict (`9`) & Relaxed (`16` additional) Manual Assessment
- **Strict (`9`):** `8` high-confidence engineering/product-ops early-career roles + `1` borderline PM internship (`Rubrik | Product Management Intern`, scored `72` with `PRODUCT_MANAGEMENT=5` role alignment, intentionally kept below engineering roles which score `75–98`). Ranking order accurately prioritizes `98` SWE Intern/New Grad roles at the top.
- **Relaxed-Only (`16`):** Genuine `UNKNOWN_EXPERIENCE` technical roles (`Atlan | AI Native Builder - Frontend`, `Lyzr | Core Platform Engineer`, `Smallest.ai | Software Engineer - Systems and Reliablity`, `Lyzr | QA Engineer – Applied AI`, `Composio | Member Technical Staff`, `SigNoz | Exceptional Engineer`, `WorldQuant | Data Scientist / Quant Researcher`, `Rubrik | Software Engineer`, `Graviton | Quantitative Researcher`, etc.) where the ATS posting omits years of experience — correctly gated out of strict mode and surfaced only under explicit `--include-unknown-exp`.

---

## 45.7 Automation Readiness & Next Soak-Test Pass Criteria

Before enabling any unattended schedule or Phase 5 development:

1. **Safety Guards Confirmed:**
   - `lifecycle.dry_run = true` and `lifecycle.allow_auto_closure = false` in `data/automation_config.json`.
   - Regression test `test_lifecycle_dry_run_never_persists_lifecycle_mutations` guarantees zero lifecycle mutations during dry-run.
   - AWS EC2 remains paused (`ap-southeast-2`); all local work stays on `data/intern_tracker.db` with backups in `data/backups/`.
2. **Regression Test Suite Verified:**
   - `python -m pytest -q` → **`120 passed`** (`0` skipped, `0` deselected) after all final edits.
3. **Pass Criteria for Next Controlled Local Soak Test (after user authorization & DB backup):**
   - Back up `data/intern_tracker.db` into `data/backups/` prior to running `--persist`.
   - Run 2 consecutive `scheduler-run-once --provider all --force --persist` cycles with `lifecycle.dry_run=true` and verify:
     - `job_lifecycle_events` count remains `0`.
     - `Greenhouse`, `Lever`, `Ashby` achieve `>= 95%` `SUCCESS` + `EMPTY_SUCCESS` with `0` HTTP `403/429` blocks.
     - `Workday` (`wdN` cluster-serialized) exhibits `<= 1` `429` per cluster without cascading across unrelated tenants.
     - Duplicate `deduplication_key` / `external_job_id` count remains `0`, `PRAGMA integrity_check == ok`, and `PRAGMA foreign_key_check == []`.
   - Only after 2–3 clean persisted cycles and explicit user approval should `lifecycle.dry_run` be set to `false` or `allow_auto_closure` be evaluated for snapshot-capable boards (`Greenhouse`, `Lever`, `Ashby`).


---

## Addendum: 2-Cycle Local Persisted Soak Test Results (`2026-12-18`)

- **Pre-Soak Backup:** `data/backups/intern_tracker_pre_soak_20261218_100241.db` (`PRAGMA integrity_check` = `ok`, `0` FK violations, `6,431` jobs).
- **Cycle 1 (`931e9dd0-5880-4948-8687-8435a2a98cc2`, `duration_ms: 896,566`):**
  - `108` targeted: `54` `SUCCESS`, `6` `EMPTY_SUCCESS`, `3` `PARTIAL`, `1` `FAILED` (`JPMorgan Chase` Oracle `302`), `15` `BLOCKED` (`Workday` `wd1`/`wd5` cooldown isolation), `29` `UNSUPPORTED`.
  - `6,327` raw/normalized → `522` new, `919` updated (re-normalized with Phase 45 fixes), `4,886` duplicates, `0` rejected.
- **Cycle 2 (`04b60889-3854-43d4-8745-8e8e5a6971e5`, `duration_ms: 795,673`):**
  - `108` targeted: `55` `SUCCESS`, `6` `EMPTY_SUCCESS`, `2` `PARTIAL` (`Bosch` 250 cap, `Tiger Analytics` 10-page cap), `1` `FAILED` (`JPMorgan Chase` Oracle `302`), `15` `BLOCKED`, `29` `UNSUPPORTED`.
  - `6,339` raw/normalized → `7` new, `1` updated, **`6,331` duplicates**, `0` rejected.
- **Pass Criteria Verification:**
  - `Greenhouse` (`28/28`), `Ashby` (`10/10`), and `Lever` (`6/6`) achieved **`100%`** `SUCCESS` + `EMPTY_SUCCESS` across both cycles with `0` `403/429` blocks.
  - `Workday` `wd1` (`Fidelity Investments`) and `wd5` (`UPS`) isolated `429` cooldowns (`1` `429` hit per throttled cluster per cycle, deferring sibling tenants safely without cascade).
  - `job_lifecycle_events` = **`0`**, `lifecycle_state` = `'OPEN'` across all `6,960` active jobs.
  - `dup_dedup_key` = **`0`**, `dup_ext_id` = **`0`**, `PRAGMA integrity_check` = **`ok`**, `PRAGMA foreign_key_check` = **`[]`**.
  - Post-soak matching caught and fixed two newly discovered false positives (`Visual Design Intern` and `Intern (Bachelor's)` with a `"Finance Intern"` summary), bringing post-soak verified matches to **`9`** strict (`RECENT: 6`, `AGING: 2`, `STALE: 1`) and **`33`** relaxed (`27` excluding `STALE`: `FRESH: 10`, `RECENT: 13`, `AGING: 4`), with **`120 passed in 66.11s`** (`python -m pytest -q`).
