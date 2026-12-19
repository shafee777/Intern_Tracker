# Project Status & Baseline Reconciliation

Last verified against local Windows repository on `2026-12-19`.

## 1. Verified Local Windows State

- **Git Branch:** `main` (HEAD `77161641` + `2026-12-19` recovery, Oracle/Kula/Radancy/registry fixes, Wave 1 config sync, matcher precision cleanup, regression tests, and refreshed reports/docs).
- **Database Path:** `data/intern_tracker.db` (backup: `data/backups/intern_tracker_pre_plan_20261219_094238.db`; `PRAGMA integrity_check = ok`, `0` FK violations).
- **Company Registry:** `208` companies (`100% VERIFIED` in `company_enrichments`).
- **Job Inventory:** `17,823` active `OPEN` jobs (`13,015` India / `REMOTE_INDIA`); `0` duplicate keys/IDs; `0` `job_lifecycle_events`.
  - Breakdown by provider: `Greenhouse` `5,449`, `Oracle` `2,772`, `Eightfold` `2,200`, `Amazon` `2,018`, `Phenom` `1,988`, `SmartRecruiters` `1,042`, `Radancy` `368`, `Lever` `330`, `Google` `246`, `Apple` `196`, `Workday` `194`, `Kula` `172` (`short_desc` reduced `167/171 -> 28/172`), `Goldman Sachs` `155`, `Ashby` `129`, `Keka` `114`, `Zoho Recruit` `93`, `D. E. Shaw` `76`, `Workable` `65`, `Kenexa BrassRing` `46`, `MyNextHire` `37`, `UKG Pro` `28`, `Trakstar Hire` `25`, `SAP SuccessFactors` `21`, `Atlassian` `16`, `Avature` `11`, `JazzHR` `8`, `Freshteam` `7`, `JSON-LD` `6`, `Upstox` `6`, `PyjamaHR` `3`, `Reczee` `2`.
- **Company Coverage (`208` total, ordered by `sync_completed_at DESC`):** `125` `SUCCESS` (`60.1%`), `8` `EMPTY_SUCCESS` (`3.8%`), `3` `PARTIAL` (`1.4%`, all Workday `HTTP 429` cooldown) -> **`136` clean/active**; `22` `BLOCKED` (Workday `wd1`/`wd3`/`wd5`/`wd103`/`wd503` `HTTP 429` cooldown), `1` `FAILED` (`JPMorgan Chase` Oracle `HTTP 503` unplanned outage), `49` `UNSUPPORTED` (gated Cloudflare/401/403/405/202/reCAPTCHA portals, custom HTML without public structured APIs, `Bank of America` US-only, `Intel` awaiting `wd1` cooldown, and `Virtusa` pending Phenom pagination optimization); `0` `NEVER_ATTEMPTED`.
- **Freshness & Lifecycle (`2026-12-19`):**
  - All `17,823` active jobs remain `lifecycle_state='OPEN'` (`lifecycle.dry_run=true`, `allow_auto_closure=false`).
  - `lifecycle-dry-run` distribution: `FRESH=2,949`, `RECENT=7,513`, `AGING=2,565`, `STALE=4,796`, `marked_closed=0`.
- **Matching & Phase 5 Feed Baseline (`scripts/phase5_feed.py`):**
  - Strict + Likely-Entry non-stale visible: **`98`** (`FRESH=35`, `RECENT=38`, `AGING=25`).
  - Relaxed (`--include-unknown-exp`) non-stale visible: **`1,013`** (`FRESH=346`, `RECENT=392`, `AGING=275`).
  - Latest 48h Digest (`reports/daily_digest_20261219.md`): **`39` `STRONG` + `27` `GOOD`** (`17` Internship/New-Grad, `49` Entry Full-Time; all `15` previously surfaced non-tech noise titles excluded).
- **Automation Config Sync:** Registered `Goldman Sachs`, `Atlassian`, and `JSON-LD` in `data/automation_config.json` (all `31` active connectors + `iCIMS` disabled policy configured).
- **Tests:** **`165 passed`** (`0` failed, `0` deselections, `52.80s`).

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

## 4. Phase 5 Completed (`2026-12-18`) & Next Options

1. **Completed Phase 5 Core (Personal Feed, Delta Digests, Application Tracking & Local Dashboard):**
   - **Additive Schema & Migrations:** Added `job_applications` and `job_application_history` (`data/phase5_schema.sql`, `apply_phase5_migration` / `rollback_phase5_migration` in `src/intern_tracker/db/migrations.py`), verified via disposable DB rollback/re-apply test and applied live on `data/intern_tracker.db` after pre-migration backups (`intern_tracker_pre_phase5_20261218_095332.db`, `intern_tracker_pre_phase5_mig_20261218_163917.db`). `PRAGMA integrity_check = ok`, `0` FK violations, `13` tables, `11,205` active `OPEN` jobs intact, `allow_auto_closure = false` (`lifecycle.dry_run = true`).
   - **Services & CLI / Local UI:** Added `JobApplicationService`, `PersonalFeedService` (freshness-first ranking, `INTERNSHIP_AND_NEW_GRAD` vs `ENTRY_FULL_TIME` track split, default hiding of `APPLIED`/`INTERVIEW`/`OFFER`/`REJECTED`/`SKIPPED`, multi-city variant drawer), `DigestService` (`reports/latest_digest.md`, `reports/latest_digest.json`), `scripts/phase5_feed.py`, and loopback-enforced dashboard `src/intern_tracker/web/server.py` (`127.0.0.1:8765`, CSP + `X-Frame-Options: DENY` + `X-Content-Type-Options: nosniff`).
   - **Verified Live Counts:** Strict collapsed feed: `77` visible non-stale (`FRESH=21`, `RECENT=36`, `AGING=20`; `121` with `STALE=44`, including `21` Internship/New-Grad); Relaxed collapsed feed: `368` visible non-stale (`FRESH=140`, `RECENT=135`, `AGING=93`; `603` with `STALE=237`); `48h` Digest (`idempotent`): `52` matches (`30` `STRONG`, `22` `GOOD`, `0` `REOPENED`).
2. **Optional Follow-Ups (Outside Phase 5 Scope):**
   - `Daily Workday Recovery Check` scheduled daily at `9:00 AM Asia/Kolkata` (`workday-recovery-check`) to probe `wd1`/`wd3`/`wd5`/`wd103` `429` recovery when ready.
   - Explicit user-authorized review of `allow_auto_closure` on `Greenhouse`, `Lever`, and `Ashby` snapshot runs, or optional Phase 6 grounded AI match explainers.
