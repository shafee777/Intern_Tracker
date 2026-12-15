"""CLI for Phase 3 Checkpoint 4: Public ATS job discovery (Greenhouse + Lever)."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from intern_tracker.config import get_settings
from intern_tracker.db import create_db_engine, create_session_factory, init_database
from intern_tracker.logging_config import configure_logging
from intern_tracker.services import JobDiscoveryService


def _add_execution_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--database-url", default=None)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run connectors and normalization without writing discovery runs or jobs.",
    )
    parser.add_argument(
        "--persist",
        action="store_true",
        help="Opt-in flag to persist JobDiscoveryRun and Job records (disabled when --dry-run is set).",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="discover_jobs.py",
        description="Intern Tracker — Public ATS Job Discovery CLI (Greenhouse + Lever)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_one = sub.add_parser("discover-company", help="Discover jobs for one company by name or UUID.")
    p_one.add_argument("--company", required=True, help="Exact company name or UUID.")
    p_one.add_argument(
        "--allow-unverified",
        action="store_true",
        help="Allow discovery when enrichment_status is not VERIFIED/PARTIALLY_VERIFIED.",
    )
    _add_execution_flags(p_one)

    p_gh = sub.add_parser(
        "discover-greenhouse", help="Discover jobs for verified Greenhouse companies."
    )
    p_gh.add_argument("--limit", type=int, default=None)
    _add_execution_flags(p_gh)

    p_lv = sub.add_parser("discover-lever", help="Discover jobs for verified Lever companies.")
    p_lv.add_argument("--limit", type=int, default=None)
    _add_execution_flags(p_lv)

    for cmd_name, help_text in (
        ("discover-ashby", "Discover jobs for verified Ashby companies."),
        ("discover-smartrecruiters", "Discover jobs for verified SmartRecruiters companies."),
        ("discover-oracle", "Discover jobs for verified Oracle Recruiting Cloud companies."),
        ("discover-workday", "Discover jobs for verified Workday companies."),
        ("discover-workable", "Discover jobs for verified Workable companies."),
        ("discover-icims", "Report explicit BLOCKED status for iCIMS companies."),
    ):
        p_sub = sub.add_parser(cmd_name, help=help_text)
        p_sub.add_argument("--limit", type=int, default=None)
        _add_execution_flags(p_sub)

    p_batch = sub.add_parser(
        "discover-batch", help="Discover jobs across verified ATS providers."
    )
    p_batch.add_argument(
        "--provider",
        choices=[
            "all",
            "greenhouse",
            "lever",
            "ashby",
            "smartrecruiters",
            "oracle",
            "workday",
            "workable",
            "icims",
        ],
        default="all",
    )
    p_batch.add_argument("--limit", type=int, default=None)
    _add_execution_flags(p_batch)

    p_stats = sub.add_parser("stats", help="Display job discovery and inventory statistics.")
    p_stats.add_argument("--database-url", default=None)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    configure_logging()

    settings = get_settings(args.database_url)
    engine = create_db_engine(settings.database_url)
    init_database(engine)
    SessionFactory = create_session_factory(engine)
    svc = JobDiscoveryService(SessionFactory, settings=settings)

    if args.command == "stats":
        print(json.dumps(svc.get_stats(), indent=2, default=str))
        return 0

    dry_run = True if args.dry_run or not args.persist else False
    persist = bool(args.persist and not args.dry_run)

    if args.command == "discover-company":
        res = asyncio.run(
            svc.discover_company(
                args.company,
                dry_run=dry_run,
                persist=persist,
                require_verified=not args.allow_unverified,
            )
        )
        print(res.model_dump_json(indent=2))
        return 0

    provider_cmd_map = {
        "discover-greenhouse": ["Greenhouse"],
        "discover-lever": ["Lever"],
        "discover-ashby": ["Ashby"],
        "discover-smartrecruiters": ["SmartRecruiters"],
        "discover-oracle": ["Oracle"],
        "discover-workday": ["Workday"],
        "discover-workable": ["Workable"],
        "discover-icims": ["iCIMS"],
    }
    if args.command in provider_cmd_map:
        rep = asyncio.run(
            svc.discover_batch(
                providers=provider_cmd_map[args.command],
                limit=args.limit,
                dry_run=dry_run,
                persist=persist,
            )
        )
        print(rep.model_dump_json(indent=2))
        return 0

    if args.command == "discover-batch":
        provider_arg_map = {
            "greenhouse": ["Greenhouse"],
            "lever": ["Lever"],
            "ashby": ["Ashby"],
            "smartrecruiters": ["SmartRecruiters"],
            "oracle": ["Oracle"],
            "workday": ["Workday"],
            "workable": ["Workable"],
            "icims": ["iCIMS"],
        }
        providers = provider_arg_map.get(args.provider)
        rep = asyncio.run(
            svc.discover_batch(
                providers=providers,
                limit=args.limit,
                dry_run=dry_run,
                persist=persist,
            )
        )
        print(rep.model_dump_json(indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
