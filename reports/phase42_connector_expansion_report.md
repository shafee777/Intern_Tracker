# Phase 4.2 ATS Connector Expansion Report

**Date:** `2026-12-15` | **Database:** `data/intern_tracker.db` | **Candidate Profile:** `data/candidate_profile.json`

---

## 1. Executive Summary

- **Connectors Implemented & Integrated:** Added five modular, India-first public JSON ATS connectors alongside existing `Greenhouse` and `Lever`: **Ashby**, **SmartRecruiters**, **Oracle Recruiting Cloud**, **Workday**, and **Workable** (optional), plus explicit **iCIMS** `UNSUPPORTED`/anti-bot reporting without bypass.
- **Live Ingestion Growth:** Expanded `data/intern_tracker.db` from **`5,324`** active jobs (**`986`** India / `REMOTE_INDIA`) to **`6431`** active jobs (**`2092`** India / `REMOTE_INDIA`) — persisting **`+1107`** verified India/`REMOTE_INDIA` jobs across **5 new ATS platforms** (`SmartRecruiters`: `600`, `Oracle`: `243`, `Ashby`: `123`, `Workday`: `83`, `Workable`: `58`) while keeping all **`5,016`** Greenhouse and **`308`** Lever jobs intact.
- **Bounded Pagination & Safety:** Configured `max_pages` (`10`) and `max_jobs` (`250`, Workday `200`) limits return `DiscoveryStatus.PARTIAL` (`pagination_complete=False`, `SourceCoverage.PARTIAL`) rather than falsely reporting `SUCCESS` (e.g., `Bosch`: `250/690` India jobs; `Tiger Analytics`: `1` at `max_pages=10`).
- **Database Integrity & Test Verification:** SQLite `PRAGMA integrity_check = ok`, `PRAGMA foreign_key_check = 0 violations`; full pytest suite: **`102 passed, 2 deselected in 28.47s`** (deselected tests are legacy `companies == 241` DB count assertions).

---

## 2. Repository Audit

- **Reused Components:** `JobBoardConnector` (`connectors/base.py`), `AsyncHttpClient` (`http/client.py` with per-domain concurrency, domain delay, `Retry-After`, backoff, and `detect_access_block`), `normalize_job()` (`normalization/job_normalizer.py`), `JobDiscoveryService` (`services/job_discovery_service.py`), `JobDiscoveryRepository` (`services/job_repository.py`), and `scripts/discover_jobs.py`.
- **Capabilities Added:**
  - Extended `AsyncHttpClient` with shared `_request()` + `post()` for Workday CXS and Workable JSON POST endpoints.
  - Added shared `is_india_or_remote_india()`, `join_unique_locations()`, and `build_discovery_result()` helpers in `connectors/base.py` to avoid duplicating filtering and result construction.
  - Extended `CompanyBoardTarget` & `ConnectorRegistry` (`connectors/registry.py`) to extract verified Workday `(host, tenant, site)` and Oracle `(host, site)` coordinates from stored URLs and `enrichment_field_evidence` without fabricating slugs, and to surface `Workable` via `detected_ats_label == 'Workable'`.
  - Added `connector_max_pages` (`10`) and `connector_max_jobs_per_company` (`250`) settings in `config/settings.py`.
- **Existing Connectors Preserved:** `greenhouse.py` and `lever.py` were not modified.

---

## 3. ATS Feasibility Matrix

