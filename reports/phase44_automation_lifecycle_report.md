# Phase 4.4 — Automated Discovery, Scheduling & Job Lifecycle Management Report

**Date:** `2026-12-16`  
**Database:** `data/intern_tracker.db` (verified pre-Phase 4.4 backup: `data/backups/intern_tracker_pre_phase44_20261216_103647.db`)  
**Configuration:** `data/automation_config.json`  
**Test Suite:** `python -m pytest -q` → **`117 passed in 76.84s`** (0 deselected, 0 failed)

---

## 1. Architecture Audit

An audit of the repository prior to edits confirmed:

1. **Existing Discovery Operations Reused:**
   - `JobDiscoveryService` (`src/intern_tracker/services/job_discovery_service.py`) already orchestrated `ConnectorRegistry.resolve_company_target()` → `connector.fetch_jobs()` → `_normalize_and_dedup_in_batch()` → `JobDiscoveryRepository.persist_discovery_result()`.
   - `AsyncHttpClient` (`src/intern_tracker/http/client.py`) already implemented `global_concurrency`, per-domain `Semaphore` & min delay throttling, `TRANSIENT_STATUS_CODES` (`429, 500, 502, 503, 504`), exponential backoff with jitter, `Retry-After` parsing, `detect_access_block()` (HTTP 401/403 & CAPTCHA detection without bypass), and SSL/redirect tracing.
   - All 7 public JSON connectors (`Greenhouse`, `Lever`, `Ashby`, `SmartRecruiters`, `Oracle`, `Workday`, `Workable`) + `iCIMS` (`UNSUPPORTED`) emitted typed `DiscoveryStatus`, `is_full_sync`, `pagination_complete`, and `SourceCoverage`.
2. **Existing Lifecycle & Deduplication Fields Reused:**
   - `jobs` already contained `published_at`, `first_seen_at`, `last_seen_at`, `last_verified_at`, `status` (`OPEN`, `CLOSED`, `EXPIRED`, `UNKNOWN`), `is_active`, `closure_reason`, `consecutive_missing_count`, `status_changed_at`, `uq_jobs_company_dedup_key`, and `uq_jobs_company_provider_external_id`.
   - `job_discovery_runs` and `job_status_history` already tracked per-company runs and status transitions.
3. **Identified Gaps Addressed in Phase 4.4:**
   - No batch/scheduler parent run table (`discovery_batch_runs`), no persistent provider cooldown/metrics state (`provider_scheduler_states`), and no persistent scheduler lease/control table (`scheduler_control_states`).
   - `Job.updated_at` used `onupdate=utcnow`, conflating row touch time with `last_seen_at`; `jobs` lacked separate `posted_at`, `source_updated_at`, `last_checked_at`, `lifecycle_state`, and `lifecycle_changed_at` columns.
   - `persist_discovery_result()` overwrote non-empty descriptions on incomplete payloads and never reconciled missing jobs or freshness-based `OPEN`/`AGING`/`STALE` lifecycle states.
   - `AsyncHttpClient` grouped rate limits by exact `netloc` rather than Workday cluster hosts (`wd1.myworkdayjobs.com`, `wd5.myworkdayjobs.com`, etc.), causing cross-tenant 429 bursts, and did not expose `http_429` / `http_403_captcha` / `retries` telemetry.
   - `matcher.py` used hardcoded `30/90/180` freshness thresholds instead of configurable `0-7`/`8-30`/`31-60`/`>60` thresholds.

---

## 2. Scheduler Design

Implemented a lightweight, restart-safe `asyncio` + SQLAlchemy scheduler (`DiscoveryScheduler` in `src/intern_tracker/services/scheduler_service.py`) without introducing Redis, Celery, Kafka, or Kubernetes:

- **Configurable Intervals:** Default `60` minutes, minimum `30` minutes supported (`scheduler.default_interval_minutes`, `scheduler.min_interval_minutes` in `data/automation_config.json`).
- **Lifecycle Controls:** `start()`, `stop()`, `pause()`, `resume()`, `run_once()`, and `get_status()`, backed by `scheduler_control_states` (`STOPPED`, `RUNNING`, `PAUSED`, `STOPPING`).
- **Non-Overlapping Execution & Restart Recovery:**
  - `DiscoveryScheduler._acquire_run_lease()` atomically claims `active_batch_run_id`, `active_owner_id`, and `heartbeat_at`.
  - Any concurrent run attempted while a fresh lease exists (`now - heartbeat_at < lease_ttl_seconds`) raises `SchedulerOverlapError`.
  - On restart after a crash, stale leases (`>= lease_ttl_seconds`) and any orphaned `RUNNING` `DiscoveryBatchRun` records are recovered and marked `FAILED` before starting the new run.
