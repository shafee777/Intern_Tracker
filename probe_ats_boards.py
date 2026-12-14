#!/usr/bin/env python
"""
apply_probe_batch.py - apply the verified ATS batch and pull jobs, using your existing CLIs.

Put it in scripts/ and run from the repo root:

    python scripts\\apply_probe_batch.py                 # dry-run only (safe default)
    python scripts\\apply_probe_batch.py --persist       # backup -> manual-verify -> discover -> before/after

Steps with --persist:
  1. Drop excluded companies (default: Pine Labs) from data/ats_probe_batch.json
  2. manual-verify --dry-run (always runs first)
  3. Timestamped DB backup into data/backups/
  4. manual-verify --persist
  5. discover_jobs.py discover-batch --provider <greenhouse|all> --persist
  6. Print before/after company and job counts straight from SQLite

It stops at the first failing step, so nothing later runs on a bad state.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime
from pathlib import Path

PY = sys.executable
ENRICH = "scripts/enrich_companies.py"
DISCOVER = "scripts/discover_jobs.py"


def counts(db: Path) -> dict:
    con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    try:
        status = dict(con.execute("SELECT enrichment_status, COUNT(*) FROM company_enrichments GROUP BY 1"))
        jobs = con.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
        india = con.execute("SELECT COUNT(*) FROM jobs WHERE country = 'India'").fetchone()[0]
    finally:
        con.close()
    return {"status": status, "jobs": jobs, "india": india}


def show(label: str, c: dict) -> None:
    st = ", ".join(f"{k}={v}" for k, v in sorted(c["status"].items()))
    print(f"{label:<7} {st} | jobs={c['jobs']} | india_jobs={c['india']}")


def run(*cmd: str) -> None:
    print("\n$ " + " ".join(cmd), flush=True)
    if subprocess.run(cmd).returncode != 0:
        sys.exit(f"STOPPED: command failed: {' '.join(cmd)}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--batch", default="data/ats_probe_batch.json")
    ap.add_argument("--db", default="data/intern_tracker.db")
    ap.add_argument("--exclude", nargs="*", default=["Pine Labs"], help="company names to drop from the batch")
    ap.add_argument("--persist", action="store_true", help="actually write (default is dry-run only)")
    ap.add_argument("--skip-discovery", action="store_true")
    args = ap.parse_args()

    db, batch_path = Path(args.db), Path(args.batch)
    if not db.exists() or not batch_path.exists():
        sys.exit(f"Missing file: {db if not db.exists() else batch_path}")

    batch = json.loads(batch_path.read_text(encoding="utf-8"))
    excl = {n.lower() for n in args.exclude}
    keep = [e for e in batch if e["company_name"].lower() not in excl]
    dropped = [e["company_name"] for e in batch if e["company_name"].lower() in excl]
    print(f"Batch: {len(batch)} entries -> keeping {len(keep)}, dropped {dropped or 'none'}")

    filtered = batch_path.with_name("ats_probe_batch_filtered.json")
    filtered.write_text(json.dumps(keep, indent=2, ensure_ascii=False), encoding="utf-8")

    before = counts(db)
    show("before", before)

    run(PY, ENRICH, "manual-verify", "--input", str(filtered), "--dry-run")
    if not args.persist:
        print("\nDry run only. Re-run with --persist to apply.")
        return

    backup_dir = db.parent / "backups"
    backup_dir.mkdir(exist_ok=True)
    backup = backup_dir / f"{db.stem}_{datetime.now():%Y%m%d_%H%M%S}_pre_probe.db"
    shutil.copy2(db, backup)
    print(f"\nBackup: {backup}")

    run(PY, ENRICH, "manual-verify", "--input", str(filtered), "--persist")

    if not args.skip_discovery:
        providers = {e["ats_provider"].lower() for e in keep}
        provider = next(iter(providers)) if len(providers) == 1 else "all"
        run(PY, DISCOVER, "discover-batch", "--provider", provider, "--persist")

    after = counts(db)
    print()
    show("before", before)
    show("after", after)
    print(f"delta   jobs=+{after['jobs'] - before['jobs']} | india_jobs=+{after['india'] - before['india']}")


if __name__ == "__main__":
    main()