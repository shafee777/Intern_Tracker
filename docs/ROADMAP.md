# Roadmap & Phase 45 / Phase 5 Plan

## Completed: Phase 45 — Company Coverage & Job Quality Audit (`2026-12-18`)

All 7 Phase 45 workstreams are complete and documented in [reports/phase45_audit_report.md](../reports/phase45_audit_report.md):

| Workstream | Status | Summary |
|---|---|---|
| **45.1 Local Baseline & Dry-Run Sync** | **Done** | Ported `lifecycle_dry_run` insert/update guard in `job_repository.py` + `test_lifecycle_dry_run_never_persists_lifecycle_mutations`; verified `lifecycle-dry-run` produces zero lifecycle mutations. |
| **45.2 Company Coverage Audit** | **Done** | Audited all `208` verified companies (`57` `SUCCESS`, `6` `EMPTY_SUCCESS`, `7` `PARTIAL`, `7` `BLOCKED`, `1` `FAILED`, `36` `UNSUPPORTED`, `94` `NEVER_ATTEMPTED`). |
| **45.3 Provider Reliability Analysis** | **Done** | Computed per-provider success/empty/partial/failed/blocked/unsupported rates, yields, and latencies across all `115` discovery runs. |
| **45.4 Job Data Quality Audit** | **Done** | Read-only check of `6,431` jobs; fixed title `EDGE_PUNCT` paren stripping, missing `Chandigarh`/Indian city mappings, title-`Intern` override, `Staff Product Security`, and Bosch `> 3 yrs` / `Additional Information 3..7+` extraction. |
| **45.5 Candidate Relevance Audit** | **Done** | Audited `2,092` India / `REMOTE_INDIA` jobs against `data/candidate_profile.json`; confirmed zero missed eligible SWE/AI/Data roles. |
| **45.6 Matching Evaluation** | **Done** | Removed `Clinical Informatics`, `Technical Writer`, Honeywell `Advanced` senior titles, Bosch `Integration expert`/`3..7+` roles, and Oracle `Technical support engineer 2` false positives (`10 -> 9` strict; `43 -> 25` relaxed / `19` non-stale); added regression tests (`117 -> 120` passed). |
| **45.7 Automation Readiness** | **Done** | Verified `allow_auto_closure=false`, `lifecycle.dry_run=true`, AWS paused, `120 passed`, and defined controlled local soak-test pass criteria. |

---

## Next Milestone: Controlled Local Soak Validation & Phase 5 — Personal Feed, Alerts & Application Tracking

1. **Controlled Local Soak Validation (Pre-Phase 5 Gate):**
   - Back up `data/intern_tracker.db` into `data/backups/` and run 2 persisted scheduler cycles (`lifecycle.dry_run=true`) with explicit user authorization to confirm Workday `wdN` clustering and re-normalization of stored rows.
2. **Phase 5 Deliverables:**
   - Application status tracking (`SAVED`, `APPLIED`, `INTERVIEW`, `OFFER`, `REJECTED`).
   - Grounded daily/batch delta digests highlighting newly discovered `FRESH` `STRONG`/`GOOD` and `REOPENED` matches.
   - Controlled review of enabling `allow_auto_closure` on verified complete-snapshot boards (`Greenhouse`, `Lever`, `Ashby`) after multi-cycle validation.
