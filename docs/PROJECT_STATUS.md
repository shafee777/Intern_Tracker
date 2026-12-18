# Project Status & Baseline Reconciliation

Last verified against local Windows repository on `2026-12-18`.

## 1. Verified Local Windows State

- **Git Branch:** `main` (HEAD `b0dc436f` + uncommitted Phase 45 fixes, report, and doc updates).
- **Database Path:** `data/intern_tracker.db` (no `.env` present; defaults to local SQLite; `PRAGMA integrity_check = ok`, `0` FK violations).
- **Company Registry:** `208` companies (`100% VERIFIED` in `company_enrichments`).
- **Job Inventory:** `15,313` active `OPEN` jobs (`10,506` India / `REMOTE_INDIA`); `0` duplicate keys/IDs; `0` `job_lifecycle_events`.
  - Breakdown by provider: `Greenhouse` `5,448`, `Eightfold` `2,194`, `Amazon` `2,018`, `Phenom` `1,978`, `SmartRecruiters` `1,042`, `Radancy` `368`, `Lever` `330`, `Oracle` `283`, `Google` `246`, `Apple` `196`, `Workday` `192`, `Kula` `171`, `Goldman Sachs` `155`, `Ashby` `128`, `Keka` `114`, `Zoho Recruit` `93`, `D. E. Shaw` `76`, `Workable` `65`, `Kenexa BrassRing` `46`, `MyNextHire` `37`, `UKG Pro` `28`, `Trakstar Hire` `25`, `SAP SuccessFactors` `21`, `Atlassian` `16`, `Avature` `11`, `JazzHR` `8`, `Freshteam` `7`, `JSON-LD` `6`, `Upstox` `6`, `PyjamaHR` `3`, `Reczee` `2`.
- **Company Coverage (`208` total):** `121` `SUCCESS` (`58.2%`), `13` `EMPTY_SUCCESS` (`6.3%`), `3` `PARTIAL` (`1.4%`) -> **`137` (`65.9%`) clean/active** (`+17` net companies from `120`, with `SUCCESS` rising `102 -> 121`); `21` `BLOCKED` (`Workday` `wd1`/`wd3`/`wd5`/`wd103` `HTTP 429` cooldown), `1` `FAILED` (`JPMorgan Chase` Oracle `302` Unplanned Outage), `49` `UNSUPPORTED` (`30` hard-gated Cloudflare/401/403/405/202/reCAPTCHA across `Darwinbox`, `TurboHire`, `iCIMS` [5], `RippleHire`, `IBM`/`Confluent`, `Meta`, `Hasura`, `Rippling`, `Scaler`, `BNP Paribas`, `Virtusa`; `14` custom portals without public structured APIs; `3` stateful `SAP SuccessFactors` portals; `1` `Bank of America` US-only/SAML; plus `Intel` Workday coordinates verified in DB awaiting `wd1` cooldown); `0` `NEVER_ATTEMPTED`.
- **Freshness & Lifecycle (`2026-12-18`):**
  - All `15,313` active jobs remain `lifecycle_state='OPEN'` (`lifecycle.dry_run=true`, `allow_auto_closure=false`).
  - Re-normalized `80` stale pre-soak rows cleanly (after DB backup; `75` truncated titles fixed, idempotent `0` diff on re-run).
- **Matching & Phase 5 Feed Baseline (`scripts/phase5_feed.py` / `scripts/match_jobs.py`):**
  - Strict + Likely-Entry (collapsed): **`165`** (`144` `ELIGIBLE_EARLY_CAREER` + `21` `LIKELY_ENTRY_TITLE`), with **`107` visible non-stale** in Phase 5 feed (`FRESH=37`, `RECENT=44`, `AGING=26`, `STALE=58`).
  - Relaxed (`--include-unknown-exp`, collapsed): **`1,504`**, with **`961` visible non-stale** in Phase 5 feed (`FRESH=323`, `RECENT=380`, `AGING=258`).
  - Latest 24h Digest: `37` `STRONG` + `37` `GOOD` (`20` Internship/New-Grad, `54` Entry Full-Time).
- **Tests:** Updated below (`142 passed` after final edit).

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
