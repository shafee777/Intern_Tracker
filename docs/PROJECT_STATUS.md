# Project Status & Baseline Reconciliation

Last verified against local Windows repository on `2026-12-18`.

## 1. Verified Local Windows State

- **Git Branch:** `main` (HEAD `b0dc436f` + uncommitted Phase 45 fixes, report, and doc updates).
- **Database Path:** `data/intern_tracker.db` (no `.env` present; defaults to local SQLite; `PRAGMA integrity_check = ok`, `0` FK violations).
- **Company Registry:** `208` companies (`100% VERIFIED` in `company_enrichments`).
- **Job Inventory:** `11,205` active `OPEN` jobs (`6,402` India / `REMOTE_INDIA`); `0` duplicate keys/IDs; `0` `job_lifecycle_events`.
  - Breakdown by provider: `Greenhouse` `5,448`, `Amazon` `2,018`, `SmartRecruiters` `644`, `Eightfold` `636`, `Lever` `330`, `Oracle` `283`, `Radancy` `247`, `Google` `246`, `Phenom` `200`, `Apple` `196`, `Kula` `171`, `Ashby` `128`, `Workday` `118`, `Keka` `114`, `Zoho Recruit` `93`, `D. E. Shaw` `76`, `Workable` `63`, `Kenexa BrassRing` `46`, `MyNextHire` `37`, `UKG Pro` `28`, `Trakstar Hire` `25`, `SAP SuccessFactors` `21`, `Avature` `11`, `JazzHR` `8`, `Freshteam` `7`, `Upstox` `6`, `PyjamaHR` `3`, `Reczee` `2`.
- **Company Coverage (`208` verified):** `102` `SUCCESS` (`49.0%`), `13` `EMPTY_SUCCESS` (`6.3%`), `5` `PARTIAL` (`2.4%`) -> **`120` (`57.7%`) clean/active**; `30` `BLOCKED` (`Workday` `wd1`/`wd5`/`wd3`/`wd103` `429`), `1` `FAILED` (`JPMorgan Chase` Oracle `302` Unplanned Outage), `57` `UNSUPPORTED` (incl. `23` probed gated targets across `Darwinbox`/`TurboHire`/`RippleHire`/`Rippling`/`Hasura`/`IBM`/`Confluent`/`Meta`/`Scaler`, `15` verified blocked/unstructured custom/CMS tail portals, `6` `iCIMS`, `7` `Workday` missing/`lateral-us`, `3` `SAP SuccessFactors` stateful, `1` `Oracle`, `1` `PyjamaHR`, `1` `Phenom`), **`0` `NEVER_ATTEMPTED`** (`100%` of registry classified or active).
- **Freshness & Lifecycle (`2026-12-18`):**
  - All `11,205` active jobs remain `lifecycle_state='OPEN'` (`lifecycle.dry_run=true`, `allow_auto_closure=false`).
  - Re-normalized `80` stale pre-soak rows cleanly (after DB backup; `75` truncated titles fixed, idempotent `0` diff on re-run).
- **Matching Baseline (`scripts/match_jobs.py`):**
  - Strict + Likely-Entry: `171` (`154` `ELIGIBLE_EARLY_CAREER` + `17` `LIKELY_ENTRY_TITLE`; `105` non-stale across `20` companies) / **`121` collapsed** (`77` non-stale: `22` `FRESH`, `35` `RECENT`, `20` `AGING`, `44` `STALE`).
  - Relaxed (`--include-unknown-exp`): `865` (`530` non-stale across `47` companies) / **`603` collapsed** (`366` non-stale: `141` `FRESH`, `133` `RECENT`, `92` `AGING`, `237` `STALE`).
- **Tests:** `130 passed` (`python -m pytest -q`, `0` deselections).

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
