# Project Status & Baseline Reconciliation

Last verified against local Windows repository on `2026-12-16`.

## 1. Verified Local Windows State

- **Git Branch:** `main` (HEAD `93564fcd` + uncommitted local Phase 4.4 changes and Phase 4.3.1/4.4 reports).
- **Database Path:** `data/intern_tracker.db` (no `.env` present; defaults to local SQLite).
- **Company Registry:** `208` companies (`100% VERIFIED` in `company_enrichments`).
- **Job Inventory:** `6,431` active `OPEN` jobs (`2,092` India / `REMOTE_INDIA`); `0` duplicate keys/IDs; `0` `discovery_batch_runs`.
  - Breakdown by provider: `Greenhouse` `5,016`, `SmartRecruiters` `600`, `Lever` `308`, `Oracle` `243`, `Ashby` `123`, `Workday` `83`, `Workable` `58`.
- **Freshness Distribution (0–7 / 8–30 / 31–60 / >60 days):**
  - `FRESH`: `1,893` | `RECENT`: `3,388` | `AGING`: `522` | `STALE`: `628`
- **Matching Baseline (`scripts/match_jobs.py`):**
  - Strict early-career: `10` matches (`FRESH: 3`, `RECENT: 4`, `AGING: 2`, `STALE: 1`).
  - Relaxed (`--include-unknown-exp`): `43` matches (`37` excluding `STALE`).
- **Tests:** `117 passed` (`python -m pytest -q`).

## 2. Historical Milestones Completed

1. **Phase 1–2 (Registry & Enrichment):** Collected 327 raw sources -> normalized 241 -> verified `208` companies (`100% VERIFIED`).
2. **Phase 3–4.2 (Discovery & Connectors):** Implemented 7 public JSON connectors + explicit `iCIMS` `UNSUPPORTED` handling; expanded jobs from `1,211` -> `5,324` -> `6,431`.
3. **Phase 4.3 & 4.3.1 (Matching Hygiene):** Eliminated false-positive interns/seniors/non-tech titles (`reports/phase43_matching_polish_report.md`, `reports/phase431_matching_audit_report.md`).
4. **Phase 4.4 (Automation, Scheduling & Lifecycle):** Added `automation_config.json`, Phase 4.4 tables/columns, `DiscoveryScheduler`, Workday host clustering, `JobLifecycleService`, and CLI controls (`reports/phase44_automation_lifecycle_report.md`).

## 3. Historical EC2 Soak-Test Snapshot (Paused Reference Only)

The Sydney EC2 deployment (`ap-southeast-2`, paused) previously ran 5 soak-test batches:
- Historical EC2 inventory: `7,048` jobs (`6,431` + `617` newly inserted across soak batches).
- Latest EC2 batch: `108` targeted (`69` success, `5` empty, `2` partial, `2` failed, `0` blocked, `30` unsupported; `6,668` raw fetched, `32` inserted, `1` updated, `6,635` duplicates; `63.9%` success rate).
- Historical EC2 lifecycle artifacts: `1,223` `AGING`/`STALE` records (`522` `AGING`, `701` `STALE`) created prior to a lifecycle dry-run bugfix.

## 4. Known Local-vs-EC2 Discrepancy (Action Required in Phase 45.1)

During the EC2 soak test, a bug was fixed where `lifecycle.dry_run = true` was respected in missing-job reconciliation (`lifecycle_service.py`) but **not** in new-job insertion and existing-job updates (`job_repository.py`), allowing `AGING`/`STALE`/`REOPENED` writes even during dry-run:
- **Status in local Windows repo (`2026-12-16`):** The fix in `src/intern_tracker/services/job_repository.py` and its regression test `test_lifecycle_dry_run_never_persists_lifecycle_mutations` (118th test on EC2) are **not yet present locally** (local `_apply_existing_job_update` and `persist_discovery_result` still apply `OPEN`/`AGING`/`STALE`/`REOPENED` on insert/update without checking `lifecycle_dry_run`).
- **Next step:** Port and verify that fix + regression test locally during **Phase 45.1** before running any persisted local discovery batch.