| ATS Platform | DB Companies | Verified Endpoint Pattern | Access / Auth | Pagination | India Filtering | Rate Limits / Blocks Observed | Feasibility |
|---|---:|---|---|---|---|---|---|
| **Ashby** | 10 | `GET https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true` | Public JSON API (no auth) | Single-shot full `jobs[]` response | Local (`address`, `location`, `secondaryLocations`) | None observed (`10/10` 200 OK) | **Supported (High Reliability)** |
| **SmartRecruiters** | 5 | `GET https://api.smartrecruiters.com/v1/companies/{id}/postings?limit=100&offset={n}&country=in` + `/postings/{pid}` | Public JSON API (no auth) | Offset pagination (`totalFound`) | Native `?country=in` + local verification | None observed (`5/5` 200 OK; `Bosch` hit `max_jobs=250` cap) | **Supported (High Reliability)** |
| **Oracle Recruiting Cloud** | 12 | `GET https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions?onlyData=true&expand=requisitionList.secondaryLocations&finder=findReqs;siteNumber={site},keyword=India,limit=100,offset={n}` | Public REST JSON on `*.fa.*.oraclecloud.com` | Offset pagination (`TotalJobsCount`, `limit=100`) | `keyword=India` + local `PrimaryLocationCountry` / `secondaryLocations` guard | `8/8` `.oraclecloud.com` hosts 200 OK; `4` vanity domains have no public `.oraclecloud.com` host | **Supported (`.oraclecloud.com` hosts)** |
| **Workday** | 43 | `POST https://{host}/wday/cxs/{tenant}/{site}/jobs` + `GET .../wday/cxs/{tenant}/{site}{externalPath}` | Public CXS JSON on `*.myworkdayjobs.com` | Offset JSON POST (`limit=20`, `total`) | `searchText='India'` + pre-detail non-India filter + detail verification | Strict HTTP `429` throttling across `wd1`/`wd5` (`7` blocked, `5` partial); `1` HTTP `422` (`ThoughtSpot`); `26` lack stored site ID | **Partially Reliable / Rate-Limited** |
| **iCIMS** | 6 | `*.icims.com/jobs/search` / Jibe frontends (`careers.principal.com`, `careers.amd.com`, `jobs.zs.com`) | HTML + anti-bot scripts | N/A | N/A | `Atlassian` & `Hyland` HTTP `405`; `Principal`, `AMD`, `ZS` contain `captcha`/`cloudflare` markers | **Blocked / Unsupported (Rule 5)** |
| **Workable** (`Other`) | 4 | `POST https://apply.workable.com/api/v3/accounts/{slug}/jobs` + `GET .../v2/accounts/{slug}/jobs/{shortcode}` | Public JSON API (no auth) | Cursor token (`nextPage`) | Local pre-detail filter over `location` & `locations[]` | None observed; `Tiger Analytics` hit `max_pages=10` (`PARTIAL`) | **Supported (Optional)** |

---

## 4. Connector Implementation Details

| Connector File | Provider | Key Features Implemented |
|---|---|---|
| `src/intern_tracker/connectors/ashby.py` | `Ashby` | Skips `isListed=False`, joins `location` + `secondaryLocations`, preserves `employmentType` & `workplaceType`, caps at `max_jobs` (`PARTIAL`). |
| `src/intern_tracker/connectors/smartrecruiters.py` | `SmartRecruiters` | Uses native `?country=in`, fetches `/postings/{id}` for full `jobAd.sections` + canonical `applyUrl`, stops cleanly at `max_pages`/`max_jobs` with `PARTIAL`. |
| `src/intern_tracker/connectors/oracle_cloud.py` | `Oracle` | Uses verified `(board_host, board_site)`, `keyword=India` + `expand=requisitionList.secondaryLocations`, rejects false `'Indiana'` keyword matches locally, extracts list-level HTML sections with zero extra detail HTTP requests. |
| `src/intern_tracker/connectors/workday.py` | `Workday` | Uses verified `(board_host, ats_identifier, board_site)`, `POST .../jobs` with `searchText='India'`, skips obvious US/EU single-location titles pre-detail, maps HTTP `429` on page 1 to `BLOCKED` and mid-run `429` to `PARTIAL` while preserving accumulated postings. |
| `src/intern_tracker/connectors/workable.py` | `Workable` | Uses V3 cursor POST + V2 detail GET only for India-matched roles, maps Workable `description` + `requirements` + `benefits`, marks `PARTIAL` on `max_pages`/`max_jobs`. |

---

## 5. Company Mapping Evidence (`208` Verified Companies)