- **Failure Isolation:**
  - Each provider runs in its own concurrency pool; each company executes inside `try/except` with an isolated DB session/transaction so a connector or persistence failure never aborts or invalidates other companies or providers.
- **Workday Host-Aware Scheduling:**
  - `extract_rate_limit_host()` in `src/intern_tracker/http/client.py` maps `*.wdN.myworkdayjobs.com` subdomains to their shared Workday cluster (`wd1.myworkdayjobs.com`, `wd3.myworkdayjobs.com`, `wd5.myworkdayjobs.com`, `wd12.myworkdayjobs.com`, `wd102.myworkdayjobs.com`).
  - Workday companies execute sequentially/cluster-serialized with `concurrency=1`, `host_concurrency=1`, `request_delay_seconds=2.5`, and `inter_company_delay_seconds=3.0`. When a Workday cluster returns HTTP `429`, remaining companies on that throttled cluster are isolated as `BLOCKED` without bypassing protections or closing existing jobs.

---

## 3. Provider Scheduling Configuration

Configured externally in `data/automation_config.json` (editable without changing code):

| Provider | Enabled | Interval (min) | Concurrency | Host Concurrency | Request Delay (s) | Inter-Company Delay (s) | Max Retries | Cooldown (min) | Notes |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| **Greenhouse** | `true` | 60 | 3 | 2 | 0.50 | 0.25 | 3 | 15 | Snapshot-capable |
| **Lever** | `true` | 60 | 2 | 2 | 0.75 | 0.25 | 3 | 15 | Snapshot-capable |
| **Ashby** | `true` | 60 | 2 | 2 | 0.75 | 0.25 | 3 | 15 | Snapshot-capable |
| **SmartRecruiters** | `true` | 60 | 2 | 2 | 1.00 | 0.50 | 3 | 20 | India-filtered / capped |
| **Oracle** | `true` | 120 | 2 | 1 | 1.25 | 0.50 | 3 | 30 | India-filtered / capped |
| **Workday** | `true` | 240 | 1 | 1 | 2.50 | 3.00 | 2 | 60 | Host-cluster aware (`wdN`) |
| **Workable** | `true` | 120 | 1 | 1 | 1.50 | 1.00 | 3 | 30 | Cursor-paginated / capped |
| **iCIMS** | `false` | 1440 | 1 | 1 | 5.00 | 5.00 | 0 | 1440 | `skip_unsupported=true` |

---

## 4. Database Schema Changes

Implemented purely additive schema changes in `src/intern_tracker/db/models.py` and `data/jobs_schema.sql`:

1. **Additive Columns on `jobs`:**
   - `posted_at` (`DATETIME`/`TIMESTAMPTZ`): Original posting date (backfilled from `published_at`; never overwritten with discovery timestamps).
   - `source_updated_at` (`DATETIME`/`TIMESTAMPTZ`): Source-reported update timestamp from ATS payload (kept separate from `last_seen_at`).
   - `last_checked_at` (`DATETIME`/`TIMESTAMPTZ`): Most recent successful observation of the relevant source/board (backfilled from `COALESCE(last_verified_at, last_seen_at)`).
   - `lifecycle_state` (`VARCHAR(20) NOT NULL DEFAULT 'OPEN'`): Tracks `OPEN`, `AGING`, `STALE`, `CLOSED`, `REOPENED` independently from `jobs.status` and without altering existing `ck_jobs_status` constraints.
   - `lifecycle_changed_at` (`DATETIME`/`TIMESTAMPTZ`): Timestamp of last `lifecycle_state` transition.
   - Removed `onupdate=utcnow` from `Job.updated_at` so `last_seen_at`/`last_checked_at` updates never overwrite `updated_at`.
