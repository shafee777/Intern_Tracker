# Roadmap & Phase 45 Plan

## Current Priority: Phase 45 — Company Coverage & Job Quality Audit

Do **not** expand company counts, raise provider concurrency, or build UI/application-tracker features until Phase 45 audits verify that the existing discovery, normalization, and matching pipeline produces reliable, high-quality data.

### Phase 45 Workstreams

| Workstream | Objective | Key Activities & Deliverables |
|---|---|---|
| **45.1 Local Baseline & Dry-Run Sync** | Confirm local Windows environment and sync critical lifecycle dry-run fix | Verify Python/deps/git/DB (`data/intern_tracker.db`); port the `job_repository.py` `lifecycle_dry_run` insert/update fix + `test_lifecycle_dry_run_never_persists_lifecycle_mutations` (taking tests `117 -> 118`); confirm `lifecycle.dry_run=true` produces zero lifecycle mutations. |
| **45.2 Company Coverage Audit** | Audit all `208` verified companies | Read-only report per company: provider, board ID, verification status, last attempt/success, latest discovery status (`SUCCESS`, `EMPTY_SUCCESS`, `PARTIAL`, `FAILED`, `BLOCKED`, `UNSUPPORTED`), job count, error category. Never conflate empty boards with failures. |
| **45.3 Provider Reliability Analysis** | Measure real provider behavior | Compute per-provider fetch success rate, empty rate, partial/cap rate, 403/429/timeout/parse-error rates, retry behavior, and job yield. Decide if targeted connector/pacing fixes are warranted. |
| **45.4 Job Data Quality Audit** | Detect record defects without mutating DB | Read-only audit of duplicates, missing apply/source URLs, empty descriptions, invalid dates, employment/experience/role-family misclassifications, location/remote errors, and likely expired postings. Propose evidence-backed fixes before touching rows. |
| **45.5 Candidate Relevance Audit** | Measure fit against `data/candidate_profile.json` | Evaluate internship, graduate, fresher, degree, 2027 grad-year, India/remote, skill, and role-family relevance using the profile file as source of truth. |
| **45.6 Matching Evaluation** | Quantify ranking & eligibility accuracy | Build a manually reviewed sample measuring true positives, irrelevant recommendations, false eligibility, missed eligible jobs, and ranking order. |
| **45.7 Automation Readiness** | Define safe criteria for next soak test | Add regression tests for audit findings, verify provider fixes, keep `allow_auto_closure=false`, keep AWS paused until explicit deployment approval, and define soak-test pass criteria. |

---

## Future Milestone: Phase 5 — Personal Feed, Alerts & Application Tracking

Planned only after Phase 45 readiness sign-off:
- Application status tracking (`SAVED`, `APPLIED`, `INTERVIEW`, `OFFER`, `REJECTED`).
- Grounded daily/batch delta digests highlighting newly discovered `FRESH` `STRONG`/`GOOD` and `REOPENED` matches.
- Controlled review of enabling `allow_auto_closure` on verified complete-snapshot boards (`Greenhouse`, `Lever`, `Ashby`) after multi-cycle validation.
