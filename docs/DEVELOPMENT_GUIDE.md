# Development Guide (Windows Local)

## Environment Setup

- **OS & Shell:** Windows PowerShell
- **Python:** Python `>=3.12` (currently invoked via `python` on PATH; no `.venv/` directory is present in the local checkout — create `.venv` if isolating dependencies)
- **Install dependencies (if setting up a fresh environment):**
  ```powershell
  python -m pip install -e ".[dev]"
  ```
- **Configuration files:**
  - `.env` (optional, gitignored; see [.env.example](../.env.example)). If `DATABASE_URL` is unset, `get_settings()` defaults to `sqlite:///.../data/intern_tracker.db`.
  - [data/automation_config.json](../data/automation_config.json): Scheduler intervals, provider concurrency/delays/cooldowns, freshness thresholds (`0-7`/`8-30`/`31-60`/`>60`), and lifecycle policy (`dry_run: true`, `allow_auto_closure: false`). Override path with `AUTOMATION_CONFIG_PATH`.
  - [data/candidate_profile.json](../data/candidate_profile.json): Target candidate profile (2027 BE CSE, India, skills).

## Common CLI Commands

### Discovery & Scheduler (`scripts/discover_jobs.py`)
```powershell
# Inspect scheduler health, provider state, and job inventory
python scripts/discover_jobs.py --scheduler-status
python scripts/discover_jobs.py provider-health
python scripts/discover_jobs.py stats

# Evaluate lifecycle & freshness safely (read-only dry-run)
python scripts/discover_jobs.py lifecycle-dry-run

# Manual discovery (dry-run by default; add --persist only when intended)
python scripts/discover_jobs.py discover-company --company "Razorpay" --dry-run
python scripts/discover_jobs.py discover-batch --provider greenhouse --limit 5 --dry-run
python scripts/discover_jobs.py scheduler-run-once --provider all --dry-run

# Continuous scheduler controls (do NOT enable auto-closure without approval)
python scripts/discover_jobs.py scheduler-start --interval-minutes 60
python scripts/discover_jobs.py scheduler-pause
python scripts/discover_jobs.py scheduler-resume
python scripts/discover_jobs.py scheduler-stop
```

### Candidate Matching (`scripts/match_jobs.py`)
```powershell
# Strict early-career matches
python scripts/match_jobs.py --limit 0

# Relaxed matches (includes UNKNOWN experience) + freshness filters
python scripts/match_jobs.py --include-unknown-exp --limit 0
python scripts/match_jobs.py --include-unknown-exp --freshness FRESH,RECENT
python scripts/match_jobs.py --include-unknown-exp --exclude-stale --json
```

### Enrichment (`scripts/enrich_companies.py`)
```powershell
python scripts/enrich_companies.py stats
python scripts/enrich_companies.py manual-verify --input batch.json --dry-run
```

### Phase 5 Personal Feed, Tracking, Digests & Dashboard (`scripts/phase5_feed.py`)
```powershell
# Freshness-first feed (strict vs relaxed vs track split)
python scripts/phase5_feed.py feed --track INTERNSHIP_AND_NEW_GRAD --limit 25
python scripts/phase5_feed.py feed --include-unknown-exp --include-stale --limit 25

# Track application statuses & inspect pipeline
python scripts/phase5_feed.py track --job-id <UUID> --status APPLIED --notes "Submitted resume v3"
python scripts/phase5_feed.py pipeline

# Grounded delta digest & local dashboard (loopback-only by default)
python scripts/phase5_feed.py digest --since-hours 48 --write
python scripts/phase5_feed.py serve --port 8765
```

## SQLite Integrity Verification

```powershell
python -c "import sqlite3; c=sqlite3.connect('data/intern_tracker.db'); print('integrity:', c.execute('PRAGMA integrity_check').fetchall()); print('fk:', c.execute('PRAGMA foreign_key_check').fetchall())"
```
