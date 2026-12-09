"""Idempotent seed loader for the 241 normalized records in data/companies.json."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from intern_tracker.config import DATA_DIR
from intern_tracker.db import create_db_engine, create_session_factory, init_database
from intern_tracker.logging_config import configure_logging
from intern_tracker.services.seed_loader import load_companies_from_json


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Seed normalized companies into the database.")
    parser.add_argument("--database-url", default=None, help="Override DATABASE_URL.")
    parser.add_argument(
        "--json-path",
        type=Path,
        default=DATA_DIR / "companies.json",
        help="Path to normalized companies.json.",
    )
    parser.add_argument(
        "--mode",
        choices=["insert-only", "safe-upsert"],
        default="insert-only",
        help="Seed mode: insert-only (default) or safe-upsert.",
    )
    args = parser.parse_args(argv)
    configure_logging()
    engine = create_db_engine(args.database_url)
    init_database(engine)
    SessionFactory = create_session_factory(engine)
    with SessionFactory() as session:
        summary = load_companies_from_json(session, json_path=args.json_path, mode=args.mode)
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