2. **New Additive Tables:**
   - `discovery_batch_runs`: Persistent batch/scheduler run records (trigger type, overall status, start/end/duration, company counts by outcome, raw/new/updated/duplicate/rejected counts, lifecycle transition counts, HTTP 429/403/retry metrics, error & provider summaries).
   - `job_lifecycle_events`: Full historical audit trail of lifecycle transitions (`OPEN`, `AGING`, `STALE`, `CLOSED`, `REOPENED`) with JSON evidence and `dry_run` flag.
   - `provider_scheduler_states`: Persistent per-provider `last_attempted_at`, `last_succeeded_at`, `consecutive_failures`, `cooldown_until`, `total_runs`, `total_failures`, `total_429`, `total_403_captcha`, `total_retries`, `last_error`.
   - `scheduler_control_states`: Singleton persistent scheduler state (`STOPPED`/`RUNNING`/`PAUSED`/`STOPPING`), `is_paused`, `stop_requested`, `interval_minutes`, and active lease (`active_batch_run_id`, `active_owner_id`, `heartbeat_at`).

---

## 5. Migration and Backup Evidence

- **Verified Pre-Migration Backup:** `data/backups/intern_tracker_pre_phase44_20261216_103647.db`
  - `PRAGMA integrity_check` → `ok`
  - `PRAGMA foreign_key_check` → `0` violations
- **Reversible Migration Module:** `src/intern_tracker/db/migrations.py` (`apply_phase44_migration()` and `rollback_phase44_migration()`), integrated into `init_database()` in `src/intern_tracker/db/session.py` alongside `PRAGMA busy_timeout=5000;` and `timeout=15.0`.
- **Rollback Verification:** Tested in `test_reversible_migration_preserves_jobs_and_fk_integrity` (roll back added tables and columns via `ALTER TABLE jobs DROP COLUMN ...`, verify zero data loss and `PRAGMA integrity_check == ok` & `PRAGMA foreign_key_check == []`, then re-apply idempotently).

---

## 6. Lifecycle Transition Rules

Implemented in `src/intern_tracker/services/lifecycle_service.py`:

- **Observation Rules:**
  - Newly discovered jobs → `status='OPEN'`, `is_active=True`, `lifecycle_state` based on posting age (`OPEN`/`AGING`/`STALE`), recording both `JobStatusHistory` and `JobLifecycleEvent`.
  - Seen active jobs → update `last_seen_at`, `last_checked_at`, `last_verified_at`, reset `consecutive_missing_count=0`, preserve `first_seen_at` & `posted_at`/`published_at`, and update `lifecycle_state` if freshness bucket changed.
  - Previously `CLOSED` job reappearing on an active verified board → transitions to `status='OPEN'`, `is_active=True`, `lifecycle_state='REOPENED'`, clears `closure_reason`, and appends `JobStatusHistory` + `JobLifecycleEvent`.
- **Closure Safeguards:**
  - `lifecycle.dry_run = true` and `lifecycle.allow_auto_closure = false` by default (opt-in required via config or `--enable-auto-closure`).
  - `FAILED`, `BLOCKED`, `UNSUPPORTED`, and `PARTIAL` runs **never** increment `consecutive_missing_count` or close any job.
  - Non-snapshot providers (`SmartRecruiters`, `Oracle`, `Workday`, `Workable`) **never** trigger missing-job closure because of server-side India/search filtering or pagination/job caps.
  - A single `EMPTY_SUCCESS` response **never** mass-closes jobs (`allow_empty_board_closure=false`).
  - Even on complete verified snapshots (`Greenhouse`, `Lever`, `Ashby` with `is_full_sync=True`, `pagination_complete=True`, `source_coverage='FULL'`), a missing job must be absent for `missing_runs_before_closure = 2` consecutive complete runs before transitioning to `CLOSED`.

---

## 7. Freshness Policy

Configured in `data/automation_config.json` (`freshness`) and shared across `JobLifecycleService` and `matcher.py`:

| Age (Strongest Available Date Evidence) | Freshness Label | Default Threshold |
|---|---|---|
| 0 – 7 days | `FRESH` | `<= 7` |
| 8 – 30 days | `RECENT` | `<= 30` |
| 31 – 60 days | `AGING` | `<= 60` |
| > 60 days | `STALE` | `> 60` |
| No timestamp available | `UNKNOWN` | — |

- **Strongest Date Evidence Priority:** `posted_at` → `published_at` → `source_updated_at` → `first_seen_at` → `last_seen_at`.
- **Separation from Closure:** Freshness is advisory; a `STALE` (>60d) job remains `status='OPEN'` (`is_active=True`) if confirmed active on its board.
- **Matching & CLI Integration:** Exposed `freshness_date_source` and `lifecycle_state` on `JobMatchResult` and added `--freshness` and `--exclude-stale` filters to `scripts/match_jobs.py` without modifying Phase 4.3 scoring weights.

---

## 8. Idempotency and Deduplication Validation

