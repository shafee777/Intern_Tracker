"""Configuration and read-only SQLite integrity verification for Checkpoint 4.5 benchmark."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DATA_DIR = PROJECT_ROOT / "data"
REPORTS_DIR = PROJECT_ROOT / "reports"
DEFAULT_DB_PATH = DATA_DIR / "intern_tracker.db"
DEFAULT_MANIFEST_PATH = REPORTS_DIR / "benchmark_50_company_manifest.json"
DEFAULT_MANIFEST_REVIEW_PATH = REPORTS_DIR / "benchmark_50_company_manifest_review.txt"
DEFAULT_DRYRUN_REPORT_PATH = REPORTS_DIR / "company_validation_full_20261210_100739.json"

MAX_COMPANY_TIMEOUT_SECONDS = 30.0
MAX_LISTING_PAGES = 3
MAX_CONCURRENT_PER_DOMAIN = 2
MAX_MANUAL_SAMPLE_JOBS = 5
BENCHMARK_USER_AGENT = (
    "InternTrackerBenchmark/0.1 (+read-only-research; respects-robots-and-rate-limits)"
)

TARGET_SAMPLE_QUOTAS: dict[str, int] = {
    "PARTIALLY_VERIFIED": 15,
    "NEEDS_MANUAL_REVIEW": 20,
    "FAILED": 8,
    "VERIFIED": 7,
}


@dataclass(frozen=True)
class DatabaseIntegritySnapshot:
    """Read-only snapshot of database row counts and status distributions."""

    db_path: str
    company_count: int
    job_count: int
    enrichment_evidence_count: int
    enrichment_audit_log_count: int
    company_verification_status_distribution: dict[str, int]
    job_status_distribution: dict[str, int]

    def to_dict(self) -> dict[str, Any]:
        return {
            "db_path": self.db_path,
            "company_count": self.company_count,
            "job_count": self.job_count,
            "enrichment_evidence_count": self.enrichment_evidence_count,
            "enrichment_audit_log_count": self.enrichment_audit_log_count,
            "company_verification_status_distribution": dict(
                self.company_verification_status_distribution
            ),
            "job_status_distribution": dict(self.job_status_distribution),
        }


class DatabaseMutationError(RuntimeError):
    """Raised immediately if any unexpected database mutation is detected."""


def open_readonly_sqlite(db_path: Path = DEFAULT_DB_PATH) -> sqlite3.Connection:
    """Open an existing SQLite database strictly in read-only URI mode."""
    resolved = db_path.resolve()
    if not resolved.exists():
        raise FileNotFoundError(f"SQLite database not found: {resolved}")
    return sqlite3.connect(f"file:{resolved.as_posix()}?mode=ro", uri=True)


def capture_db_integrity_snapshot(db_path: Path = DEFAULT_DB_PATH) -> DatabaseIntegritySnapshot:
    """Capture row counts and status distributions without modifying the database."""
    conn = open_readonly_sqlite(db_path)
    try:
        company_count = int(conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0])
        job_count = int(conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0])
        evidence_count = int(
            conn.execute("SELECT COUNT(*) FROM enrichment_field_evidence").fetchone()[0]
        )
        audit_count = int(
            conn.execute("SELECT COUNT(*) FROM enrichment_audit_logs").fetchone()[0]
        )
        company_status_rows = conn.execute(
            "SELECT COALESCE(ce.enrichment_status, 'PENDING') AS st, COUNT(*) "
            "FROM companies c LEFT JOIN company_enrichments ce ON c.company_id = ce.company_id "
            "GROUP BY st ORDER BY st"
        ).fetchall()
        job_status_rows = conn.execute(
            "SELECT status, COUNT(*) FROM jobs GROUP BY status ORDER BY status"
        ).fetchall()
        return DatabaseIntegritySnapshot(
            db_path=str(db_path.resolve()),
            company_count=company_count,
            job_count=job_count,
            enrichment_evidence_count=evidence_count,
            enrichment_audit_log_count=audit_count,
            company_verification_status_distribution={str(k): int(v) for k, v in company_status_rows},
            job_status_distribution={str(k): int(v) for k, v in job_status_rows},
        )
    finally:
        conn.close()


def verify_db_integrity(
    before: DatabaseIntegritySnapshot,
    after: DatabaseIntegritySnapshot,
) -> dict[str, Any]:
    """Compare before/after DB snapshots; raise DatabaseMutationError on any mismatch."""
    before_d = before.to_dict()
    after_d = after.to_dict()
    diffs: dict[str, Any] = {}
    for key in (
        "company_count",
        "job_count",
        "enrichment_evidence_count",
        "enrichment_audit_log_count",
        "company_verification_status_distribution",
        "job_status_distribution",
    ):
        if before_d[key] != after_d[key]:
            diffs[key] = {"before": before_d[key], "after": after_d[key]}

    if diffs:
        raise DatabaseMutationError(
            f"Read-only benchmark halted: database mutation detected: {diffs}"
        )

    return {
        "unchanged": True,
        "before": before_d,
        "after": after_d,
        "diffs": {},
    }
