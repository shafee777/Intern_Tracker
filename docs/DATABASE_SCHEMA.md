# Database Schema & Migration Guide

Intern Tracker supports SQLite (local default: `data/intern_tracker.db`) and PostgreSQL (`data/*.sql`), mapped 1:1 in `src/intern_tracker/db/models.py`.

## Tables by Phase

- **Phase 1 (`data/companies_schema.sql`):** `companies` (UUID PK, `company_name`, `ats_provider`, `ats_identifier`, `careers_url`, `priority`, etc.).
- **Phase 2 (`data/enrichment_schema.sql`):** `company_enrichments`, `enrichment_field_evidence`, `enrichment_audit_logs`.
- **Phase 3 (`data/jobs_schema.sql`):**
  - `job_discovery_runs`: Per-company sync records (`discovery_status`, `is_full_sync`, `pagination_complete`, `source_coverage`, counts, `http_status`, `error_message`, `duration_ms`).
  - `jobs`: Normalized job listings with unique constraints `uq_jobs_company_dedup_key` `(company_id, deduplication_key)` and partial unique index `uq_jobs_company_provider_external_id` `(company_id, source_provider, external_job_id) WHERE external_job_id IS NOT NULL`.
  - `job_status_history`: Audit trail for `jobs.status` (`OPEN`, `CLOSED`, `EXPIRED`, `UNKNOWN`).
- **Phase 4.4 (`src/intern_tracker/db/migrations.py` & `data/jobs_schema.sql`):**
  - Additive columns on `jobs`: `posted_at`, `source_updated_at`, `last_checked_at`, `lifecycle_state`, `lifecycle_changed_at`.
  - `discovery_batch_runs`: Parent batch record per scheduled/manual run (trigger type, overall status, counts, HTTP 429/403/retry telemetry, `error_summary`, `provider_summary`).
  - `job_lifecycle_events`: Historical audit trail for `OPEN`, `AGING`, `STALE`, `CLOSED`, `REOPENED` transitions (with `evidence` JSON and `dry_run` flag).
  - `provider_scheduler_states`: Per-provider intervals, last attempt/success, `consecutive_failures`, `cooldown_until`, cumulative `429`/`403`/retry counters.
  - `scheduler_control_states`: Singleton scheduler state (`STOPPED`/`RUNNING`/`PAUSED`/`STOPPING`), pause/stop flags, and active lease (`active_batch_run_id`, `active_owner_id`, `heartbeat_at`).
- **Phase 5 (`src/intern_tracker/db/migrations.py` & `data/phase5_schema.sql`):**
  - `job_applications`: Per-job personal tracking status (`SAVED`, `APPLIED`, `INTERVIEW`, `OFFER`, `REJECTED`, `SKIPPED`), notes, `applied_url`, `resume_version`, `saved_at`, `applied_at`, and `last_status_changed_at` (`UNIQUE` on `job_id`, `ON DELETE CASCADE`).
  - `job_application_history`: Audit trail of non-duplicate status/note transitions (`previous_status`, `new_status`, `notes`, monotonically ordered `changed_at`).

## Separated Timestamp Semantics (`jobs`)

| Column | Meaning | Rule |
|---|---|---|
| `posted_at` / `published_at` | Original posting date from source | Never overwritten with discovery timestamps |
| `source_updated_at` | Source-reported update date (when provided) | Never used as `last_seen_at` |
| `updated_at` | Last meaningful content/source update | `onupdate=utcnow` removed; not bumped by `last_seen_at` |
| `first_seen_at` | First successful discovery timestamp | Immutable once set |
| `last_seen_at` | Most recent discovery containing the job | Updated only when observed |
| `last_checked_at` | Most recent successful board observation | Updated on verified board syncs |

## Lifecycle vs Status vs Freshness

- **`jobs.status`** (`OPEN`, `CLOSED`, `EXPIRED`, `UNKNOWN`) + `is_active`: Controls whether a job is active for matching.
- **`jobs.lifecycle_state`** (`OPEN`, `AGING`, `STALE`, `CLOSED`, `REOPENED`): Tracks lifecycle stage without modifying `ck_jobs_status`.
- **Freshness** (`FRESH` 0–7d, `RECENT` 8–30d, `AGING` 31–60d, `STALE` >60d): Advisory age label computed from strongest date evidence (`posted_at` -> `published_at` -> `source_updated_at` -> `first_seen_at` -> `last_seen_at`). A >60-day job remains `status='OPEN'` while confirmed active.

## Migrations & Safety

- `init_database(engine)` runs `apply_phase44_migration(engine)` and `apply_phase5_migration(engine)` idempotently (adds missing columns, backfills only newly added columns, creates missing tables).
- `rollback_phase44_migration(engine)` and `rollback_phase5_migration(engine)` reverse Phase 4.4 / Phase 5 objects cleanly on SQLite `>=3.35` (`3.49.1` locally) without deleting `jobs` rows.
- Always back up `data/intern_tracker.db` before migrations and verify `PRAGMA integrity_check;` = `ok` and `PRAGMA foreign_key_check;` = `[]`.
