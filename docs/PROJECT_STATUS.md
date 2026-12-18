# Project Status & Baseline Reconciliation

Last verified against local Windows repository on `2026-12-18`.

## 1. Verified Local Windows State

- **Git Branch:** `main` (HEAD `b0dc436f` + uncommitted Phase 45 fixes, report, and doc updates).
- **Database Path:** `data/intern_tracker.db` (no `.env` present; defaults to local SQLite; `PRAGMA integrity_check = ok`, `0` FK violations).
- **Company Registry:** `208` companies (`100% VERIFIED` in `company_enrichments`).
- **Job Inventory:** `6,960` active `OPEN` jobs; `0` duplicate keys/IDs; `2` `discovery_batch_runs`; `0` `job_lifecycle_events`.
- **Freshness & Lifecycle (`2026-12-18` post-soak):**
  - All `6,960` active jobs remain `lifecycle_state='OPEN'` (`lifecycle.dry_run=true`, `allow_auto_closure=false`).
- **Matching Baseline (`scripts/match_jobs.py` post-soak):**
  - Strict early-career: `9` matches (`RECENT: 6`, `AGING: 2`, `STALE: 1`).
  - Relaxed (`--include-unknown-exp`): `33` matches (`27` excluding `STALE`: `FRESH: 10`, `RECENT: 13`, `AGING: 4`).
- **Tests:** `120 passed` (`python -m pytest -q`, `0` deselections).

## 2. Historical Milestones Completed

1. **Phase 1–2 (Registry & Enrichment):** Collected 327 raw sources -> normalized 241 -> verified `208` companies (`100% VERIFIED`).
2. **Phase 3–4.2 (Discovery & Connectors):** Implemented 7 public JSON connectors + explicit `iCIMS` `UNSUPPORTED` handling; expanded jobs from `1,211` -> `5,324` -> `6,431`.
3. **Phase 4.3 & 4.3.1 (Matching Hygiene):** Eliminated false-positive interns/seniors/non-tech titles (`reports/phase43_matching_polish_report.md`, `reports/phase431_matching_audit_report.md`).
4. **Phase 4.4 (Automation, Scheduling & Lifecycle):** Added `automation_config.json`, Phase 4.4 tables/columns, `DiscoveryScheduler`, Workday host clustering, `JobLifecycleService`, and CLI controls (`reports/phase44_automation_lifecycle_report.md`).
5. **Phase 45 (Company Coverage, Job Quality & Readiness Audit):** Synced the `lifecycle_dry_run` repository guard, audited all `208` companies, `8` providers, `6,431` jobs, and matching precision, fixed 6 normalization/matching defects, added 3 regression tests (`117 -> 120`), and defined local soak-test readiness criteria (`reports/phase45_audit_report.md`).

## 3. Historical EC2 Soak-Test Snapshot (Paused Reference Only)

The Sydney EC2 deployment (`ap-southeast-2`, paused) previously ran 5 soak-test batches:
- Historical EC2 inventory: `7,048` jobs (`6,431` + `617` newly inserted across soak batches).
- Latest EC2 batch: `108` targeted (`69` success, `5` empty, `2` partial, `2` failed, `0` blocked, `30` unsupported; `6,668` raw fetched, `32` inserted, `1` updated, `6,635` duplicates; `63.9%` success rate).
- Historical EC2 lifecycle artifacts: `1,223` `AGING`/`STALE` records (`522` `AGING`, `701` `STALE`) created prior to the `lifecycle_dry_run` repository fix (now synced locally in `src/intern_tracker/services/job_repository.py`).

## 4. Next Steps (Ready for Phase 5)

1. Verified 2-cycle local persisted soak test (`data/backups/intern_tracker_pre_soak_20261218_100241.db` created beforehand): `Greenhouse` (`28/28`), `Ashby` (`10/10`), and `Lever` (`6/6`) achieved `100%` `SUCCESS` + `EMPTY_SUCCESS` in both cycles, `Workday` `wd1`/`wd5` cluster cooldowns isolated `429`s cleanly, Cycle 2 deduplicated `6,331/6,339` jobs (`7` new, `1` updated), `job_lifecycle_events` remained `0`, and `PRAGMA integrity_check = ok`.
2. Ready to proceed to **Phase 5 (Personal Feed, Alerts & Application Tracking)** with explicit approval before enabling `allow_auto_closure`.