- Hardened `JobDiscoveryRepository._apply_existing_job_update()` (`src/intern_tracker/services/job_repository.py`) to:
  - Deduplicate via `(company_id, deduplication_key)` with fallback `(company_id, source_provider, external_job_id)` and `SAVEPOINT` (`session.begin_nested()`) `IntegrityError` recovery for concurrent-run safety.
  - Never overwrite non-empty `description`, `description_text`, `department`, `team`, `category`, `job_url`, `application_url`, or `location` with empty/incomplete payloads.
  - Never overwrite `first_seen_at`, `published_at`, or `posted_at` on repeated runs.
- **Live Duplicate Audit (`data/intern_tracker.db`):**
  - Duplicate `(company_id, deduplication_key)` pairs: **`0`**
  - Duplicate non-null `(company_id, source_provider, external_job_id)` tuples: **`0`**
- **Live Repeated-Run Test (on isolated DB copy `p44_live_test.db` across 3 Ashby companies):**
  - Run 1: `3/3` succeeded, `35` raw fetched, `0` new, `0` updated, `35` duplicates detected.
  - Run 2: `3/3` succeeded, `35` raw fetched, `0` new, `0` updated, `35` duplicates detected (`total_jobs` remained `6,431`).

---

## 9. Scheduler Execution Results

1. **Live Dry-Run on `data/intern_tracker.db` (`python scripts/discover_jobs.py scheduler-run-once --provider ashby --limit 3 --dry-run`):**
   - `companies_targeted: 3`, `companies_succeeded: 3`, `total_raw: 35`, `total_normalized: 35`, `persisted: false`, `dry_run: true`.
2. **Live Lifecycle Dry-Run on `data/intern_tracker.db` (`python scripts/discover_jobs.py lifecycle-dry-run`):**
   - `evaluated_jobs: 6,431`
   - `freshness_distribution`: `FRESH: 1,893`, `RECENT: 3,388`, `AGING: 522`, `STALE: 628`
   - `lifecycle_distribution`: `OPEN: 5,281`, `AGING: 522`, `STALE: 628`
   - `marked_closed: 0` (zero jobs mutated or closed)
3. **Live Persisted 2-Cycle Scheduler Run on Isolated DB Copy (`scheduler-run-once --provider ashby --limit 3 --force --persist`):**
   - Batch status: `COMPLETED`, `duration_ms: 4897`, `http_429_count: 0`, `http_403_captcha_count: 0`, `retry_count: 0`, `lifecycle_dry_run: true`.
   - `Ashby` `ProviderSchedulerState`: `total_runs: 2`, `total_failures: 0`, `failure_rate: 0.0`.

---

## 10. Provider-Level Statistics

Current baseline state reported by `python scripts/discover_jobs.py --scheduler-status` on `data/intern_tracker.db`:

- **Latest Per-Company Discovery Run Statuses (historical across 115 company runs):**
  - `SUCCESS`: `57` | `EMPTY_SUCCESS`: `6` | `PARTIAL`: `7` | `FAILED`: `1` | `BLOCKED`: `7` | `UNSUPPORTED`: `36`
- **Jobs by `source_provider` (`6,431` total active):**
  - `Greenhouse`: `5,016` | `SmartRecruiters`: `600` | `Lever`: `308` | `Oracle`: `243` | `Ashby`: `123` | `Workday`: `83` | `Workable`: `58`

---

## 11. Test Results

- **Full Pytest Suite (post-final edit, zero deselections):**
  ```powershell
  python -m pytest -q
  ```
  - **Result:** **`117 passed in 76.84s`** (107 existing repository/connector/normalization/matching/CLI tests + 10 new Phase 4.4 tests in `tests/test_phase44_automation_lifecycle.py`).
- **Phase 4.4 Test Coverage (`tests/test_phase44_automation_lifecycle.py`):**
  1. `test_reversible_migration_preserves_jobs_and_fk_integrity`
  2. `test_freshness_policy_configurable_without_code_edits`
  3. `test_freshness_filter_does_not_alter_phase43_scoring_weights`
  4. `test_idempotent_repeated_discovery_preserves_descriptions_and_posted_at`
  5. `test_lifecycle_transitions_closure_safeguards_and_reopen`
  6. `test_partial_and_non_snapshot_runs_never_close_jobs`
  7. `test_workday_host_aware_clustering_and_429_isolation`
  8. `test_scheduler_start_pause_resume_stop_overlap_and_restart_recovery`
  9. `test_http_client_telemetry_counts_429_and_403`
  10. `test_cli_scheduler_status_lifecycle_and_match_freshness_filters`