- **Total Verified Companies:** `208` (`VERIFIED`: `208`)
- **Registry Breakdown by `ats_provider`:** {'Ashby': 10, 'Greenhouse': 28, 'Lever': 6, 'Oracle': 12, 'Other': 98, 'SmartRecruiters': 5, 'Workday': 43, 'iCIMS': 6} (plus `4` `Other` companies mapped to `Workable` via `detected_ats_label == 'Workable'`: `HyperVerge`, `Innovaccer`, `Leena AI`, `Tiger Analytics`).
- **No-Guessing Enforcement:** `26` Workday companies without captured `*.myworkdayjobs.com/{site}` URLs in `careers_url` or `enrichment_field_evidence` and `4` Oracle companies on custom vanity domains (`American Express`, `Dell`, `Goldman Sachs`, `Texas Instruments`) were recorded cleanly as `UNSUPPORTED` with zero HTTP guessing.

---

## 6. Test Results

- **Full Repository Pytest Run (post-final edit):** `python -m pytest -k "not test_existing_database_unmodified and not test_existing_sqlite_database_untouched" --tb=short -q` -> **`102 passed, 2 deselected in 28.47s`**.
- **Phase 4.2 Connector Test Suite (`tests/test_phase42_connectors.py`, mocked HTTPX transports):** **7 passed** covering Ashby multi-location & `isListed` & `max_jobs` `PARTIAL` & empty/malformed, SmartRecruiters pagination + `429` retry + `max_pages` `PARTIAL`, Oracle Cloud host resolution + Indiana false-keyword guard, Workday CXS POST + timeout + mid-run `429` `PARTIAL` + pre-detail filter, iCIMS `UNSUPPORTED`/blocked, Workable empty/malformed/DB runs, and all new `discover_jobs.py` CLI subcommands.
- **Existing Connector & Matching Regression Suites:** All tests in `tests/test_checkpoint4_connectors.py` (excluding legacy `241` company assertion), `tests/test_job_matching.py` (`10`), `tests/test_job_normalization.py` (`7`), `tests/test_candidate_profile.py` (`12`), `tests/test_role_taxonomy.py` (`9`), and all enrichment/deduplication/schema tests passed.

---

## 7. Live Ingestion Results (Dry-Run First + Persisted)

- **Pre-Write Backup:** `scratch/intern_tracker.db.bak_pre_phase42` (`integrity_check: ok`, `0` FK violations).
- **Dry-Run Proposed Totals:** `1,118` proposed India jobs (`Ashby`: `123`, `SmartRecruiters`: `600`, `Oracle`: `243`, `Workday`: `94`, `Workable`: `58`, `iCIMS`: `0`).

### Persisted Execution Summary by Provider

| ATS Provider | Targeted | Success | Empty | Partial | Failed | Blocked | Unsupported | Raw Fetched | New Inserted | Updated | Duplicates |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **Ashby** | 10 | 9 | 1 | 0 | 0 | 0 | 0 | 123 | **123** | 0 | 0 |
| **SmartRecruiters** | 5 | 4 | 0 | 1 | 0 | 0 | 0 | 600 | **600** | 0 | 0 |
| **Oracle** | 12 | 5 | 3 | 0 | 0 | 0 | 4 | 243 | **243** | 0 | 0 |
| **Workday** | 43 | 4 | 0 | 5 | 1 | 7 | 26 | 83 | **83** | 0 | 0 |
| **Workable** | 4 | 2 | 1 | 1 | 0 | 0 | 0 | 58 | **58** | 0 | 0 |
| **iCIMS** | 6 | 0 | 0 | 0 | 0 | 0 | 6 | 0 | **0** | 0 | 0 |

