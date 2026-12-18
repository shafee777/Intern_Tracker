-- Phase 3 Additive Schema: Job Discovery Engine
-- Purely additive: does NOT alter, drop, or recreate `companies` or Phase 2 enrichment tables.
-- PostgreSQL-compatible DDL; mirrored 1:1 in SQLAlchemy 2.0 ORM models for SQLite compatibility.

CREATE TABLE IF NOT EXISTS job_discovery_runs (
    run_id UUID PRIMARY KEY,
    batch_run_id UUID NOT NULL,
    company_id UUID NOT NULL REFERENCES companies(company_id) ON DELETE CASCADE,
    source_provider VARCHAR(100) NOT NULL DEFAULT 'Unknown',
    connector_name VARCHAR(100) NOT NULL,
    source_scope VARCHAR(255) NOT NULL DEFAULT 'default',
    source_endpoint TEXT,
    discovery_status VARCHAR(30) NOT NULL DEFAULT 'FAILED' CHECK (discovery_status IN (
        'SUCCESS',
        'EMPTY_SUCCESS',
        'PARTIAL',
        'FAILED',
        'BLOCKED',
        'UNSUPPORTED'
    )),
    is_full_sync BOOLEAN NOT NULL DEFAULT FALSE,
    pagination_complete BOOLEAN NOT NULL DEFAULT FALSE,
    source_coverage VARCHAR(30) NOT NULL DEFAULT 'UNKNOWN' CHECK (source_coverage IN (
        'FULL',
        'PARTIAL',
        'NONE',
        'UNKNOWN'
    )),
    sync_started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    sync_completed_at TIMESTAMPTZ,
    raw_count INTEGER NOT NULL DEFAULT 0,
    normalized_count INTEGER NOT NULL DEFAULT 0,
    new_count INTEGER NOT NULL DEFAULT 0,
    updated_count INTEGER NOT NULL DEFAULT 0,
    duplicate_count INTEGER NOT NULL DEFAULT 0,
    rejected_count INTEGER NOT NULL DEFAULT 0,
    http_status INTEGER,
    error_message TEXT,
    duration_ms INTEGER,
    dry_run BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_job_discovery_runs_company_scope_completed
    ON job_discovery_runs (company_id, source_scope, sync_completed_at);
CREATE INDEX IF NOT EXISTS idx_job_discovery_runs_status
    ON job_discovery_runs (discovery_status);
CREATE INDEX IF NOT EXISTS idx_job_discovery_runs_batch
    ON job_discovery_runs (batch_run_id);

CREATE TABLE IF NOT EXISTS jobs (
    id UUID PRIMARY KEY,
    company_id UUID NOT NULL REFERENCES companies(company_id) ON DELETE CASCADE,
    external_job_id VARCHAR(255),
    source_provider VARCHAR(100) NOT NULL DEFAULT 'Unknown',
    connector_name VARCHAR(100) NOT NULL,
    source_board_identifier VARCHAR(255),
    source_scope VARCHAR(255) NOT NULL DEFAULT 'default',
    last_seen_run_id UUID REFERENCES job_discovery_runs(run_id) ON DELETE SET NULL,

    title VARCHAR(500) NOT NULL,
    original_job_title VARCHAR(500) NOT NULL,
    description TEXT,
    description_text TEXT,
    department VARCHAR(255),
    team VARCHAR(255),
    category VARCHAR(255),
    canonical_role VARCHAR(150) NOT NULL DEFAULT 'Unknown',
    role_family VARCHAR(100) NOT NULL DEFAULT 'Other Technical Roles',
    role_specialization JSONB NOT NULL DEFAULT '[]'::jsonb,
    role_classification_confidence VARCHAR(20) NOT NULL DEFAULT 'Low' CHECK (role_classification_confidence IN (
        'High',
        'Medium',
        'Low'
    )),
    role_classification_method VARCHAR(50) NOT NULL DEFAULT 'unknown',

    employment_type VARCHAR(30) NOT NULL DEFAULT 'UNKNOWN' CHECK (employment_type IN (
        'INTERNSHIP',
        'FULL_TIME',
        'PART_TIME',
        'CONTRACT',
        'APPRENTICESHIP',
        'UNKNOWN'
    )),
    experience_level VARCHAR(30) NOT NULL DEFAULT 'UNKNOWN' CHECK (experience_level IN (
        'INTERNSHIP',
        'STUDENT',
        'GRADUATE',
        'FRESHER',
        'ENTRY_LEVEL',
        'MID_LEVEL',
        'SENIOR',
        'UNKNOWN'
    )),
    min_experience_years NUMERIC(4, 1),
    max_experience_years NUMERIC(4, 1),
    internship_duration VARCHAR(100),
    internship_type VARCHAR(100),
    work_schedule VARCHAR(100),

    graduation_year_eligibility VARCHAR(30) NOT NULL DEFAULT 'UNCLEAR' CHECK (graduation_year_eligibility IN (
        'ELIGIBLE',
        'LIKELY_ELIGIBLE',
        'UNCLEAR',
        'NOT_ELIGIBLE'
    )),
    degree_eligibility VARCHAR(30) NOT NULL DEFAULT 'UNCLEAR' CHECK (degree_eligibility IN (
        'ELIGIBLE',
        'LIKELY_ELIGIBLE',
        'UNCLEAR',
        'NOT_ELIGIBLE'
    )),
    fresher_eligible VARCHAR(30) NOT NULL DEFAULT 'UNCLEAR' CHECK (fresher_eligible IN (
        'ELIGIBLE',
        'LIKELY_ELIGIBLE',
        'UNCLEAR',
        'NOT_ELIGIBLE'
    )),
    location_eligibility VARCHAR(30) NOT NULL DEFAULT 'UNCLEAR' CHECK (location_eligibility IN (
        'ELIGIBLE',
        'LIKELY_ELIGIBLE',
        'UNCLEAR',
        'NOT_ELIGIBLE'
    )),
    eligibility_confidence VARCHAR(20) NOT NULL DEFAULT 'Unknown' CHECK (eligibility_confidence IN (
        'High',
        'Medium',
        'Low',
        'Unknown'
    )),

    location TEXT,
    normalized_location TEXT,
    country VARCHAR(100),
    workplace_type VARCHAR(20) NOT NULL DEFAULT 'UNKNOWN' CHECK (workplace_type IN (
        'ON_SITE',
        'HYBRID',
        'REMOTE',
        'UNKNOWN'
    )),
    remote_eligibility VARCHAR(30) NOT NULL DEFAULT 'UNKNOWN' CHECK (remote_eligibility IN (
        'REMOTE_INDIA',
        'REMOTE_RESTRICTED_OTHER',
        'REMOTE_GLOBAL_UNVERIFIED',
        'NOT_REMOTE',
        'UNKNOWN'
    )),
    relocation_support VARCHAR(20) NOT NULL DEFAULT 'UNKNOWN' CHECK (relocation_support IN (
        'YES',
        'NO',
        'UNKNOWN'
    )),

    job_url TEXT,
    application_url TEXT,
    source_url TEXT,

    published_at TIMESTAMPTZ,
    posted_at TIMESTAMPTZ,
    source_updated_at TIMESTAMPTZ,
    application_deadline TIMESTAMPTZ,
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_checked_at TIMESTAMPTZ,
    last_verified_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    status VARCHAR(20) NOT NULL DEFAULT 'UNKNOWN' CHECK (status IN (
        'OPEN',
        'CLOSED',
        'EXPIRED',
        'UNKNOWN'
    )),
    lifecycle_state VARCHAR(20) NOT NULL DEFAULT 'OPEN' CHECK (lifecycle_state IN (
        'OPEN',
        'AGING',
        'STALE',
        'CLOSED',
        'REOPENED'
    )),
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    closure_reason TEXT,
    consecutive_missing_count INTEGER NOT NULL DEFAULT 0,
    status_changed_at TIMESTAMPTZ,
    lifecycle_changed_at TIMESTAMPTZ,

    raw_payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    extraction_metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    field_provenance JSONB NOT NULL DEFAULT '{}'::jsonb,
    content_hash VARCHAR(64) NOT NULL,
    canonical_url TEXT,
    deduplication_key VARCHAR(255) NOT NULL,

    CONSTRAINT uq_jobs_company_dedup_key UNIQUE (company_id, deduplication_key)
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_jobs_company_provider_external_id
    ON jobs (company_id, source_provider, external_job_id)
    WHERE external_job_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_jobs_company_status
    ON jobs (company_id, status);
CREATE INDEX IF NOT EXISTS idx_jobs_lifecycle_state
    ON jobs (lifecycle_state);
CREATE INDEX IF NOT EXISTS idx_jobs_company_canonical_url
    ON jobs (company_id, canonical_url);
CREATE INDEX IF NOT EXISTS idx_jobs_employment_experience
    ON jobs (employment_type, experience_level);
CREATE INDEX IF NOT EXISTS idx_jobs_role_family
    ON jobs (role_family);
CREATE INDEX IF NOT EXISTS idx_jobs_source_provider
    ON jobs (source_provider);
CREATE INDEX IF NOT EXISTS idx_jobs_last_seen_at
    ON jobs (last_seen_at);
CREATE INDEX IF NOT EXISTS idx_jobs_remote_eligibility
    ON jobs (remote_eligibility);

CREATE TABLE IF NOT EXISTS job_status_history (
    history_id UUID PRIMARY KEY,
    job_id UUID NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    run_id UUID REFERENCES job_discovery_runs(run_id) ON DELETE SET NULL,
    previous_status VARCHAR(20),
    new_status VARCHAR(20) NOT NULL CHECK (new_status IN (
        'OPEN',
        'CLOSED',
        'EXPIRED',
        'UNKNOWN'
    )),
    reason TEXT NOT NULL,
    changed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_job_status_history_job_id
    ON job_status_history (job_id, changed_at);

CREATE TABLE IF NOT EXISTS discovery_batch_runs (
    batch_run_id UUID PRIMARY KEY,
    trigger_type VARCHAR(20) NOT NULL DEFAULT 'manual' CHECK (trigger_type IN ('scheduled','manual')),
    overall_status VARCHAR(30) NOT NULL DEFAULT 'RUNNING' CHECK (overall_status IN (
        'RUNNING',
        'COMPLETED',
        'COMPLETED_WITH_ERRORS',
        'FAILED',
        'CANCELLED'
    )),
    started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    completed_at TIMESTAMPTZ,
    duration_ms INTEGER,
    companies_targeted INTEGER NOT NULL DEFAULT 0,
    companies_succeeded INTEGER NOT NULL DEFAULT 0,
    companies_empty INTEGER NOT NULL DEFAULT 0,
    companies_partial INTEGER NOT NULL DEFAULT 0,
    companies_failed INTEGER NOT NULL DEFAULT 0,
    companies_blocked INTEGER NOT NULL DEFAULT 0,
    companies_unsupported INTEGER NOT NULL DEFAULT 0,
    raw_jobs_fetched INTEGER NOT NULL DEFAULT 0,
    new_jobs_inserted INTEGER NOT NULL DEFAULT 0,
    existing_jobs_updated INTEGER NOT NULL DEFAULT 0,
    duplicate_jobs_detected INTEGER NOT NULL DEFAULT 0,
    rejected_jobs_count INTEGER NOT NULL DEFAULT 0,
    jobs_marked_aging INTEGER NOT NULL DEFAULT 0,
    jobs_marked_stale INTEGER NOT NULL DEFAULT 0,
    jobs_marked_closed INTEGER NOT NULL DEFAULT 0,
    jobs_reopened INTEGER NOT NULL DEFAULT 0,
    http_429_count INTEGER NOT NULL DEFAULT 0,
    http_403_captcha_count INTEGER NOT NULL DEFAULT 0,
    retry_count INTEGER NOT NULL DEFAULT 0,
    dry_run BOOLEAN NOT NULL DEFAULT FALSE,
    lifecycle_dry_run BOOLEAN NOT NULL DEFAULT TRUE,
    error_summary JSONB NOT NULL DEFAULT '[]'::jsonb,
    provider_summary JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_discovery_batch_runs_started_at
    ON discovery_batch_runs (started_at);
CREATE INDEX IF NOT EXISTS idx_discovery_batch_runs_status
    ON discovery_batch_runs (overall_status);

CREATE TABLE IF NOT EXISTS job_lifecycle_events (
    event_id UUID PRIMARY KEY,
    job_id UUID NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    batch_run_id UUID REFERENCES discovery_batch_runs(batch_run_id) ON DELETE SET NULL,
    run_id UUID REFERENCES job_discovery_runs(run_id) ON DELETE SET NULL,
    previous_state VARCHAR(20),
    new_state VARCHAR(20) NOT NULL CHECK (new_state IN ('OPEN','AGING','STALE','CLOSED','REOPENED')),
    previous_status VARCHAR(20),
    new_status VARCHAR(20),
    reason TEXT NOT NULL,
    evidence JSONB NOT NULL DEFAULT '{}'::jsonb,
    dry_run BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_job_lifecycle_events_job_id
    ON job_lifecycle_events (job_id, created_at);
CREATE INDEX IF NOT EXISTS idx_job_lifecycle_events_batch_run_id
    ON job_lifecycle_events (batch_run_id);

CREATE TABLE IF NOT EXISTS provider_scheduler_states (
    provider_name VARCHAR(100) PRIMARY KEY,
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    interval_minutes INTEGER NOT NULL DEFAULT 60,
    last_attempted_at TIMESTAMPTZ,
    last_succeeded_at TIMESTAMPTZ,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    cooldown_until TIMESTAMPTZ,
    total_runs INTEGER NOT NULL DEFAULT 0,
    total_failures INTEGER NOT NULL DEFAULT 0,
    total_429 INTEGER NOT NULL DEFAULT 0,
    total_403_captcha INTEGER NOT NULL DEFAULT 0,
    total_retries INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS scheduler_control_states (
    scheduler_name VARCHAR(50) PRIMARY KEY DEFAULT 'default',
    status VARCHAR(20) NOT NULL DEFAULT 'STOPPED' CHECK (status IN ('STOPPED','RUNNING','PAUSED','STOPPING')),
    is_paused BOOLEAN NOT NULL DEFAULT FALSE,
    stop_requested BOOLEAN NOT NULL DEFAULT FALSE,
    interval_minutes INTEGER NOT NULL DEFAULT 60,
    active_batch_run_id UUID,
    active_owner_id VARCHAR(120),
    heartbeat_at TIMESTAMPTZ,
    last_run_started_at TIMESTAMPTZ,
    last_run_completed_at TIMESTAMPTZ,
    next_run_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
