-- Additive Enrichment Architecture for Personal Internship Discovery & Application Engine
-- Does NOT modify, alter, drop, or recreate the existing `companies` table.

CREATE TABLE IF NOT EXISTS company_enrichments (
    enrichment_id UUID PRIMARY KEY,
    company_id UUID NOT NULL UNIQUE REFERENCES companies(company_id) ON DELETE CASCADE,
    enrichment_status VARCHAR(30) NOT NULL DEFAULT 'PENDING' CHECK (enrichment_status IN (
        'PENDING',
        'IN_PROGRESS',
        'VERIFIED',
        'PARTIALLY_VERIFIED',
        'FAILED',
        'NEEDS_MANUAL_REVIEW'
    )),
    last_attempted_at TIMESTAMPTZ,
    last_succeeded_at TIMESTAMPTZ,
    retry_count INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    needs_manual_review_reason TEXT,
    discovered_careers_url TEXT,
    detected_ats_label VARCHAR(100),
    detected_job_source_label VARCHAR(50),
    browser_fallback_used BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_company_enrichments_status
    ON company_enrichments (enrichment_status);
CREATE INDEX IF NOT EXISTS idx_company_enrichments_last_attempted
    ON company_enrichments (last_attempted_at);

CREATE TABLE IF NOT EXISTS enrichment_field_evidence (
    evidence_id UUID PRIMARY KEY,
    company_id UUID NOT NULL REFERENCES companies(company_id) ON DELETE CASCADE,
    field_name VARCHAR(100) NOT NULL,
    observed_value JSONB,
    applied_value JSONB,
    source_url TEXT,
    extraction_method VARCHAR(50) NOT NULL DEFAULT 'unknown',
    confidence_level VARCHAR(20) NOT NULL DEFAULT 'Low' CHECK (confidence_level IN (
        'High',
        'Medium',
        'Low'
    )),
    verification_status VARCHAR(30) NOT NULL DEFAULT 'UNVERIFIED' CHECK (verification_status IN (
        'VERIFIED',
        'PARTIALLY_VERIFIED',
        'UNVERIFIED',
        'CONFLICTING',
        'REJECTED'
    )),
    was_applied BOOLEAN NOT NULL DEFAULT FALSE,
    notes TEXT,
    retrieved_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_evidence_company_field
    ON enrichment_field_evidence (company_id, field_name);
CREATE INDEX IF NOT EXISTS idx_evidence_verification_status
    ON enrichment_field_evidence (verification_status);

CREATE TABLE IF NOT EXISTS enrichment_audit_logs (
    audit_id UUID PRIMARY KEY,
    company_id UUID NOT NULL REFERENCES companies(company_id) ON DELETE CASCADE,
    run_id UUID NOT NULL,
    action VARCHAR(50) NOT NULL,
    previous_status VARCHAR(30),
    new_status VARCHAR(30) NOT NULL,
    fields_updated JSONB NOT NULL DEFAULT '[]'::jsonb,
    fields_skipped JSONB NOT NULL DEFAULT '[]'::jsonb,
    error_message TEXT,
    duration_ms INTEGER,
    dry_run BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_audit_logs_company_id
    ON enrichment_audit_logs (company_id);
CREATE INDEX IF NOT EXISTS idx_audit_logs_run_id
    ON enrichment_audit_logs (run_id);
CREATE INDEX IF NOT EXISTS idx_audit_logs_created_at
    ON enrichment_audit_logs (created_at);
