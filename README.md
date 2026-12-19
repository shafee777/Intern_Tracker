# Intern Tracker — Internship & Early-Career Discovery Engine

Personal, verification-first internship and entry-level job discovery platform targeting India-eligible software engineering, full-stack, AI/LLM, data, and cloud roles.

For AI agent rules and operational guardrails, see [AGENTS.md](AGENTS.md). For detailed technical documentation, see [docs/PROJECT_STATUS.md](docs/PROJECT_STATUS.md).

---

## 1. Current Verified Local Baseline (`208` Companies / `19,823` Jobs)

| Layer | Metric | Verified Local Value |
|---|---|---|
| **Company Registry** | Total companies (`companies`) | **`208`** (`100% VERIFIED`) |
| **Job Inventory** | Active `OPEN` jobs (`jobs`) | **`19,823`** (`15,015` India / `REMOTE_INDIA`, `0` duplicate keys, `0` lifecycle mutations) |
| **ATS Connectors** | Integrated public connectors | **31 active** (`Greenhouse`, `Lever`, `Ashby`, `SmartRecruiters`, `Oracle`, `Workday`, `Workable`, `Eightfold`, `Keka`, `Kula`, `Zoho Recruit`, `PyjamaHR`, `Amazon`, `Google`, `D. E. Shaw`, `Apple`, `Freshteam`, `Phenom`, `SAP SuccessFactors`, `MyNextHire`, `Radancy`, `Avature`, `UKG Pro`, `Reczee`, `Trakstar Hire`, `JazzHR`, `Kenexa BrassRing`, `Upstox`, `Goldman Sachs`, `Atlassian`, `JSON-LD`) + `iCIMS`/gated targets disabled (`0` `NEVER_ATTEMPTED`) |
| **Matching (Phase 5 Feed)** | Strict / Relaxed non-stale visible (`17,823` pre-Virtusa) | **`98`** (`FRESH=35, RECENT=38, AGING=25`) / **`1,013`** (`FRESH=346, RECENT=392, AGING=275`); `48h` digest (`19,823`): **`42` `STRONG` + `27` `GOOD`** |
| **Test Suite** | `python -m pytest -q` | **`168 passed`** (`0` failed, `0` deselections) |
| **Database Health** | `PRAGMA integrity_check` / `foreign_key_check` | **`ok`** / **`0` violations** |

> Note: A separate paused AWS EC2 soak-test deployment historically reached `7,048` jobs across `5` batches. See [docs/PROJECT_STATUS.md](docs/PROJECT_STATUS.md) for local-vs-EC2 reconciliation details.

---

## 2. Tech Stack

- **Language & Packaging:** Python `>=3.12` (`pyproject.toml`, `src/` layout)
- **Database & ORM:** SQLAlchemy `>=2.0.38`, SQLite (`data/intern_tracker.db`, PostgreSQL DDL in `data/*.sql` with `psycopg2-binary`)
- **Schemas & Validation:** Pydantic v2 (`>=2.9.2`)
- **HTTP & Parsing:** `httpx` (`>=0.28.1`, async per-domain & cluster rate-limiting, retries, block detection), `beautifulsoup4`, `lxml`
- **Testing:** `pytest` (`>=9.2.0`), `python-dotenv`

---

## 3. Repository Structure

```text
Intern_Tracker/
├── AGENTS.md                        # Canonical agent instructions and safety rules
├── README.md                        # Project overview & quickstart
├── pyproject.toml                   # Dependencies, src pythonpath, pytest config
├── docs/                            # Modular architecture, schema, provider, & roadmap docs
├── reports/                         # Phase 4.2, 4.3, 4.3.1, and 4.4 validation reports
├── data/
│   ├── intern_tracker.db            # Local SQLite database (gitignored backups in data/backups/)
│   ├── automation_config.json       # Scheduler, provider, freshness, & lifecycle policy
│   ├── candidate_profile.json       # Target candidate profile (2027 BE CSE, India, skills)
│   ├── role_taxonomy.json           # Taxonomy v1.1 (15 families, 26 roles, 320 title aliases)
│   └── *_schema.sql                 # PostgreSQL-compatible DDL
├── scripts/
│   ├── discover_jobs.py             # Discovery, scheduler, lifecycle dry-run & health CLI
│   ├── match_jobs.py                # Deterministic candidate-to-job matching & ranking CLI
│   ├── phase5_feed.py               # Phase 5 personal feed, tracking, digest & local dashboard CLI
│   ├── enrich_companies.py          # Company enrichment, verification & stats CLI
│   ├── init_db.py / load_companies.py
└── src/intern_tracker/
    ├── config/                      # Settings, candidate_profile.py, automation.py
    ├── db/                          # SQLAlchemy 2.0 models, session, reversible migrations
    ├── http/                        # AsyncHttpClient, Workday host clustering, diagnostics
    ├── connectors/                  # Base connector, 28 ATS/portal connectors, ConnectorRegistry
    ├── normalization/               # Job, title, employment, location normalizers & dedup
    ├── taxonomy/                    # Role taxonomy loader & deterministic classifier
    ├── matching/                    # Hard eligibility gates, scoring, freshness filtering
    ├── services/                    # Discovery, repository, lifecycle, scheduler, enrichment, feed, digest, tracking
    └── web/                         # Lightweight loopback Phase 5 HTML dashboard & JSON API
```

---

## 4. Quickstart Commands (Windows Local)

```powershell
# Run full test suite
python -m pytest -q

# Check scheduler health, provider states, and inventory
python scripts/discover_jobs.py --scheduler-status

# Evaluate job freshness & proposed lifecycle transitions (read-only dry-run)
python scripts/discover_jobs.py lifecycle-dry-run

# Run deterministic candidate matching (strict vs relaxed, with freshness filters)
python scripts/match_jobs.py --limit 0
python scripts/match_jobs.py --include-unknown-exp --freshness FRESH,RECENT
# Run Phase 5 personal feed, delta digest, & loopback web dashboard
python scripts/phase5_feed.py feed --limit 25
python scripts/phase5_feed.py digest --since-hours 48 --write
python scripts/phase5_feed.py serve --port 8765
```

See [docs/DEVELOPMENT_GUIDE.md](docs/DEVELOPMENT_GUIDE.md) for full CLI usage, [reports/phase45_audit_report.md](reports/phase45_audit_report.md) for the completed Phase 45 audit, and [reports/phase5_implementation_report.md](reports/phase5_implementation_report.md) for the completed Phase 5 report.
