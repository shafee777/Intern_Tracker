-- Phase 5 Additive Schema: Personal Application Tracking
-- PostgreSQL-compatible DDL; mirrored 1:1 in SQLAlchemy 2.0 ORM models for SQLite compatibility.

CREATE TABLE IF NOT EXISTS job_applications (
    application_id UUID PRIMARY KEY,
    job_id UUID NOT NULL UNIQUE REFERENCES jobs(id) ON DELETE CASCADE,
    status VARCHAR(20) NOT NULL DEFAULT 'SAVED' CHECK (status IN (
        'SAVED',
        'APPLIED',
        'INTERVIEW',
        'OFFER',
        'REJECTED',
        'SKIPPED'
    )),
    notes TEXT,
    applied_url TEXT,
    resume_version VARCHAR(100),
    saved_at TIMESTAMPTZ,
    applied_at TIMESTAMPTZ,
    last_status_changed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_job_applications_status_changed
    ON job_applications (status, last_status_changed_at);

CREATE TABLE IF NOT EXISTS job_application_history (
    history_id UUID PRIMARY KEY,
    application_id UUID NOT NULL REFERENCES job_applications(application_id) ON DELETE CASCADE,
    job_id UUID NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    previous_status VARCHAR(20),
    new_status VARCHAR(20) NOT NULL CHECK (new_status IN (
        'SAVED',
        'APPLIED',
        'INTERVIEW',
        'OFFER',
        'REJECTED',
        'SKIPPED'
    )),
    notes TEXT,
    changed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_job_application_history_job_id
    ON job_application_history (job_id, changed_at);
CREATE INDEX IF NOT EXISTS idx_job_application_history_app_id
    ON job_application_history (application_id, changed_at);
