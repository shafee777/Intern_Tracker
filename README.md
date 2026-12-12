# Intern Tracker — Internship & Early-Career Discovery Engine

Personal, verification-first internship and entry-level job discovery engine targeting India-eligible software, AI/ML, and data engineering roles (`data/intern_tracker.db`).

This file is the authoritative **project overview** for developers and AI agents inspecting the repository.

---

## 1. Current Project State (`248` Companies / `1,211` Jobs)

| Layer | Metric | Current Value |
| --- | --- | --- |
| **Company Registry** | Total companies | **`248`** |
| | `VERIFIED` (careers URL + ATS verified) | **`128`** |
| | `PARTIALLY_VERIFIED` (careers URL verified, ATS pending) | **`111`** (`78` `Unknown`, `32` `Other`, `1` `Oracle`) |
| | `FAILED` (timeout / SSL / 429 / DNS / decode errors) | **`9`** |
| | `PENDING` / `NEEDS_MANUAL_REVIEW` | **`0`** / **`0`** |
| | Confirmed `careers_url` / `ats_provider` | **`239`** / **`161`** |
| | Provenance evidence / audit logs | **`1,146`** / **`380`** |
| **Job Inventory** | Total persisted `jobs` (`OPEN`) | **`1,211`** across `20` discovery runs |
| | `country = "India"` jobs | **`436`** |
| | Active Greenhouse (`12`) + Lever (`6`) boards | `17` companies with live jobs (`Fi Money` has `0` open) |

### `VERIFIED` Companies by ATS Provider (`128` total)
- **Live connectors implemented (`18`):** `Greenhouse` (`12`), `Lever` (`6`)
- **Public API connectors next (`10`):** `Ashby` (`8`), `SmartRecruiters` (`2`)
- **Enterprise / custom portals (`100`):** `Other` (`51`: TurboHire, Darwinbox, Zoho Recruit, Kula, Workable, Eightfold, SuccessFactors, Gem, Reczee, MyNextHire, Trakstar Hire, JazzHR, RippleHire, UKG Pro, Keka, Polymer, custom), `Workday` (`34`), `Oracle` (`9`), `iCIMS` (`6`)

---

## 2. Tech Stack

- **Language & Packaging:** Python `>=3.12` (`pyproject.toml`, `src/` layout)
- **Database & ORM:** SQLAlchemy `>=2.0.38`, SQLite (`data/intern_tracker.db`, PostgreSQL DDL ready in `data/*.sql` with `psycopg2-binary`)
- **Schemas & Validation:** Pydantic v2 (`>=2.9.2`)
- **HTTP & Parsing:** `httpx` (`>=0.28.1`, async with `robots.txt` checking, per-domain rate limits, exponential backoff), `beautifulsoup4` + `lxml`
- **Optional Browser Fallback:** `playwright` (`[project.optional-dependencies] browser`) — *not installed in the current environment*
- **Config & Testing:** `python-dotenv`, `pytest` (`>=9.2.0`)

---

## 3. Repository Structure

```text
Intern_Tracker/
├── .env.example                 # DB URL, HTTP rate limits, Playwright & log settings
├── pyproject.toml               # Dependencies, src pythonpath, pytest config
├── README.md                    # Project & AI-agent onboarding overview
├── docs/
│   └── Intern_Tracker_Project_Guide.pdf  # Detailed project, flow & handoff PDF
├── data/
│   ├── intern_tracker.db        # Active SQLite database (248 companies, 1,211 jobs)
│   ├── companies_schema.sql     # Phase 1 PostgreSQL DDL (companies)
│   ├── enrichment_schema.sql    # Phase 2 DDL (enrichments, evidence, audit logs)
│   ├── jobs_schema.sql          # Phase 3 DDL (jobs, discovery runs, status history)
│   ├── candidate_profile.json   # Target candidate profile (BE CSE 2027, India, skills)
│   ├── role_taxonomy.json       # 15-family role classification taxonomy
│   ├── companies.json           # Normalized seed company registry
│   ├── companies.csv / raw_companies.csv / deepseek_discovery.json
│   └── enrichment_report.md     # Generated registry summary
├── scripts/
│   ├── init_db.py               # Initialize database tables non-destructively
│   ├── load_companies.py        # Seed companies from data/companies.json
│   ├── enrich_companies.py      # Enrich, validate, stats, report, manual-verify CLI
│   ├── discover_jobs.py         # Discover & normalize Greenhouse/Lever jobs CLI
│   ├── integrate_deepseek_discovery.py
│   ├── audit_and_fix_batch.py / audit_taxonomy.py / normalize_companies.py
├── src/intern_tracker/
│   ├── config/                  # Settings & candidate_profile.py (decoupled from ingestion)
│   ├── db/                      # SQLAlchemy 2.0 models (GUID, JSONVariant) & session helpers
│   ├── http/                    # AsyncHttpClient, robots/rate-limits, OptionalPlaywrightAdapter
│   ├── schemas/                 # Pydantic v2 enrichment schemas & controlled vocabularies
│   ├── services/                # Careers/ATS discovery, enrichment, db_updater, manual_verification, job_discovery
│   ├── connectors/              # Base connector, Greenhouse, Lever, ConnectorRegistry
│   ├── normalization/           # Job, title, employment, location normalizers & deduplication
│   └── taxonomy/                # Role taxonomy loader & deterministic classifier
└── tests/                       # 84 passing tests (+2 legacy 241-row DB checks)
```

