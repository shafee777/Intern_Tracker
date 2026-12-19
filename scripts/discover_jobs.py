"""CLI for ATS job discovery, provider-aware scheduling, lifecycle evaluation, and health monitoring."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from dataclasses import asdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from intern_tracker.config import get_automation_config, get_settings
from intern_tracker.connectors import ConnectorRegistry, WorkdayConnector
from intern_tracker.db import create_db_engine, create_session_factory, init_database
from intern_tracker.logging_config import configure_logging
from intern_tracker.services import (
    DiscoveryScheduler,
    JobDiscoveryService,
    JobLifecycleService,
    request_scheduler_stop,
    set_scheduler_pause,
)

_PROVIDER_ARG_MAP: dict[str, list[str]] = {
    "greenhouse": ["Greenhouse"],
    "lever": ["Lever"],
    "ashby": ["Ashby"],
    "smartrecruiters": ["SmartRecruiters"],
    "oracle": ["Oracle"],
    "workday": ["Workday"],
    "workable": ["Workable"],
    "eightfold": ["Eightfold"],
    "keka": ["Keka"],
    "kula": ["Kula"],
    "zoho": ["Zoho Recruit"],
    "pyjamahr": ["PyjamaHR"],
    "amazon": ["Amazon"],
    "google": ["Google"],
    "deshaw": ["D. E. Shaw"],
    "apple": ["Apple"],
    "freshteam": ["Freshteam"],
    "phenom": ["Phenom"],
    "sapsf": ["SAP SuccessFactors"],
    "mynexthire": ["MyNextHire"],
    "radancy": ["Radancy"],
    "avature": ["Avature"],
    "ukg": ["UKG Pro"],
    "reczee": ["Reczee"],
    "trakstar": ["Trakstar Hire"],
    "jazzhr": ["JazzHR"],
    "brassring": ["Kenexa BrassRing"],
    "upstox": ["Upstox"],
    "goldman": ["Goldman Sachs"],
    "atlassian": ["Atlassian"],
    "jsonld": ["JSON-LD"],
    "icims": ["iCIMS"],
}


def _add_execution_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--database-url", default=None)
    parser.add_argument("--config", default=None, help="Optional path to automation_config.json.")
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
    parser.add_argument(
        "--workday-fast",
        action="store_true",
        help="Use low-request listing-only Workday search ('intern', 'graduate') without per-job detail requests.",
    )
    parser.add_argument(
        "--workday-sitemap",
        action="store_true",
        help="Use single-request Workday siteMap.xml + India-filtered JSON-LD JobPosting detail mode.",
    )
    parser.add_argument(
        "--workday-incremental",
        action="store_true",
        help="Stop Workday pagination early when an entire page matches already stored external paths.",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="discover_jobs.py",
        description="Intern Tracker — Automated ATS Job Discovery, Scheduling & Lifecycle CLI",
    )
    parser.add_argument(
        "--database-url",
        dest="root_database_url",
        default=None,
        help="Optional database URL override.",
    )
    parser.add_argument(
        "--config",
        dest="root_config",
        default=None,
        help="Optional path to automation_config.json.",
    )
    parser.add_argument(
        "--scheduler-status",
        action="store_true",
        help="Print current scheduler health, provider status, and job inventory summary.",
    )
    parser.add_argument(
        "--lifecycle-dry-run",
        action="store_true",
        help="Evaluate job freshness and proposed lifecycle transitions without modifying the database.",
    )
    sub = parser.add_subparsers(dest="command", required=False)

    p_one = sub.add_parser("discover-company", help="Discover jobs for one company by name or UUID.")
    p_one.add_argument("--company", required=True, help="Exact company name or UUID.")
    p_one.add_argument(
        "--allow-unverified",
        action="store_true",
        help="Allow discovery when enrichment_status is not VERIFIED/PARTIALLY_VERIFIED.",
    )
    _add_execution_flags(p_one)

    for cmd_name, help_text in (
        ("discover-greenhouse", "Discover jobs for verified Greenhouse companies."),
        ("discover-lever", "Discover jobs for verified Lever companies."),
        ("discover-ashby", "Discover jobs for verified Ashby companies."),
        ("discover-smartrecruiters", "Discover jobs for verified SmartRecruiters companies."),
        ("discover-oracle", "Discover jobs for verified Oracle Recruiting Cloud companies."),
        ("discover-workday", "Discover jobs for verified Workday companies."),
        ("discover-workable", "Discover jobs for verified Workable companies."),
        ("discover-eightfold", "Discover jobs for verified Eightfold companies."),
        ("discover-keka", "Discover jobs for verified Keka companies."),
        ("discover-kula", "Discover jobs for verified Kula companies."),
        ("discover-zoho", "Discover jobs for verified Zoho Recruit companies."),
        ("discover-pyjamahr", "Discover jobs for verified PyjamaHR companies."),
        ("discover-amazon", "Discover jobs for Amazon (amazon.jobs)."),
        ("discover-google", "Discover jobs for Google Careers."),
        ("discover-deshaw", "Discover jobs for D. E. Shaw India."),
        ("discover-apple", "Discover jobs for Apple India."),
        ("discover-freshteam", "Discover jobs for verified Freshteam companies."),
        ("discover-phenom", "Discover jobs for verified Phenom People portals."),
        ("discover-sapsf", "Discover jobs for verified SAP SuccessFactors RMK portals."),
        ("discover-mynexthire", "Discover jobs for verified MyNextHire portals."),
        ("discover-radancy", "Discover jobs for verified Radancy / TalentBrew portals."),
        ("discover-avature", "Discover jobs for verified Avature portals."),
        ("discover-ukg", "Discover jobs for verified UKG Pro (UltiPro) portals."),
        ("discover-reczee", "Discover jobs for verified Reczee portals."),
        ("discover-trakstar", "Discover jobs for verified Trakstar Hire portals."),
        ("discover-jazzhr", "Discover jobs for verified JazzHR portals."),
        ("discover-brassring", "Discover jobs for verified Kenexa BrassRing portals."),
        ("discover-upstox", "Discover jobs for Upstox public careers page."),
        ("discover-icims", "Report explicit UNSUPPORTED/BLOCKED status for iCIMS companies."),
    ):
        p_sub = sub.add_parser(cmd_name, help=help_text)
        p_sub.add_argument("--limit", type=int, default=None)
        _add_execution_flags(p_sub)

    p_batch = sub.add_parser(
        "discover-batch", help="Discover jobs across verified ATS providers."
    )
    p_batch.add_argument(
        "--provider",
        choices=["all", *_PROVIDER_ARG_MAP.keys()],
        default="all",
    )
    p_batch.add_argument("--limit", type=int, default=None)
    _add_execution_flags(p_batch)

    p_stats = sub.add_parser("stats", help="Display job discovery and inventory statistics.")
    p_stats.add_argument("--database-url", default=None)
    p_stats.add_argument("--config", default=None)

    p_sched_status = sub.add_parser(
        "scheduler-status", help="Display scheduler health, recent batch runs, and provider metrics."
    )
    p_sched_status.add_argument("--database-url", default=None)
    p_sched_status.add_argument("--config", default=None)

    p_prov_health = sub.add_parser(
        "provider-health", help="Display per-provider scheduling intervals, cooldowns, and error rates."
    )
    p_prov_health.add_argument("--database-url", default=None)
    p_prov_health.add_argument("--config", default=None)

    p_run_once = sub.add_parser(
        "scheduler-run-once",
        help="Execute one provider-aware scheduled discovery cycle using the shared discovery service.",
    )
    p_run_once.add_argument(
        "--provider",
        choices=["all", *_PROVIDER_ARG_MAP.keys()],
        default="all",
    )
    p_run_once.add_argument("--limit", type=int, default=None)
    p_run_once.add_argument(
        "--force",
        action="store_true",
        help="Ignore provider interval/cooldown timers for this manual run.",
    )
    p_run_once.add_argument(
        "--enable-auto-closure",
        action="store_true",
        help="Allow automatic closure transitions on complete snapshot runs (default: dry-run only).",
    )
    _add_execution_flags(p_run_once)

    p_start = sub.add_parser(
        "scheduler-start",
        help="Start the continuous restart-safe discovery scheduler loop.",
    )
    p_start.add_argument("--database-url", default=None)
    p_start.add_argument("--config", default=None)
    p_start.add_argument("--interval-minutes", type=int, default=None)
    p_start.add_argument("--max-cycles", type=int, default=None)
    p_start.add_argument(
        "--provider",
        choices=["all", *_PROVIDER_ARG_MAP.keys()],
        default="all",
    )
    p_start.add_argument("--dry-run", action="store_true")
    p_start.add_argument("--enable-auto-closure", action="store_true")

    p_stop = sub.add_parser("scheduler-stop", help="Request graceful shutdown of a running scheduler.")
    p_stop.add_argument("--database-url", default=None)
    p_stop.add_argument("--config", default=None)

    p_pause = sub.add_parser("scheduler-pause", help="Pause scheduled discovery cycles.")
    p_pause.add_argument("--database-url", default=None)
    p_pause.add_argument("--config", default=None)

    p_resume = sub.add_parser("scheduler-resume", help="Resume paused discovery cycles.")
    p_resume.add_argument("--database-url", default=None)
    p_resume.add_argument("--config", default=None)

    p_lc_dry = sub.add_parser(
        "lifecycle-dry-run",
        help="Evaluate job freshness & proposed lifecycle states across active jobs without modifying DB.",
    )
    p_lc_dry.add_argument("--database-url", default=None)
    p_lc_dry.add_argument("--config", default=None)

    p_lc_apply = sub.add_parser(
        "lifecycle-apply",
        help="Apply freshness-driven OPEN/AGING/STALE lifecycle state updates (never closes jobs).",
    )
    p_lc_apply.add_argument("--database-url", default=None)
    p_lc_apply.add_argument("--config", default=None)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    configure_logging()

    db_url = getattr(args, "database_url", None) or args.root_database_url
    cfg_path = getattr(args, "config", None) or args.root_config

    if not args.command and not args.scheduler_status and not args.lifecycle_dry_run:
        parser.print_help()
        return 2

    settings = get_settings(db_url)
    automation_cfg = get_automation_config(cfg_path)
    engine = create_db_engine(settings.database_url)
    init_database(engine)
    SessionFactory = create_session_factory(engine)
    registry: ConnectorRegistry | None = None
    if getattr(args, "workday_fast", False) or getattr(args, "workday_sitemap", False) or getattr(args, "workday_incremental", False):
        known_wd_paths: set[str] = set()
        if getattr(args, "workday_incremental", False) or getattr(args, "workday_sitemap", False):
            from sqlalchemy import select
            from intern_tracker.db.models import Job
            with SessionFactory() as _s:
                for (meta,) in _s.execute(select(Job.extraction_metadata).where(Job.source_provider == "Workday")).all():
                    if isinstance(meta, dict) and isinstance(meta.get("external_path"), str):
                        known_wd_paths.add(meta["external_path"])
        custom_wd = WorkdayConnector(
            max_pages=settings.connector_max_pages,
            max_jobs=min(settings.connector_max_jobs_per_company, 200),
            fetch_details=not getattr(args, "workday_fast", False),
            search_texts=("intern", "graduate") if getattr(args, "workday_fast", False) else None,
            known_paths=known_wd_paths,
            incremental=getattr(args, "workday_incremental", False),
            use_sitemap=getattr(args, "workday_sitemap", False),
        )
        registry = ConnectorRegistry(settings=settings, workday_connector=custom_wd)
    svc = JobDiscoveryService(
        SessionFactory,
        settings=settings,
        automation_config=automation_cfg,
        registry=registry,
    )
    scheduler = DiscoveryScheduler(
        SessionFactory,
        settings=settings,
        automation_config=automation_cfg,
        registry=registry,
    )

    if args.scheduler_status or args.command == "scheduler-status":
        print(json.dumps(scheduler.get_status(), indent=2, default=str))
        return 0

    if args.command == "provider-health":
        status_payload = scheduler.get_status()
        print(
            json.dumps(
                {
                    "generated_at": status_payload["generated_at"],
                    "providers": status_payload["providers"],
                    "company_latest_run_statuses": status_payload["company_latest_run_statuses"],
                },
                indent=2,
                default=str,
            )
        )
        return 0

    if args.lifecycle_dry_run or args.command == "lifecycle-dry-run":
        with SessionFactory() as session:
            summary = JobLifecycleService(config=automation_cfg).evaluate_database_lifecycle(
                session, dry_run=True
            )
        print(json.dumps(asdict(summary), indent=2, default=str))
        return 0

    if args.command == "lifecycle-apply":
        with SessionFactory() as session:
            summary = JobLifecycleService(config=automation_cfg).evaluate_database_lifecycle(
                session, dry_run=False
            )
            session.commit()
        print(json.dumps(asdict(summary), indent=2, default=str))
        return 0

    if args.command == "scheduler-pause":
        with SessionFactory() as session:
            res = set_scheduler_pause(
                session,
                True,
                default_interval_minutes=automation_cfg.scheduler.default_interval_minutes,
            )
            session.commit()
        print(json.dumps(res, indent=2))
        return 0

    if args.command == "scheduler-resume":
        with SessionFactory() as session:
            res = set_scheduler_pause(
                session,
                False,
                default_interval_minutes=automation_cfg.scheduler.default_interval_minutes,
            )
            session.commit()
        print(json.dumps(res, indent=2))
        return 0

    if args.command == "scheduler-stop":
        with SessionFactory() as session:
            res = request_scheduler_stop(
                session,
                default_interval_minutes=automation_cfg.scheduler.default_interval_minutes,
            )
            session.commit()
        print(json.dumps(res, indent=2))
        return 0

    if args.command == "scheduler-run-once":
        dry_run = True if args.dry_run or not args.persist else False
        persist = bool(args.persist and not args.dry_run)
        providers = _PROVIDER_ARG_MAP.get(args.provider)
        lifecycle_dry_run = not args.enable_auto_closure
        if args.enable_auto_closure and not automation_cfg.lifecycle.allow_auto_closure:
            automation_cfg = automation_cfg.model_copy(
                update={
                    "lifecycle": automation_cfg.lifecycle.model_copy(
                        update={"allow_auto_closure": True, "dry_run": False}
                    )
                }
            )
            scheduler = DiscoveryScheduler(
                SessionFactory, settings=settings, automation_config=automation_cfg
            )
        rep = asyncio.run(
            scheduler.run_once(
                trigger_type="manual",
                providers=providers,
                limit=args.limit,
                force=args.force,
                dry_run=dry_run,
                persist=persist,
                lifecycle_dry_run=lifecycle_dry_run,
            )
        )
        print(rep.model_dump_json(indent=2))
        return 0

    if args.command == "scheduler-start":
        providers = _PROVIDER_ARG_MAP.get(args.provider)
        lifecycle_dry_run = not args.enable_auto_closure
        if args.enable_auto_closure and not automation_cfg.lifecycle.allow_auto_closure:
            automation_cfg = automation_cfg.model_copy(
                update={
                    "lifecycle": automation_cfg.lifecycle.model_copy(
                        update={"allow_auto_closure": True, "dry_run": False}
                    )
                }
            )
            scheduler = DiscoveryScheduler(
                SessionFactory, settings=settings, automation_config=automation_cfg
            )
        reports = asyncio.run(
            scheduler.start(
                interval_minutes=args.interval_minutes,
                max_cycles=args.max_cycles,
                providers=providers,
                dry_run=args.dry_run,
                lifecycle_dry_run=lifecycle_dry_run,
                install_signal_handlers=True,
            )
        )
        print(
            json.dumps(
                {"cycles_completed": len(reports), "reports": [r.model_dump(mode="json") for r in reports]},
                indent=2,
                default=str,
            )
        )
        return 0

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
        "discover-eightfold": ["Eightfold"],
        "discover-keka": ["Keka"],
        "discover-kula": ["Kula"],
        "discover-zoho": ["Zoho Recruit"],
        "discover-pyjamahr": ["PyjamaHR"],
        "discover-amazon": ["Amazon"],
        "discover-google": ["Google"],
        "discover-deshaw": ["D. E. Shaw"],
        "discover-apple": ["Apple"],
        "discover-freshteam": ["Freshteam"],
        "discover-phenom": ["Phenom"],
        "discover-sapsf": ["SAP SuccessFactors"],
        "discover-mynexthire": ["MyNextHire"],
        "discover-radancy": ["Radancy"],
        "discover-avature": ["Avature"],
        "discover-ukg": ["UKG Pro"],
        "discover-reczee": ["Reczee"],
        "discover-trakstar": ["Trakstar Hire"],
        "discover-jazzhr": ["JazzHR"],
        "discover-brassring": ["Kenexa BrassRing"],
        "discover-upstox": ["Upstox"],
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
        providers = _PROVIDER_ARG_MAP.get(args.provider)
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
