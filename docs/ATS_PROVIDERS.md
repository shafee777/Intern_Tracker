# ATS Provider Integrations & Scheduling Policies

All connectors live in `src/intern_tracker/connectors/` and are resolved without slug guessing by `ConnectorRegistry` (`registry.py`).

## Integrated Providers (`data/automation_config.json`)

| Provider | Connector | Endpoint / Mechanism | Snapshot Capable | Default Interval | Concurrency / Host | Delay (s) | Status |
|---|---|---|---|---:|---:|---:|---|
| **Greenhouse** | `greenhouse.py` | Public Board API (`GET /v1/boards/{board}/jobs?content=true`) | Yes | 60m | 3 / 2 | 0.50 | Active |
| **Lever** | `lever.py` | Public Postings API (`GET /v0/postings/{slug}?mode=json`) | Yes | 60m | 2 / 2 | 0.75 | Active |
| **Ashby** | `ashby.py` | Public Job Board API (`GET /posting-api/job-board/{slug}`) | Yes | 60m | 2 / 2 | 0.75 | Active |
| **SmartRecruiters** | `smartrecruiters.py` | Public Postings API (`?country=in` + detail GET; capped at 250) | No | 60m | 2 / 2 | 1.00 | Active |
| **Oracle** | `oracle_cloud.py` | CandidateExperience REST (`*.oraclecloud.com`, `keyword=India`) | No | 120m | 2 / 1 | 1.25 | Active |
| **Workday** | `workday.py` | CXS JSON POST (`searchText='India'` + detail GET; capped at 200) | No | 240m | 1 / 1 | 2.50 | Active (throttled) |
| **Workable** | `workable.py` | V3 cursor POST + V2 detail GET (capped at 10 pages / 250 jobs) | No | 120m | 1 / 1 | 1.50 | Active |
| **iCIMS** | `registry.py` | Blocked (HTTP 405 / Cloudflare / CAPTCHA markers) | No | 1440m | 1 / 1 | 5.00 | Disabled (`skip_unsupported=true`) |

## Key Engineering Rules

- **No Identifier Fabrication:** `ConnectorRegistry` requires verified identifiers (and verified `board_host` + `board_site` coordinates for Workday and Oracle). Companies lacking verified coordinates (e.g., 26 Workday companies without captured `*.myworkdayjobs.com` site IDs, 4 Oracle vanity domains) return `UNSUPPORTED` with zero HTTP guessing.
- **Workday Host-Cluster Throttling:** Workday enforces cross-tenant IP rate limits across shared clusters (`wd1`, `wd3`, `wd5`, `wd12`, `wd102`). `extract_rate_limit_host()` in `src/intern_tracker/http/client.py` clusters `*.wdN.myworkdayjobs.com` hosts, and `DiscoveryScheduler` serializes Workday execution (`concurrency=1`, `inter_company_delay_seconds=3.0`) and places a cluster into cooldown on HTTP `429` without closing any jobs.
- **Non-Snapshot Closure Protection:** `SmartRecruiters`, `Oracle`, `Workday`, and `Workable` use server-side filters or caps (`max_pages=10`, `max_jobs=250`/`200`) and return `PARTIAL` when capped; missing jobs from these providers never trigger closure.
- **Anti-Bot / Access Blocks:** `detect_access_block()` halts immediately on HTTP `401`/`403` and CAPTCHA markers (`cf-turnstile`, `g-recaptcha`, `hcaptcha`, etc.) with `DiscoveryStatus.BLOCKED`. Never bypass anti-bot protections.
