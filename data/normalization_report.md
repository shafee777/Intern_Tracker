# Companies Master Registry — Normalization Report

Generated at: `2026-12-09T06:20:00Z`
Source file: `data/raw_companies.csv` (preserved unmodified)

## 1. Summary Metrics

| Metric | Count |
|---|---:|
| Total raw company records parsed (excluding summary/header rows) | 327 |
| Total unique normalized companies | 241 |
| Duplicate records detected and removed | 86 |
| Companies with missing or invalid websites | 0 |
| Companies with unverified careers pages (`careers_url = NULL`) | 241 |
| Companies with unknown ATS providers (`ats_provider = 'Unknown'`) | 241 |
| Companies with unknown funding stages (`funding_stage = 'Unknown'`) | 224 |
| Records flagged with ambiguities / special verification notes | 14 |

## 2. Duplicate Records Detected

All **86** duplicate records originated from the appended `Newly Added Companies — Dec 2026` block at the bottom of `data/raw_companies.csv`, which repeated entries already present in the primary directory:

- Duplicate company rows skipped after exact match against primary directory: 86 (lines 257–348 in `data/raw_companies.csv`).
- Zero distinct companies were lost; all 241 unique companies from the primary directory are preserved.

## 3. Breakdown by Industry

| Industry | Count |
|---|---:|
| FinTech / Payments | 43 |
| Software / SaaS | 23 |
| AI / Machine Learning | 21 |
| Banking / Financial Services | 20 |
| E-commerce / Consumer Technology | 17 |
| Developer Tools | 15 |
| Enterprise Software | 15 |
| Semiconductors / Hardware | 14 |
| Data Science / Analytics | 13 |
| Logistics / Mobility | 12 |
| Cloud / Infrastructure | 11 |
| Cybersecurity | 10 |
| Healthcare Technology | 8 |
| DeepTech / Robotics | 7 |
| Media / Entertainment | 6 |
| Consulting / IT Services | 4 |
| Telecommunications | 2 |

## 4. Breakdown by Company Type

| Company Type | Count |
|---|---:|
| Indian Product Company | 64 |
| FinTech | 42 |
| Global Product Company | 41 |
| GCC | 25 |
| Startup | 25 |
| Consulting / IT Services | 15 |
| DeepTech | 13 |
| Hardware / Semiconductor | 9 |
| Big Tech | 7 |

## 5. Breakdown by Funding Stage

> **Verification note:** Only explicitly stated funding stages in the supplied text (`Bootstrapped`, `Series A`, `Series B`, `Series C`) were populated. Ambiguous strings (`Seed/Series A`, `Series B/Growth`, `Early-stage`, `Early-growth`) and unverified companies remain `Unknown`.

| Funding Stage | Count |
|---|---:|
| Unknown | 224 |
| Series A | 8 |
| Series B | 5 |
| Bootstrapped | 3 |
| Series C | 1 |

## 6. Breakdown by Priority

- **P0**: Early-stage startups (`company_type = 'Startup'`), plus non-Big-Tech companies with `Chennai` or explicit `Remote-India` presence.
- **P1**: Growing product, SaaS, FinTech, DeepTech, hardware, consulting, and GCC engineering teams outside P0/P2.
- **P2**: Large global hyperscalers (`Big Tech`) with highly competitive or infrequent internship pipelines.

| Priority | Count |
|---|---:|
| P1 | 162 |
| P0 | 72 |
| P2 | 7 |

## 7. Records Requiring Manual Verification

All **241** records require Phase 0 live verification for `careers_url`, `ats_provider`, `ats_identifier`, `job_source_type`, `internship_eligible`, `employee_range`, `funding_stage` (where `Unknown`), and `contact_source`.

### Specific Ambiguous Records Flagged During Normalization

- **Netflix**: Location token 'Remote-friendly' does not explicitly state 'Remote-India'
- **Money Forward**: Non-India location token 'Tokyo' excluded from india_locations
- **Slice**: Description notes merger; verify current corporate/careers entity
- **Hyperswitch**: Application portal noted as shared with Juspay; verify duplicate polling risk
- **Stable Money**: Description mentions early-stage/early-growth without exact funding round
- **Gupshup**: Description notes 2025 layoffs; verify active hiring before prioritizing
- **Composio**: Funding text 'Seed/Series A' spans two controlled stages; Location token 'Remote' does not explicitly state 'Remote-India'
- **Portkey**: Description mentions early-stage/early-growth without exact funding round
- **Smallest.ai**: Funding text 'Seed/Series A' spans two controlled stages
- **SuperOps**: Funding text 'Series B/Growth' is mixed/unverified
- **Rocket.new**: Description mentions early-stage/early-growth without exact funding round
- **Maxim AI**: Description mentions early-stage/early-growth without exact funding round
- **Lyzr**: Description mentions early-stage/early-growth without exact funding round
- **Last9**: Description mentions early-stage/early-growth without exact funding round

## 8. Representation & Verification Notes

- **Missing values:** Represented as `null` in `data/companies.json`, `NULL` in PostgreSQL (`data/companies_schema.sql`), and empty strings (`""`) in `data/companies.csv` (compatible with PostgreSQL `COPY ... WITH (FORMAT csv, HEADER true)`).
- **No external scraping or fabrication:** Zero websites, career URLs, ATS providers, employee counts, or personal contacts were guessed or fetched.