---

## 4. End-to-End Architecture & Data Flow

```text
1. Seed / Registry      companies + company_enrichments (248 companies)
         │
         ▼
2. Verification         enrich_companies.py + manual-verify + enrichment_field_evidence
         │              (VERIFIED = careers_url + ATS verified; PARTIALLY_VERIFIED = careers_url only)
         ▼
3. ATS Job Discovery    discover_jobs.py -> ConnectorRegistry (Greenhouse, Lever) -> job_discovery_runs
         │
         ▼
4. Normalization        job_normalizer.py + role_taxonomy.py + location_normalizer.py + deduplication.py
         │              -> jobs (1,211) + job_status_history (decoupled from candidate_profile)
         ▼
5. Candidate Matching   [NEXT TO BUILD] Filter OPEN India/Remote-India + early-career jobs against
         │              data/candidate_profile.json & score skill overlap
         ▼
6. Tracker & Digest     [NEXT TO BUILD] Application status table + daily new-match notifications
```

---

## 5. Development Status & Remaining Plan

### Completed
- **Phase 1 — Company Normalization & Schema:** Canonical UUID registry + SQL DDL (`companies_schema.sql`).
- **Phase 2 — Verification & Enrichment Pipeline:** Async HTTP client (`robots.txt` + backoff), careers/ATS detection, evidence & audit logging (`db_updater.py`), `manual-verify` CLI (`manual_verification.py`). `PENDING` and `NEEDS_MANUAL_REVIEW` queues drained (`0` remaining).
- **Phase 3 (Checkpoints 1–4) — Job Discovery & Normalization:**
  - Schema (`jobs`, `job_discovery_runs`, `job_status_history`)
  - Candidate profile loader (`candidate_profile.py`) & 15-family taxonomy (`role_taxonomy.py`)
  - Deterministic normalizer + location/employment/experience provenance + deduplicator
  - `GreenhouseConnector` & `LeverConnector` (`1,211` persisted jobs, `436` in India)

### What Still Needs to Be Built
1. **Expand `PARTIALLY_VERIFIED` (`111`) → `VERIFIED`:** Identify underlying ATS providers/board slugs for the `111` companies that already have a verified `careers_url` (and optionally recover the `9` `FAILED` companies).
2. **Add More ATS Connectors (`connectors/`):**
   - `AshbyConnector` (`8` verified companies ready) & `SmartRecruitersConnector` (`2` ready) — both have public JSON APIs.
   - `WorkdayConnector` (`34` verified companies) & `OracleConnector` (`9` verified companies).
3. **Job Closure Sync (`job_repository.py`):** Increment `consecutive_missing_count` and transition missing `OPEN` postings to `CLOSED` after consecutive `FULL` syncs.
4. **Phase 4 — Candidate Matching & Scoring Engine:** Filter `OPEN` jobs by `India` / `REMOTE_INDIA`, `INTERNSHIP` / `ENTRY_LEVEL` / `FRESHER` / `GRADUATE` / `STUDENT`, and score against `data/candidate_profile.json` skills.
5. **Phase 5 — Application Tracker & Scheduled Digest:** Persist personal application state (`SAVED`, `APPLIED`, `INTERVIEW`, `OFFER`, `REJECTED`) and automate daily discovery + new-match alerts.

---

## 6. Essential CLI & Verification Commands

```bat
:: Check current company & job statistics
python scripts\enrich_companies.py stats
python scripts\discover_jobs.py stats

:: List PARTIALLY_VERIFIED companies (111 total, 78 Unknown ATS)
python -c "import sqlite3; c=sqlite3.connect('data/intern_tracker.db'); print('\n'.join(f'{p} | {n} | {a} | {u}' for p,n,a,u in c.execute('SELECT co.priority, co.company_name, co.ats_provider, co.careers_url FROM companies co JOIN company_enrichments e ON co.company_id=e.company_id WHERE e.enrichment_status=? ORDER BY co.priority, co.company_name', ('PARTIALLY_VERIFIED',))))"

:: Apply manual verifications (always dry-run first!)
python scripts\enrich_companies.py manual-verify --input batch.json --dry-run
python scripts\enrich_companies.py manual-verify --input batch.json --persist

:: Discover jobs for a Greenhouse or Lever company
python scripts\discover_jobs.py discover-company --company "Razorpay" --dry-run
python scripts\discover_jobs.py discover-batch --provider all --persist

:: Run tests
python -m pytest -q
```

---

## 7. Non-Negotiable Project Rules
- **Never fabricate or guess** `careers_url` or `ats_identifier` slugs — verify live before persisting.
- **No third-party aggregators** (`LinkedIn`, `Naukri`, `Glassdoor`, `Unstop`, `Google Forms`, VC boards) as official ATS endpoints.
- **Respect `robots.txt`, rate limits, and 403/CAPTCHA gates** — never attempt CAPTCHA or WAF bypass.
- **Keep `normalization/` and `connectors/` decoupled from `candidate_profile.py`** — matching happens in a separate downstream layer.
- **Always back up `data/intern_tracker.db` before bulk DB edits** (`manual-verify --persist` does this automatically into `data/backups/`).
