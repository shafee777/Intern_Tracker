"""CLI integration tests against isolated SQLite database."""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scripts.enrich_companies import main as cli_main


def test_cli_init_seed_stats_and_report(tmp_path: Path, capsys) -> None:
    db_url = f"sqlite:///{(tmp_path / 'cli_test.db').as_posix()}"
    report_path = tmp_path / "cli_report.md"

    assert cli_main(["init-db", "--database-url", db_url]) == 0
    init_data = json.loads(capsys.readouterr().out)
    assert "companies" in init_data["tables_present"]
    assert "company_enrichments" in init_data["tables_present"]

    assert cli_main(["seed", "--database-url", db_url, "--mode", "insert-only"]) == 0
    seed_data = json.loads(capsys.readouterr().out)
    assert seed_data["inserted"] == 241

    assert cli_main(["seed", "--database-url", db_url, "--mode", "insert-only"]) == 0
    assert json.loads(capsys.readouterr().out)["inserted"] == 0

    assert cli_main(["stats", "--database-url", db_url]) == 0
    stats = json.loads(capsys.readouterr().out)
    assert stats["total_companies"] == 241
    assert stats["pending"] == 241

    assert cli_main(["report", "--database-url", db_url, "--output", str(report_path)]) == 0
    capsys.readouterr()
    assert report_path.exists()
    assert "| Total companies in registry | 241 |" in report_path.read_text(encoding="utf-8")
