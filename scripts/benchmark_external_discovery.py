"""Isolated CLI for Checkpoint 4.5 Read-Only 50-Company Benchmark (openroles vs strata-harvest)."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BENCHMARK_SRC = PROJECT_ROOT / "src"
if str(BENCHMARK_SRC) not in sys.path:
    sys.path.insert(0, str(BENCHMARK_SRC))

from benchmark.config import (  # noqa: E402
    DEFAULT_DB_PATH,
    DEFAULT_DRYRUN_REPORT_PATH,
    DEFAULT_MANIFEST_PATH,
    DEFAULT_MANIFEST_REVIEW_PATH,
    MAX_COMPANY_TIMEOUT_SECONDS,
    REPORTS_DIR,
)
from benchmark.manifest import build_benchmark_manifest, load_manifest, save_manifest  # noqa: E402
from benchmark.openroles_adapter import inspect_openroles_library  # noqa: E402
from benchmark.report_writer import write_benchmark_reports  # noqa: E402
from benchmark.strata_harvest_adapter import inspect_strata_harvest_library  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="benchmark_external_discovery.py",
        description="Checkpoint 4.5 — Read-Only 50-Company Benchmark (openroles vs strata-harvest)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser(
        "inspect-libraries",
        help="Inspect installed openroles and strata-harvest versions, APIs, and safety flags.",
    )

    p_man = sub.add_parser(
        "create-manifest",
        help="Generate deterministic 50-company benchmark manifest (read-only).",
    )
    p_man.add_argument("--limit", type=int, default=50)
    p_man.add_argument("--db-path", type=Path, default=DEFAULT_DB_PATH)
    p_man.add_argument("--dry-run-report", type=Path, default=DEFAULT_DRYRUN_REPORT_PATH)
    p_man.add_argument("--output", type=Path, default=DEFAULT_MANIFEST_PATH)
    p_man.add_argument("--review-output", type=Path, default=DEFAULT_MANIFEST_REVIEW_PATH)

    p_run = sub.add_parser(
        "run",
        help="Execute read-only HTTP benchmark across the fixed manifest.",
    )
    p_run.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST_PATH)
    p_run.add_argument("--db-path", type=Path, default=DEFAULT_DB_PATH)
    p_run.add_argument("--output-dir", type=Path, default=REPORTS_DIR)
    p_run.add_argument("--timeout", type=float, default=MAX_COMPANY_TIMEOUT_SECONDS)
    p_run.add_argument("--timestamp", default=None)

    p_rep = sub.add_parser(
        "report",
        help="Regenerate TXT, CSV, and recommendation reports offline from saved benchmark JSON.",
    )
    p_rep.add_argument("--input", type=Path, required=True)
    p_rep.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST_PATH)
    p_rep.add_argument("--output-dir", type=Path, default=REPORTS_DIR)
    p_rep.add_argument("--timestamp", default=None)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "inspect-libraries":
        info = {
            "python_version": sys.version.split()[0],
            "openroles": inspect_openroles_library(),
            "strata_harvest": inspect_strata_harvest_library(),
        }
        print(json.dumps(info, indent=2))
        return 0

    if args.command == "create-manifest":
        manifest = build_benchmark_manifest(
            db_path=args.db_path,
            dry_run_report_path=args.dry_run_report,
            limit=args.limit,
        )
        out_path = save_manifest(
            manifest,
            output_path=args.output,
            review_path=args.review_output,
        )
        print(
            json.dumps(
                {
                    "manifest_path": str(out_path),
                    "review_path": str(args.review_output),
                    "total_companies": manifest.total_companies,
                    "status_quotas": manifest.status_quotas,
                    "verified_careers_urls": sum(
                        1 for c in manifest.companies if c.careers_url_verified
                    ),
                    "homepage_fallbacks": sum(
                        1
                        for c in manifest.companies
                        if c.target_url_origin == "company_website_fallback"
                    ),
                },
                indent=2,
            )
        )
        return 0

    if args.command == "run":
        from benchmark.benchmark_runner import execute_benchmark

        manifest = load_manifest(args.manifest)
        payload = asyncio.run(
            execute_benchmark(
                manifest,
                db_path=args.db_path,
                timeout_seconds=args.timeout,
            )
        )
        paths = write_benchmark_reports(
            payload,
            manifest=manifest,
            output_dir=args.output_dir,
            timestamp=args.timestamp,
            write_json=True,
        )
        print(
            json.dumps(
                {
                    "benchmark_id": payload["benchmark_id"],
                    "database_unchanged": payload["database_integrity_verification"]["unchanged"],
                    "outputs": paths,
                    "metrics_summary": {
                        k: {
                            "companies_with_valid_job": v["job_extraction"][
                                "companies_with_at_least_one_valid_job"
                            ],
                            "valid_jobs": v["job_extraction"]["valid_job_count"],
                            "internships": v["relevance"]["internship_count"],
                            "india_jobs": v["relevance"]["india_relevant_jobs"],
                        }
                        for k, v in payload["metrics"].items()
                    },
                },
                indent=2,
            )
        )
        return 0

    if args.command == "report":
        payload = json.loads(args.input.read_text(encoding="utf-8"))
        manifest = load_manifest(args.manifest) if args.manifest.exists() else None
        paths = write_benchmark_reports(
            payload,
            manifest=manifest,
            output_dir=args.output_dir,
            timestamp=args.timestamp,
            write_json=False,
        )
        print(json.dumps({"regenerated_from": str(args.input), "outputs": paths}, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
