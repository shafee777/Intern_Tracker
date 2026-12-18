# Architecture Overview

Intern Tracker follows an **80% deterministic engineering + 20% grounded AI** design. All discovery, validation, normalization, deduplication, persistence, scheduling, and hard eligibility filtering are deterministic.

## End-to-End Pipeline

```text
1. Company Registry       companies + company_enrichments (208 VERIFIED companies)
         │
         ▼
2. Enrichment & Evidence  enrich_companies.py -> enrichment_field_evidence + audit logs
         │
         ▼
3. Provider Scheduling    DiscoveryScheduler (scheduler_service.py)
         │                - DB lease lock (scheduler_control_states)
         │                - Per-provider intervals, concurrency & cooldowns
         │                - Workday cluster host throttling (wd*.myworkdayjobs.com)
         ▼
4. ATS Discovery          ConnectorRegistry -> 7 public JSON connectors -> job_discovery_runs
         │
         ▼
5. Normalization & Dedup  job_normalizer.py + role_taxonomy.py + deduplication.py
         │                (strictly decoupled from candidate_profile & matching)
         ▼
6. Safe Persistence       JobDiscoveryRepository (job_repository.py)
         │                - Upserts by (company_id, deduplication_key) / external_job_id
         │                - Preserves non-empty descriptions & original posting dates
         │                - Records JobStatusHistory + JobLifecycleEvent
         ▼
7. Lifecycle & Freshness  JobLifecycleService (lifecycle_service.py)
         │                - Freshness: FRESH (0-7d), RECENT (8-30d), AGING (31-60d), STALE (>60d)
         │                - Closure only on consecutive complete snapshots when explicitly enabled
         ▼
8. Candidate Matching     matcher.py + data/candidate_profile.json
                          - Stage 1: Hard eligibility gates (geography, tech role, experience)
                          - Stage 2: Suitability scoring (0-100) + freshness filtering
         │
         ▼
9. Phase 5 Consumption    application_service.py + feed_service.py + digest_service.py
                          - job_applications & job_application_history
                          - Freshness-first feed, Internship/New-Grad vs Entry Full-Time split
                          - Grounded delta digests & loopback web dashboard (127.0.0.1:8765)
```

## Module Responsibilities & Boundaries

- `src/intern_tracker/config/`: `settings.py` (env/DB settings), `candidate_profile.py` (strict profile loader), `automation.py` (loads `data/automation_config.json`).
- `src/intern_tracker/http/`: `client.py` (`AsyncHttpClient`, `extract_rate_limit_host`, `detect_access_block`, retry/429/403 telemetry), `diagnostics.py`, `browser.py` (optional Playwright fallback).
- `src/intern_tracker/connectors/`: `base.py`, `registry.py`, `schemas.py`, and provider connectors (`greenhouse.py`, `lever.py`, `ashby.py`, `smartrecruiters.py`, `oracle_cloud.py`, `workday.py`, `workable.py`).
- `src/intern_tracker/normalization/` & `src/intern_tracker/taxonomy/`: Offline deterministic normalization, deduplication keys, and Taxonomy v1.1 (`15` families, `26` roles, `320` `title_aliases`).
- `src/intern_tracker/matching/`: Hard eligibility + suitability scoring + freshness filters. **Never imported by `connectors/` or `normalization/`.**
- `src/intern_tracker/services/`: Orchestration (`job_discovery_service.py`, `scheduler_service.py`, `lifecycle_service.py`, `job_repository.py`, `application_service.py`, `feed_service.py`, `digest_service.py`, enrichment/reporting services).
- `src/intern_tracker/web/`: Lightweight stdlib `ThreadingHTTPServer`, JSON API, and offline HTML/JS dashboard (`127.0.0.1` loopback-only by default).
- `src/intern_tracker/db/`: SQLAlchemy 2.0 ORM (`models.py`), engine/session with `PRAGMA foreign_keys=ON` & `busy_timeout=5000` (`session.py`), and reversible Phase 4.4 migration (`migrations.py`).
