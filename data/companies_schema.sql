-- PostgreSQL schema for Personal Internship Discovery & Application Engine
-- Normalized Companies Master Registry

CREATE TABLE IF NOT EXISTS companies (
    company_id UUID PRIMARY KEY,
    company_name VARCHAR(255) NOT NULL,
    website TEXT,
    industry VARCHAR(100) NOT NULL DEFAULT 'Unknown' CHECK (industry IN (
        'Software / SaaS',
        'AI / Machine Learning',
        'Data Science / Analytics',
        'FinTech / Payments',
        'Banking / Financial Services',
        'Cybersecurity',
        'Cloud / Infrastructure',
        'Developer Tools',
        'E-commerce / Consumer Technology',
        'Logistics / Mobility',
        'Healthcare Technology',
        'DeepTech / Robotics',
        'Semiconductors / Hardware',
        'Enterprise Software',
        'Telecommunications',
        'Consulting / IT Services',
        'Media / Entertainment',
        'Other',
        'Unknown'
    )),
    company_type VARCHAR(100) NOT NULL DEFAULT 'Unknown' CHECK (company_type IN (
        'Big Tech',
        'Global Product Company',
        'Indian Product Company',
        'Startup',
        'GCC',
        'FinTech',
        'Consulting / IT Services',
        'Hardware / Semiconductor',
        'DeepTech',
        'Other',
        'Unknown'
    )),
    funding_stage VARCHAR(50) NOT NULL DEFAULT 'Unknown' CHECK (funding_stage IN (
        'Bootstrapped',
        'Seed',
        'Series A',
        'Series B',
        'Series C',
        'Series D+',
        'Public',
        'Acquired',
        'Unknown'
    )),
    employee_range VARCHAR(50) NOT NULL DEFAULT 'Unknown' CHECK (employee_range IN (
        '1–10',
        '11–50',
        '51–200',
        '201–500',
        '501–1,000',
        '1,001–5,000',
        '5,001–10,000',
        '10,001+',
        'Unknown'
    )),
    india_locations JSONB NOT NULL DEFAULT '[]'::jsonb,
    internship_eligible VARCHAR(20) NOT NULL DEFAULT 'Unknown' CHECK (internship_eligible IN (
        'Yes',
        'No',
        'Unknown'
    )),
    careers_url TEXT,
    ats_provider VARCHAR(50) NOT NULL DEFAULT 'Unknown' CHECK (ats_provider IN (
        'Greenhouse',
        'Lever',
        'Ashby',
        'SmartRecruiters',
        'Recruitee',
        'Workday',
        'Oracle',
        'Taleo',
        'iCIMS',
        'Other',
        'Unknown'
    )),
    ats_identifier VARCHAR(255),
    job_source_type VARCHAR(30) NOT NULL DEFAULT 'Unknown' CHECK (job_source_type IN (
        'API',
        'JSON',
        'HTML',
        'GraphQL',
        'Browser',
        'Unknown'
    )),
    contact_source JSONB NOT NULL DEFAULT '[]'::jsonb,
    priority VARCHAR(10) NOT NULL DEFAULT 'P1' CHECK (priority IN ('P0', 'P1', 'P2')),
    last_verified_at TIMESTAMPTZ,
    description TEXT,
    original_category VARCHAR(150),
    original_location_text TEXT,
    data_confidence VARCHAR(20) NOT NULL DEFAULT 'Medium' CHECK (data_confidence IN ('High', 'Medium', 'Low')),
    data_source TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_companies_standardized_name UNIQUE (company_name),
    CONSTRAINT uq_companies_website UNIQUE (website)
);

CREATE INDEX IF NOT EXISTS idx_companies_industry ON companies (industry);
CREATE INDEX IF NOT EXISTS idx_companies_company_type ON companies (company_type);
CREATE INDEX IF NOT EXISTS idx_companies_funding_stage ON companies (funding_stage);
CREATE INDEX IF NOT EXISTS idx_companies_priority ON companies (priority);
CREATE INDEX IF NOT EXISTS idx_companies_ats_provider ON companies (ats_provider);
