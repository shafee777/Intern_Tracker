# AGENTS.md — Intern Tracker Agent Instructions

Canonical instructions for AI coding agents working in `shafee777/Intern_Tracker`.
Read this file together with [README.md](README.md) and the targeted docs in [docs/](docs/PROJECT_STATUS.md) before editing code.

---

## 1. Core Architecture Philosophy (80% + 20%)

- **80% Deterministic Engineering:** ATS discovery, HTTP rate-limiting, normalization, source validation, deduplication, eligibility rules, database persistence, scheduling, and observability must remain 100% deterministic.
- **20% Grounded AI:** AI may assist with role classification, semantic relevance, and explainable ranking/summaries, strictly grounded in observed job descriptions and structured records.
- **Strict Decoupling Invariant:** `src/intern_tracker/connectors/` and `src/intern_tracker/normalization/` must never import `intern_tracker.matching` or `candidate_profile` (enforced by tests in `tests/test_job_matching.py`).

---

## 2. Mandatory Engineering & Safety Rules

1. **Inspect before modifying:** Check `git status`, existing files, schemas, and tests before assuming paths or behavior. Verify claims against local code rather than external summaries.
2. **Minimal, targeted changes:** Preserve existing architecture, helpers, and backward compatibility; avoid rewrites.
3. **Never fabricate source data:** Never guess or invent `careers_url`, `ats_identifier`, Workday/Oracle host/site coordinates, job URLs, company facts, or candidate eligibility. Do not use third-party job aggregators as official ATS endpoints.
4. **Do not weaken eligibility gates:** Never relax candidate eligibility rules merely to inflate match counts, and never hardcode candidate facts outside `data/candidate_profile.json`.
5. **Respect access controls & rate limits:** Never bypass CAPTCHAs, Cloudflare, HTTP 401/403/405 gates, or `robots.txt`. Preserve Workday cluster throttling (`wd*.myworkdayjobs.com`). Do not increase provider concurrency/intervals in `data/automation_config.json` without measured evidence.
6. **Lightweight infrastructure only:** Keep Python 3.12 + SQLAlchemy + SQLite/PostgreSQL + `asyncio`; do not add Redis, Kafka, Celery, or Kubernetes.
7. **Lifecycle & DB safety:**
   - Never run `lifecycle-apply` or enable `allow_auto_closure = true` without explicit user authorization.
   - Never treat `FAILED`, `BLOCKED`, `UNSUPPORTED`, `PARTIAL`, or a single `EMPTY_SUCCESS` run as evidence that jobs closed.
   - Always back up `data/intern_tracker.db` into `data/backups/` before persistent DB migrations or bulk writes, and never mutate production/audit data during read-only audits.
8. **AWS & production isolation:** The Sydney EC2 deployment (`ap-southeast-2`) is **paused** as a reference deployment. Never SSH, deploy, resume, stop, terminate, or modify AWS resources or production databases without explicit user approval. Local development runs on Windows against local SQLite (`data/intern_tracker.db`).
9. **Testing & reporting honesty:**
   - Add regression tests for every bug fix and run focused tests before the full suite (`python -m pytest -q`).
   - Never commit or push unless explicitly asked.
   - Never claim tests passed unless executed after the final edit; separate verified local facts from historical EC2 results.

---

## 3. Repository Map & Documentation Index

| Document | Purpose |
|---|---|
| [README.md](README.md) | Project overview, quickstart, and key CLI entrypoints |
| [docs/PROJECT_STATUS.md](docs/PROJECT_STATUS.md) | Verified local baseline vs historical EC2 soak test and known sync gaps |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | End-to-end pipeline, package boundaries, and orchestration flow |
| [docs/DATABASE_SCHEMA.md](docs/DATABASE_SCHEMA.md) | Schema across Phases 1–4.4, timestamps, lifecycle vs freshness, migrations |
| [docs/ATS_PROVIDERS.md](docs/ATS_PROVIDERS.md) | Integrated ATS connectors, Workday host clustering, provider policies |
| [docs/DEVELOPMENT_GUIDE.md](docs/DEVELOPMENT_GUIDE.md) | Windows PowerShell setup, configuration, and CLI commands |
| [docs/TESTING_STRATEGY.md](docs/TESTING_STRATEGY.md) | Test suites, mocking patterns, DB/isolation guards |
| [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) | Local Windows workflow, AWS paused reference state, operational guardrails |
| [docs/ROADMAP.md](docs/ROADMAP.md) | Current Phase 45 (Company Coverage & Job Quality Audit) and Phase 5 plan |