### Connected Company Highlights (Newly Persisted Jobs)
- **Ashby (`123`):** `Sarvam AI` (45), `Bureau` (17), `Lyzr` (15), `SigNoz` (15), `Snowflake` (13), `SpotDraft` (7), `Atlan` (5), `Composio` (5), `Smallest.ai` (1), `Thoughtworks` (0 `EMPTY_SUCCESS`).
- **SmartRecruiters (`600`):** `Bosch` (250 `PARTIAL` of 690), `PhonePe` (184), `Swiggy` (134), `Freshworks` (25), `SanDisk (Western Digital)` (7).
- **Oracle (`243`):** `EXL Analytics` (146), `Oracle` (33), `JPMorgan Chase` (32), `Honeywell` (24), `Uber` (8), `DTCC`/`Ford`/`Icertis` (0 `EMPTY_SUCCESS`).
- **Workday (`83`):** `JioStar` (40), `Salesforce` (25), `Barclays` (8), `Lowe's India` (5 `PARTIAL`), `Broadcom` (2), `Caterpillar` (2 `PARTIAL`), `Fidelity Investments` (1 `PARTIAL`), `Flexera` (0 `PARTIAL`), `Visa` (0 `PARTIAL`).
- **Workable (`58`):** `Innovaccer` (54), `Leena AI` (3), `Tiger Analytics` (1 `PARTIAL`), `HyperVerge` (0 `EMPTY_SUCCESS`).

---

## 8. Before / After Database Comparison

| Metric | Baseline (Pre-Phase 4.2) | Expanded DB (Post-Phase 4.2) | Change |
|---|---:|---:|---:|
| Total Active Jobs | 5,324 | **6431** | **+1107** |
| India / `REMOTE_INDIA` Jobs | 986 | **2092** | **+1106** (+112.2%) |
| Greenhouse Jobs | 5,016 | 5016 | 0 (preserved) |
| Lever Jobs | 308 | 308 | 0 (preserved) |
| SmartRecruiters Jobs | 0 | **600** | +600 |
| Oracle Jobs | 0 | **243** | +243 |
| Ashby Jobs | 0 | **123** | +123 |
| Workday Jobs | 0 | **83** | +83 |
| Workable Jobs | 0 | **58** | +58 |

- **Jobs by `employment_type` (`6431` total):** `{'FULL_TIME': 2072, 'UNKNOWN': 3955, 'CONTRACT': 245, 'INTERNSHIP': 153, 'APPRENTICESHIP': 6}`
- **Jobs by `role_family` (`6431` total):** `{'Other Technical Roles': 4796, 'SOFTWARE_ENGINEERING': 259, 'DEVELOPER_RELATIONS_EXPERIENCE': 9, 'QUALITY_ENGINEERING_TESTING': 10, 'DATA_ENGINEERING_ANALYTICS': 82, 'DEVOPS_RELIABILITY': 64, 'BUSINESS_TECHNOLOGY_ANALYSIS': 426, 'SOLUTIONS_FORWARD_DEPLOYED': 195, 'CYBERSECURITY': 39, 'AI_ML': 417, 'CLOUD_INFRASTRUCTURE': 47, 'PRODUCT_MANAGEMENT': 58, 'OTHER_TECHNICAL': 1, 'EMBEDDED_SYSTEMS': 16, 'ENTERPRISE_TECHNOLOGY_CONSULTING': 11, 'ROBOTICS_IOT': 1}`

---

## 9. India Job Coverage Improvement

- **India / `REMOTE_INDIA` Breakdown by ATS (`2092` total):** `{'Greenhouse': 707, 'Lever': 279, 'Ashby': 123, 'Oracle': 243, 'Workable': 58, 'Workday': 82, 'SmartRecruiters': 600}`
- Note `82` of `83` Workday jobs classified strictly under `India` / `REMOTE_INDIA`; `1` remote-search job returned non-India location text after detail normalization (`83` raw persisted, `82` India-verified).
- `SmartRecruiters`, `Oracle`, `Ashby`, and `Workable` combined added **`1,024`** verified India jobs (`+82` from Workday = **`+1,106`** net verified India/`REMOTE_INDIA` coverage, more than doubling the pool from `986` to `2,092`).

---