---

## 12. Before-and-After Database Statistics

| Metric | Pre-Phase 4.4 Baseline | Post-Phase 4.4 Validation | Delta |
|---|---:|---:|---:|
| Companies | 208 | 208 | 0 |
| Active Jobs (`OPEN`, `is_active=1`) | 6,431 | **6,431** | 0 (preserved) |
| India / `REMOTE_INDIA` Jobs | 2,092 | **2,092** | 0 |
| Strict Early-Career Matches (`match_jobs.py`) | 10 | **10** | 0 (exact same 10 roles & scores) |
| Relaxed Matches (`--include-unknown-exp`) | 43 | **43** (37 excluding `STALE`) | 0 |
| Duplicate Dedup Keys / External IDs | 0 / 0 | **0 / 0** | 0 |
| `PRAGMA integrity_check` | `ok` | **`ok`** | Preserved |
| `PRAGMA foreign_key_check` | 0 violations | **0 violations** | Preserved |
| Test Suite Pass Count | 107 | **117** | +10 |

- **Strict Match Freshness Breakdown (`0-7 / 8-30 / 31-60 / >60`):** `FRESH: 3`, `RECENT: 4`, `AGING: 2`, `STALE: 1` (all 10 scores `72–98` unchanged).
- **Relaxed Match Freshness Breakdown:** `FRESH: 14`, `RECENT: 17`, `AGING: 6`, `STALE: 6` (43 total; 37 with `--exclude-stale`).

---

## 13. Operational Commands

```powershell
# 1. Run a one-time discovery (dry-run by default; add --persist to write)
python scripts/discover_jobs.py scheduler-run-once --provider all --dry-run
python scripts/discover_jobs.py scheduler-run-once --provider all --force --persist

# 2. Start the scheduler (default 60-minute interval; configurable via --interval-minutes)
python scripts/discover_jobs.py scheduler-start --interval-minutes 60

# 3. Check scheduler status & overall health
python scripts/discover_jobs.py --scheduler-status

# 4. Stop, pause, or resume the scheduler gracefully
python scripts/discover_jobs.py scheduler-pause
python scripts/discover_jobs.py scheduler-resume
python scripts/discover_jobs.py scheduler-stop

# 5. Run lifecycle & freshness dry-run (safe read-only audit)
python scripts/discover_jobs.py lifecycle-dry-run

# 6. Review provider-level health & error/rate-limit metrics
python scripts/discover_jobs.py provider-health

# 7. Filter matching output by freshness without altering scoring weights
python scripts/match_jobs.py --include-unknown-exp --freshness FRESH,RECENT
python scripts/match_jobs.py --include-unknown-exp --exclude-stale
```

---

## 14. Remaining Limitations & Recommended Next Phase

### Remaining Limitations
1. **Single-Process Async Scheduler:** Designed for single-node personal/local deployment using SQLite/PostgreSQL lease locks; multi-node distributed scheduling is intentionally out of scope.
2. **Board-Specific Snapshot Scope:** Only `Greenhouse`, `Lever`, and `Ashby` are configured as complete-snapshot boards for evidence-based closure (`SmartRecruiters`, `Oracle`, `Workday`, `Workable` remain protected against missing-job closure due to search filtering and page/job caps).
3. **Auto-Closure Disabled by Default:** `lifecycle.dry_run = true` and `lifecycle.allow_auto_closure = false` remain safe defaults until an operator explicitly enables closure via config or `--enable-auto-closure`.
4. **Unverified Workday/Oracle Coordinates & `Other` ATS Providers:** The 26 Workday companies without stored `*.myworkdayjobs.com` site IDs, 4 vanity Oracle portals, 6 iCIMS anti-bot portals, and 94 non-Workable `Other` companies remain outside automated ingestion.

### Recommended Next Phase (Phase 5 — Notification, Application Tracking & Digest Delivery)
- Build an application tracking workflow (`saved` / `applied` / `interviewing` / `rejected`) layered over `jobs` and `MatchResult`.
- Add deterministic daily/run-over-run delta digests highlighting newly discovered `FRESH` `STRONG`/`GOOD` matches and `REOPENED` high-fit opportunities.
- Optionally activate `allow_auto_closure = true` for `Greenhouse`/`Lever`/`Ashby` after reviewing 2–3 scheduled cycles in `lifecycle-dry-run` mode.
