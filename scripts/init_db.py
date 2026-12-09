"""Initialize database schema non-destructively (PostgreSQL or SQLite)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from intern_tracker.db import create_db_engine, init_database
from intern_tracker.logging_config import configure_logging


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Initialize Intern Tracker database schema.")
    parser.add_argument(
        "--database-url",
        default=None,
        help="Override DATABASE_URL (defaults to env or local SQLite).",
    )
    args = parser.parse_args(argv)
    configure_logging()
    engine = create_db_engine(args.database_url)
    summary = init_database(engine)
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