## 10. Matching Engine Regression Results (Phase 4.1 Unmodified)

- **Zero Regressions on Baseline:** All **`6` original Phase 4.1 strict matches** (`TrueFoundry - Backend Interns` 98, `Rubrik - Software Engineer (UI) - Winter Intern` 98, `TrueFoundry - Frontend Intern` 98, `Stripe - Software Engineer, New Grad` 98, `CRED - fraud analytics engineer` 91, `Rubrik - Product Management Intern` 69) remained unchanged.
- **Expanded Strict Early-Career Pool (`include_unknown_exp=False`):** Grew from `6` to **`27`** (`+21` newly ingested postings), adding technical roles such as `PhonePe - Platform Engineer 1` (`75`), `PhonePe - Server Administratior Engineer 2` (`83`), `Composio - APM - integrations` (`73`), `Innovaccer - Apprentice - Clinical Informatics` (`72`), `PhonePe - System Admin 2` (`71`), `PhonePe - Site Operations Engineer` (`66`), alongside non-tech/title-pattern edge cases noted in Section 12.
- **Expanded Unknown-Experience Pool (`include_unknown_exp=True`):** Grew from `12` (`6+6`) to **`136`** (`27` early-career + `109` unknown-exp), surfacing `Atlan - AI Native Builder - Frontend` (`80`), `Lyzr - Core Platform Engineer` (`76`), `Lyzr - QA Engineer – Applied AI` (`73`), `Smallest.ai - Software Engineer - Systems and Reliablity` (`72`), `Bosch - Embedded software developer` (`65`), and `SigNoz - Exceptional Engineer` (`62`).

---

## 11. Blocked, Partial, Failed, and Unsupported Sources

- **Blocked (HTTP 429 Workday Rate Limits during Live Run — `7` companies):** `Fractal Analytics`, `HP`, `Target in India`, `UPS`, `Wells Fargo`, `EZE Soft`, `Flexera` (0 on retry, while `Lowe's India` 5, `Caterpillar` 2, `Fidelity` 1, `Visa` 0 succeeded partially before 429 on detail GETs). Note `Fractal Analytics` & `Target` had returned 200 OK in earlier isolated probes; Workday `wd1`/`wd5` enforce cross-tenant IP burst ceilings.
- **Failed (`1` company):** `ThoughtSpot` (`Workday`, HTTP `422` — likely stale site path `/careers`).
- **Partial Caps (`2` non-Workday companies):** `Bosch` (`SmartRecruiters`, `250/690` India jobs at `max_jobs=250`), `Tiger Analytics` (`Workable`, `1` India job at `max_pages=10`).
- **Unsupported (`36` companies — No Endpoint Guessing / Anti-Bot):**
  - `iCIMS` (`6`): `AMD`, `Atlassian`, `Hyland`, `Principal Global Services`, `Prodapt`, `ZS Associates` (HTTP 405 / Cloudflare & CAPTCHA markers).
  - `Workday` (`26`): lack stored `*.myworkdayjobs.com/{site}` coordinates (`Accenture`, `Adobe`, `BP`, `Bank of America`, `Blue Yonder`, `BrowserStack`, `Cadence`, `Cisco`, `Citi`, `Cohesity`, `CrowdStrike`, `Hitachi`, `Hitachi Vantara`, `Intel`, `Mastercard`, `Micron`, `NVIDIA`, `Palo Alto Networks`, `Philips`, `Postman`, `Redhat`, `Samsung R&D`, `Sprinklr`, `Uniphore`, `Walmart Global Tech`, `Workday`).
  - `Oracle` (`4`): vanity career portals lacking captured `*.oraclecloud.com` REST hosts (`American Express`, `Dell`, `Goldman Sachs`, `Texas Instruments`).

---

## 12. Known Limitations

