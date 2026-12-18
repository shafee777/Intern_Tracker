"""CLI for Phase 5 personal feed, application tracking, delta digests, and local web UI."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from intern_tracker.config import get_candidate_profile, get_settings
from intern_tracker.db import create_db_engine, create_session_factory, init_database
from intern_tracker.logging_config import configure_logging
from intern_tracker.services import (
    APPLICATION_STATUSES,
    DigestService,
    FeedFilter,
    FeedTrack,
    JobApplicationService,
    PersonalFeedService,
)
from intern_tracker.web import run_web_server


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="phase5_feed.py",
        description="Intern Tracker — Phase 5 Personal Feed, Delta Digest & Application Tracker CLI",
    )
    parser.add_argument("--database-url", default=None)
    parser.add_argument("--profile", default=None, help="Optional path to candidate_profile.json.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_feed = sub.add_parser("feed", help="Display freshness-first ranked personal job feed.")
    p_feed.add_argument(
        "--track",
        choices=[t.value for t in FeedTrack],
        default=FeedTrack.ALL.value,
    )
    p_feed.add_argument("--include-unknown-exp", action="store_true")
    p_feed.add_argument("--include-stale", action="store_true")
    p_feed.add_argument("--no-collapse-variants", action="store_true")
    p_feed.add_argument("--show-tracked", action="store_true")
    p_feed.add_argument("--min-score", type=int, default=0)
    p_feed.add_argument("--company", default=None)
    p_feed.add_argument("--role-family", default=None)
    p_feed.add_argument("--limit", type=int, default=25)
    p_feed.add_argument("--json", action="store_true")

    p_track = sub.add_parser("track", help="Create or update application status for a job_id.")
    p_track.add_argument("--job-id", required=True)
    p_track.add_argument("--status", required=True, choices=list(APPLICATION_STATUSES))
    p_track.add_argument("--notes", default=None)
    p_track.add_argument("--url", default=None)
    p_track.add_argument("--resume", default=None)

    p_untrack = sub.add_parser("untrack", help="Remove tracking record for a job_id.")
    p_untrack.add_argument("--job-id", required=True)

    p_pipe = sub.add_parser("pipeline", help="Show tracked jobs across your application pipeline.")
    p_pipe.add_argument("--status", default=None, help="Optional comma-separated statuses.")
    p_pipe.add_argument("--limit", type=int, default=50)
    p_pipe.add_argument("--json", action="store_true")

    p_digest = sub.add_parser("digest", help="Generate a grounded daily/batch delta digest.")
    p_digest.add_argument("--since-hours", type=int, default=24)
    p_digest.add_argument("--include-unknown-exp", action="store_true")
    p_digest.add_argument("--min-score", type=int, default=50)
    p_digest.add_argument("--write", action="store_true", help="Write Markdown + JSON into reports/.")
    p_digest.add_argument("--output-dir", default="reports")
    p_digest.add_argument("--json", action="store_true")

    p_serve = sub.add_parser("serve", help="Start the local Phase 5 Web Dashboard & JSON API.")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8765)
    p_serve.add_argument(
        "--allow-public-bind",
        action="store_true",
        help="Explicitly allow binding a non-loopback address (disabled by default for security).",
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    configure_logging()

    settings = get_settings(args.database_url)
    profile = get_candidate_profile(args.profile)
    engine = create_db_engine(settings.database_url)
    init_database(engine)
    SessionFactory = create_session_factory(engine)

    app_svc = JobApplicationService()
    feed_svc = PersonalFeedService(app_svc)
    digest_svc = DigestService(feed_svc, app_svc)

    if args.command == "serve":
        run_web_server(
            SessionFactory,
            host=args.host,
            port=args.port,
            profile=profile,
            allow_public_bind=args.allow_public_bind,
        )
        return 0

    with SessionFactory() as session:
        if args.command == "feed":
            flt = FeedFilter(
                track=FeedTrack(args.track),
                include_unknown_exp=args.include_unknown_exp,
                include_stale=args.include_stale,
                collapse_variants=not args.no_collapse_variants,
                hide_tracked=not args.show_tracked,
                min_score=args.min_score,
                company=args.company,
                role_family=args.role_family,
                limit=None if args.limit <= 0 else args.limit,
            )
            resp = feed_svc.get_feed(session, profile=profile, feed_filter=flt)
            if args.json:
                print(resp.model_dump_json(indent=2))
                return 0
            print(
                f"Feed: {resp.total_matching_items} visible "
                f"(FRESH={resp.freshness_counts.get('FRESH', 0)}, "
                f"RECENT={resp.freshness_counts.get('RECENT', 0)}, "
                f"AGING={resp.freshness_counts.get('AGING', 0)}, "
                f"STALE={resp.freshness_counts.get('STALE', 0)}) | "
                f"hidden_tracked={resp.hidden_tracked_count}"
            )
            for idx, m in enumerate(resp.items, start=1):
                age = f" {m.published_age_days:.0f}d" if m.published_age_days is not None else ""
                st = f" [{m.application_status}]" if m.application_status else ""
                cities = f" ({m.location_variant_count} cities)" if m.location_variant_count > 1 else ""
                print(
                    f"[{idx:02d}] [{m.freshness_status.value}{age}] {m.score:3d}/100 ({m.tier.value:6s}){st} | "
                    f"{m.company_name} - {m.title}{cities}"
                )
                print(f"     id={m.job_id} | {m.employment_category.value} | {m.apply_url}")
            return 0

        if args.command == "track":
            rec = app_svc.upsert_status(
                session,
                args.job_id,
                status=args.status,
                notes=args.notes,
                applied_url=args.url,
                resume_version=args.resume,
            )
            session.commit()
            print(rec.model_dump_json(indent=2))
            return 0

        if args.command == "untrack":
            removed = app_svc.remove_tracking(session, args.job_id)
            session.commit()
            print(json.dumps({"job_id": args.job_id, "removed": removed}, indent=2))
            return 0

        if args.command == "pipeline":
            statuses = (
                [s.strip() for s in args.status.split(",") if s.strip()]
                if args.status
                else None
            )
            summary = app_svc.get_pipeline_summary(session)
            items = app_svc.list_tracked(session, statuses=statuses, limit=args.limit)
            if args.json:
                print(
                    json.dumps(
                        {
                            "summary": summary.model_dump(mode="json"),
                            "items": [i.model_dump(mode="json") for i in items],
                        },
                        indent=2,
                    )
                )
                return 0
            print(f"Pipeline total={summary.total_tracked} | {summary.counts}")
            for i in items:
                print(
                    f"- [{i.application.status}] {i.company_name} - {i.title} "
                    f"(id={i.application.job_id})"
                )
            return 0

        if args.command == "digest":
            rep = digest_svc.build_digest(
                session,
                since_hours=args.since_hours,
                include_unknown_exp=args.include_unknown_exp,
                min_score=args.min_score,
                profile=profile,
            )
            if args.write:
                dated_md, latest_md, latest_json = digest_svc.write_digest_files(
                    rep, output_dir=Path(args.output_dir)
                )
                print(f"Wrote digest: {dated_md}, {latest_md}, {latest_json}")
            if args.json:
                print(rep.model_dump_json(indent=2))
            else:
                print(digest_svc.render_markdown(rep))
            return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
