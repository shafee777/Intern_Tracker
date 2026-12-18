"""CLI for Phase 4 deterministic candidate-to-job matching."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from intern_tracker.config import get_candidate_profile, get_settings
from intern_tracker.db import create_db_engine, create_session_factory, init_database
from intern_tracker.logging_config import configure_logging
from intern_tracker.matching import FreshnessStatus, MatchingReport, match_jobs_from_session


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="match_jobs.py",
        description="Intern Tracker - Candidate-to-Job Matching & Ranking CLI",
    )
    parser.add_argument("--database-url", default=None)
    parser.add_argument("--profile", default=None, help="Optional path to candidate_profile.json.")
    parser.add_argument("--limit", type=int, default=25, help="Max matches to display (0 = all).")
    parser.add_argument("--min-score", type=int, default=0, help="Minimum score (0-100).")
    parser.add_argument(
        "--include-unknown-exp",
        action="store_true",
        help="Include India/remote roles whose experience level is UNKNOWN (still excludes senior/lead titles).",
    )
    parser.add_argument(
        "--include-non-tech",
        action="store_true",
        help="Include non-technical roles (HR, Finance, Recruiting, Content).",
    )
    parser.add_argument(
        "--include-remote-global",
        action="store_true",
        help="Include REMOTE_GLOBAL roles in addition to India and REMOTE_INDIA.",
    )
    parser.add_argument(
        "--max-age-days",
        type=int,
        default=None,
        help="Optional maximum posting age in days (excludes older postings).",
    )
    parser.add_argument(
        "--freshness",
        default=None,
        help="Comma-separated freshness buckets to include (FRESH,RECENT,AGING,STALE,UNKNOWN).",
    )
    parser.add_argument(
        "--exclude-stale",
        action="store_true",
        help="Exclude postings classified as STALE freshness.",
    )
    parser.add_argument(
        "--exclude-evergreen",
        action="store_true",
        help="Exclude evergreen/continuous pipeline requisitions.",
    )
    parser.add_argument("--company", default=None, help="Case-insensitive company name filter.")
    parser.add_argument("--role-family", default=None, help="Case-insensitive role family filter.")
    parser.add_argument(
        "--collapse-variants",
        action="store_true",
        help="Collapse multi-city requisitions with the same normalized title per company into one primary card.",
    )
    parser.add_argument("--json", action="store_true", help="Print full JSON MatchingReport.")
    parser.add_argument("--output", default=None, help="Optional path to write JSON MatchingReport.")
    return parser


def _print_summary(report: MatchingReport) -> None:
    print(
        f"Evaluated {report.total_jobs_evaluated} active jobs | "
        f"India/Remote-India: {report.india_or_remote_jobs} | "
        f"Eligible: {report.eligible_count} "
        f"(early-career: {report.early_career_count}, likely-entry: {report.likely_entry_count}, "
        f"unknown-exp: {report.unknown_experience_count}) | "
        f"Excluded: {report.excluded_count}"
    )
    if not report.matches:
        print("No matching jobs found for the selected filters.")
        return

    print("-" * 100)
    for idx, match in enumerate(report.matches, start=1):
        skills = list(dict.fromkeys(s for items in match.matched_skills.values() for s in items))
        skill_preview = ", ".join(skills[:6])
        if len(skills) > 6:
            skill_preview += f" (+{len(skills) - 6} more)"
        loc = match.location or match.country or match.remote_eligibility
        tags: list[str] = [match.freshness_status.value]
        if match.published_age_days is not None:
            tags[0] = f"{match.freshness_status.value} {match.published_age_days:.0f}d"
        if match.is_evergreen:
            tags.append("EVERGREEN")
        if match.location_variant_count > 1:
            tags.append(f"{match.location_variant_count} locations")
        tag_str = ", ".join(tags)
        print(
            f"[{idx:02d}] {match.score:3d}/100 ({match.tier.value:6s}) | "
            f"{match.company_name} - {match.title} [{tag_str}]"
        )
        print(
            f"     role={match.role_family} | bucket={match.bucket.value} | "
            f"cat={match.employment_category.value} | emp={match.employment_type} | "
            f"exp={match.experience_level} | loc={loc}"
        )
        if skill_preview:
            print(f"     skills: {skill_preview}")
        if match.apply_url:
            print(f"     apply : {match.apply_url}")


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    configure_logging()

    settings = get_settings(args.database_url)
    profile = get_candidate_profile(args.profile)
    engine = create_db_engine(settings.database_url)
    init_database(engine)
    SessionFactory = create_session_factory(engine)

    freshness_filter: set[FreshnessStatus] | None = None
    if args.freshness:
        freshness_filter = {
            FreshnessStatus(part.strip().upper())
            for part in args.freshness.split(",")
            if part.strip()
        }

    effective_limit = None if args.limit is not None and args.limit <= 0 else args.limit
    with SessionFactory() as session:
        report = match_jobs_from_session(
            session,
            profile=profile,
            include_unknown_exp=args.include_unknown_exp,
            include_non_tech=args.include_non_tech,
            include_remote_global=args.include_remote_global,
            max_age_days=args.max_age_days,
            freshness_filter=freshness_filter,
            exclude_stale=args.exclude_stale,
            exclude_evergreen=args.exclude_evergreen,
            min_score=args.min_score,
            company_filter=args.company,
            role_family_filter=args.role_family,
            limit=effective_limit,
            collapse_variants=args.collapse_variants,
        )

    payload = report.model_dump(mode="json")
    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")

    if args.json:
        print(json.dumps(payload, indent=2, default=str))
    else:
        _print_summary(report)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
