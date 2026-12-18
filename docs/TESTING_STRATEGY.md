# Testing Strategy

Tests use `pytest` (`pyproject.toml` configures `pythonpath = ["src"]` and `testpaths = ["tests"]`).

## Running Tests

```powershell
# Run full test suite (all 117 local tests, zero deselections)
python -m pytest -q

# Focused runs during development
python -m pytest tests/test_phase44_automation_lifecycle.py -q
python -m pytest tests/test_phase42_connectors.py tests/test_checkpoint4_connectors.py -q
python -m pytest tests/test_job_matching.py tests/test_job_normalization.py -q
```

## Test Isolation & Mocking Conventions

- **Isolated SQLite DBs:** Fixtures in `tests/conftest.py` create temporary per-test SQLite engines via `tmp_path` (`sqlite_engine`, `session_factory`) and `fast_settings` (short retries/delays). Tests must never mutate `data/intern_tracker.db`.
- **Mocked HTTPX Transports:** Connector and scheduler tests inject `httpx.MockTransport` handlers into `AsyncHttpClient`, `JobDiscoveryService`, and `DiscoveryScheduler`—zero live network calls during unit/integration tests.
- **Architecture Boundary Guard:** `test_normalization_and_connectors_remain_isolated_from_matching` in `tests/test_job_matching.py` parses ASTs and runs a clean subprocess import check to guarantee `normalization/` and `connectors/` never import `matching` or `candidate_profile`.

## Coverage Map (Current `117` Local Tests)

| Area | Key Test Files |
|---|---|
| Schema & reversible migrations | `tests/test_jobs_schema_and_migrations.py`, `tests/test_phase44_automation_lifecycle.py` |
| Connectors & HTTP reliability | `tests/test_checkpoint4_connectors.py`, `tests/test_phase42_connectors.py`, `tests/test_playwright_fallback.py` |
| Normalization, taxonomy & dedup | `tests/test_job_normalization.py`, `tests/test_job_deduplication.py`, `tests/test_role_taxonomy.py` |
| Matching & Phase 4.3 hygiene | `tests/test_job_matching.py`, `tests/test_candidate_profile.py` |
| Scheduler, lifecycle & freshness | `tests/test_phase44_automation_lifecycle.py` |
| Enrichment, CLI & audits | `tests/test_enrichment_pipeline.py`, `tests/test_cli.py`, `tests/test_checkpoint3_audit.py`, `tests/test_quality_audit_regressions.py` |

## Required Regression Discipline

- Every bug fix requires a dedicated regression test (e.g., porting `test_lifecycle_dry_run_never_persists_lifecycle_mutations` locally in Phase 45.1).
- Never deselect tests to force a passing run; never report tests as passing unless executed after the final edit.