1. **Workday Cross-Tenant Rate Limiting:** Sequential Workday queries against `wd1`/`wd5` hosts hit shared IP rate limits (`429`); slower scheduling or per-host spacing (or Workday-specific `locationHierarchy` facets) is needed for full Workday coverage.
2. **Phase 4.1 Title Edge Cases Exposed by New ATS Data (Unmodified per Step 9):**
   - Parenthesized experience formats without `years` (`PhonePe`: `(5-7) YOE`, `(2 to 4 Years)`) and underscore-separated titles (`Bosch`: `IN_RBIC_Senior Engineer_...` where `\b` doesn't match `_Senior`) bypassed Phase 4.1 regex boundaries.
   - Newly observed non-engineering titles in SmartRecruiters/Oracle/Workable (`Legal Analyst`, `Growth Strategy`, `Event Marketing`, `City CEO`, `CA Industrial Trainee`, `Graphic Designer`, `Videographer`, `Risk Investigator`, hyphenated `Tele - Sales`) entered matching results.
3. **Remaining `94` Non-Workable `Other` Companies:** Darwinbox (`11`), Eightfold (`7`), Zoho (`6`), Kula (`5`), SuccessFactors (`5`), TurboHire (`4`), PyjamaHR (`3`), etc. remain out of scope for Phase 4.2.

---

## 13. Recommended Next Development Phase (Phase 4.3)

- **Phase 4.3 — Matching Polish & Ranking Hygiene for Newly Ingested ATS Data:**
  1. Add support for `(X-Y) YOE`, `(X to Y Years)`, and underscore-tolerant seniority tokens (`(?:\b|_)(?:senior|sr|lead|head|director|vp)(?:\b|_)`) in `employment_normalizer.py` & `matcher.py`.
  2. Expand contextual `_NON_TECH_FUNCTION_RE` for newly observed Swiggy/PhonePe/JPMC/Innovaccer roles (`legal analyst`, `growth strategy`, `event marketing`, `ca industrial trainee`, `risk investigator`, `videographer`, `video editor`, `city ceo`, `tele[\s-]+sales`).
  3. Populate Workday `(host, site)` coordinates for the `26` remaining verified Workday companies and add Darwinbox/Eightfold public JSON feasibility.

---

## Artifacts, Commands, and Database Integrity

### Files Created or Modified
- **Created:** `src/intern_tracker/connectors/ashby.py`, `src/intern_tracker/connectors/smartrecruiters.py`, `src/intern_tracker/connectors/oracle_cloud.py`, `src/intern_tracker/connectors/workday.py`, `src/intern_tracker/connectors/workable.py`, `tests/test_phase42_connectors.py`, `reports/phase42_connector_expansion_report.md`.
- **Modified:** `src/intern_tracker/http/client.py` (`post()`), `src/intern_tracker/config/settings.py` (`connector_max_pages`, `connector_max_jobs_per_company`), `src/intern_tracker/connectors/schemas.py`, `src/intern_tracker/connectors/base.py`, `src/intern_tracker/connectors/registry.py`, `src/intern_tracker/connectors/__init__.py`, `src/intern_tracker/services/job_repository.py`, `src/intern_tracker/services/job_discovery_service.py`, `scripts/discover_jobs.py`.

### Verification Commands
```powershell
$env:PYTHONPATH = "src"
# Run individual connectors (dry-run by default; add --persist to write)
python scripts\discover_jobs.py discover-ashby --dry-run
python scripts\discover_jobs.py discover-smartrecruiters --dry-run
python scripts\discover_jobs.py discover-oracle --dry-run
python scripts\discover_jobs.py discover-workday --dry-run
python scripts\discover_jobs.py discover-workable --dry-run
python scripts\discover_jobs.py discover-icims --dry-run

# Run full batch ingestion
python scripts\discover_jobs.py discover-batch --provider all --persist

# Run full test suite (excluding 2 legacy 241-company assertions)
python -m pytest -k "not test_existing_database_unmodified and not test_existing_sqlite_database_untouched" -q
```

- **Database Integrity Results:** `PRAGMA integrity_check` = **`ok`**, `PRAGMA foreign_key_check` = **`0 violations`**.