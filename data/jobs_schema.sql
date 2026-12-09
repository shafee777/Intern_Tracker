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
    application_deadline TIMESTAMPTZ,
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_verified_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    status VARCHAR(20) NOT NULL DEFAULT 'UNKNOWN' CHECK (status IN (
        'OPEN',
        'CLOSED',
        'EXPIRED',
        'UNKNOWN'
    )),
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    closure_reason TEXT,
    consecutive_missing_count INTEGER NOT NULL DEFAULT 0,
    status_changed_at TIMESTAMPTZ,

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
