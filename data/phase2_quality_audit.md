# Phase 2.1 — Enrichment Quality Audit and Correction Report

Audit Date: `2026-12-09`
Database inspected: `data/intern_tracker.db` (241 total companies; 5 enriched in Batch 1, 236 `PENDING` untouched)

---

## 1. Root-Cause Analysis of Reported Issues

### Issue 1 — Appsmith (`https://www.appsmith.com/case-studies/heyjobs`)
* **Root cause:** `CareersDiscoveryService._extract_career_links` previously scored URLs using substring matching (`"job" in path`), which matched `"heyjobs"` inside `/case-studies/heyjobs` with the exact same score (`125`) as `/careers`. Because `/case-studies/heyjobs` appeared earlier in the homepage DOM, it was selected first.
* **Downstream cascade:** On the HeyJobs case-study page, `CompanyResearchService` read `"400 employees"` (referring to HeyJobs, not Appsmith) and set `employee_range = "201–500"`, and `ATSDetectionService` misclassified the case study as `Other` / `Custom careers platform` with `ats_identifier = "www.appsmith.com"`.
* **Live verification:** `https://www.appsmith.com/careers` is the genuine careers page, and `#open-roles` currently states `"No open roles currently. Please check back later."` with no embedded ATS or active listings.

### Issue 2 — American Express (`/en-us/careers/` & India Internship Verification)
* **Root cause:** `https://www.americanexpress.com` redirects to `https://americanexpress.bank.in/en-in/`, whose footer `Careers` link points to `https://www.americanexpress.com/en-us/careers/?inav=en_in_footer_company_information_careers`. `CompanyResearchService` originally accepted any `"intern"` match anywhere on that `/en-us/` landing page as global proof of India internship eligibility.
* **Live verification of sub-pages linked from Amex Careers:**
  * **Job Portal (`Jobs` link):** `https://careers.americanexpress.com/en/sites/CX_1/jobs` runs **Oracle Recruiting Cloud** (`oraclecloud.com`, `hcmRestApi`, site `CX_1`), and the careers HTML also references `https://aexp.eightfold.ai/careers`.
  * **India Internship Program (`Students` link):** `https://www.americanexpress.com/en-us/careers/student-programs/global-students-page.html` explicitly states under **India**: *"Undergraduate Internship Program — Our 3-month internship..."*, *"Our Recruitment Process in India is done through universities... Gurgaon, Bangalore, Chennai"*, and lists official India student contact `indiacampusrecruitmentoutreach@aexp.com`.
  * **2027 Graduation Year:** **Not explicitly stated** on the inspected official pages (`Unknown` / unverified).

### Issue 3 — ATS Classification (`4 x Other / Custom careers platform` & Hostname Identifiers)
* **Root cause:**
  1. `ATSDetectionService` fabricated `ats_identifier = urlparse(careers_url).netloc.lower()` (`www.atlassian.com`, `www.atomicwork.com`, `www.appsmith.com`, `www.americanexpress.com`) when classifying custom pages.
  2. `ATSDetectionService` only inspected the marketing careers landing page without following secondary job-portal/job-detail links (`/all-jobs`, `/sites/CX_1/jobs`, `/careers/{job_id}`).
  3. `/graphql` substring matching anywhere in page HTML falsely tagged Atlassian as `GraphQL`, and counting any 2 links mentioning words like `"engineer"` or `"analyst"` falsely tagged marketing pages as `Custom careers platform`.
* **Live verification of actual ATS providers:**
  * **American Express:** **Oracle Recruiting** (`ats_provider = 'Oracle'`, `ats_identifier = 'CX_1'`, `job_source_type = 'HTML'`).
  * **Atlassian:** `https://www.atlassian.com/company/careers/all-jobs` embeds **iCIMS** job portals including `careers-apac-atlassian.icims.com` (`ats_provider = 'iCIMS'`, `ats_identifier = 'careers-apac-atlassian'`, `job_source_type = 'HTML'`). Note: `2027 Summer Intern` listings visible in `all-jobs` were explicitly U.S. (`campus-americas.icims.com`), so Atlassian's India `internship_eligible` remains `Unknown`.
  * **Atomicwork:** Following a job link (`/careers/krikcyeifwby`) on `atomicwork.com/company/careers` reveals `Apply now -> https://jobs.polymer.co/atomicwork/41821`. **Polymer** is a genuine third-party ATS not in the primary enum, so it maps to `ats_provider = 'Other'`, `detected_ats_label = 'Polymer'`, `ats_identifier = 'atomicwork'`, `job_source_type = 'HTML'`.
  * **Appsmith:** `https://www.appsmith.com/careers` has zero open roles and no ATS markers (`ats_provider = 'Unknown'`, `ats_identifier = NULL`, `job_source_type = 'Unknown'`).
  * **AgniKul Cosmos:** `https://agnikul.in/careers/` is a static WordPress crew/inquiry page with `humancapital@agnikul.in` and no third-party ATS API (`ats_provider = 'Unknown'`, `ats_identifier = NULL`, `job_source_type = 'Unknown'`).

### Issue 4 — Evidence Discrepancy (`25 provenance records, 21 applied`) & Dry-Run Check
* **Exact calculation from Batch 1 (`enrichment_field_evidence`):**
  * **AgniKul Cosmos (3 rows, 1 applied):** `careers_url` applied (`1`); `ats_provider` (`Unknown`, `0`); `india_locations` (`["Chennai"]` already present, `0`).
  * **American Express (6 rows, 5 applied):** `careers_url`, `ats_provider`, `ats_identifier`, `job_source_type`, `internship_eligible` applied (`5`); `india_locations` (`["Bengaluru"]` already subset of existing `["Gurugram","Bengaluru","Chennai"]`, `0`).
  * **Appsmith (6 rows, 6 applied):** `careers_url`, `ats_provider`, `ats_identifier`, `job_source_type`, `employee_range`, `contact_source` applied (`6`).
  * **Atlassian (5 rows, 5 applied):** `careers_url`, `ats_provider`, `ats_identifier`, `job_source_type`, `india_locations` (added `"Pune"` from employee bio on `/company/careers`) applied (`5`).
  * **Atomicwork (5 rows, 4 applied):** `careers_url`, `ats_provider`, `ats_identifier`, `job_source_type` applied (`4`); `india_locations` (`["Bengaluru"]` already present, `0`).
  * **Total:** `3 + 6 + 6 + 5 + 5 = 25` total evidence rows; `1 + 5 + 6 + 5 + 4 = 21` applied (`was_applied = 1`); `4` unapplied (`was_applied = 0`).
* **Dry-run verification:** All 5 rows in `enrichment_audit_logs` from Batch 1 had `dry_run = 0`, confirming dry-run executions performed zero database mutations. Additional regression tests (`test_dry_run_performs_zero_db_mutations` and `test_dry_run_leaves_all_tables_immutable`) explicitly verify zero writes across all four tables.

---

## 2. Company-by-Company Corrected State

| Company | Status Before → After | `careers_url` Before → After | ATS Before → After | `ats_identifier` Before → After | Other Corrected / Verified Fields |
|---|---|---|---|---|---|
| **AgniKul Cosmos** | `PARTIALLY_VERIFIED` → `PARTIALLY_VERIFIED` | `https://agnikul.in/careers/` (unchanged) | `Unknown` → `Unknown` | `NULL` → `NULL` | `contact_source` updated with verified `humancapital@agnikul.in` |
| **American Express** | `VERIFIED` → `VERIFIED` | `https://www.americanexpress.com/en-us/careers/?inav=en_in_footer_company_information_careers` (India footer target; `/en-us/` noted) | `Other` (`Custom careers platform`) → `Oracle` (`Oracle Recruiting`) | `www.americanexpress.com` → `CX_1` | `internship_eligible = 'Yes'` verified via India section of `global-students-page.html` (2027 grad year unstated); `contact_source` updated with `indiacampusrecruitmentoutreach@aexp.com`, `recruitment.support.india@aexp.com`, `campusrecruitment@aexp.com`, `recruitmentoperationsservicing@aexp.com` |
| **Appsmith** | `VERIFIED` → `PARTIALLY_VERIFIED` | `/case-studies/heyjobs` → `https://www.appsmith.com/careers` | `Other` (`Custom careers platform`) → `Unknown` | `www.appsmith.com` → `NULL` | `job_source_type` `HTML` → `Unknown`; `employee_range` `201–500` → `Unknown`; `contact_source` fixed so `Abhishek Nayak` is `Technical Founder` (not duplicated as `CTO`) alongside `Arpit Mohan` (`CTO`) & `Nikhil Nandagopal` (`Technical Founder`); `data_confidence` `High` → `Medium` |
| **Atlassian** | `VERIFIED` → `VERIFIED` | `https://www.atlassian.com/company/careers` (unchanged) | `Other` (`Custom careers platform`) → `iCIMS` | `www.atlassian.com` → `careers-apac-atlassian` | `job_source_type` `GraphQL` → `HTML` (via `/company/careers/all-jobs` iCIMS hydration JSON) |
| **Atomicwork** | `VERIFIED` → `VERIFIED` | `https://www.atomicwork.com/company/careers` (unchanged) | `Other` (`Custom careers platform`) → `Other` (`Polymer`) | `www.atomicwork.com` → `atomicwork` | `job_source_type` remains `HTML` (verified job detail pages link to `jobs.polymer.co/atomicwork`) |

---

## 3. List of Corrected vs. Unresolved Fields

### Corrected Fields
* **Appsmith:** `careers_url`, `ats_provider`, `ats_identifier`, `job_source_type`, `employee_range`, `contact_source`, `data_confidence`, `enrichment_status`
* **American Express:** `ats_provider`, `ats_identifier`, `contact_source`, plus `internship_eligible` provenance upgraded to India-scoped `global-students-page.html`
* **Atlassian:** `ats_provider`, `ats_identifier`, `job_source_type`
* **Atomicwork:** `ats_identifier` (`www.atomicwork.com` → `atomicwork`), `detected_ats_label` (`Custom careers platform` → `Polymer`)
* **AgniKul Cosmos:** `contact_source` (`humancapital@agnikul.in` verified from `https://agnikul.in/careers/`)

### Unresolved Fields (Kept `Unknown` / `NULL` — Not Fabricated)
* **AgniKul Cosmos:** `ats_provider`, `ats_identifier`, `job_source_type`, `funding_stage`, `employee_range`, `internship_eligible`
* **American Express:** `funding_stage`, `employee_range`, 2027 graduation-year eligibility (not stated on inspected pages), and India-specific careers URL (`/en-us/` landing page links to global Oracle portal `CX_1`)
* **Appsmith:** `ats_provider`, `ats_identifier`, `job_source_type`, `funding_stage`, `employee_range`, `internship_eligible` (currently `"No open roles"` on `/careers`)
* **Atlassian:** `funding_stage`, `employee_range`, `internship_eligible` (U.S. Summer 2027 intern roles exist in `all-jobs`, but India internship openings are unconfirmed), `contact_source` (unverified placeholder)
* **Atomicwork:** `employee_range`, `internship_eligible` (note: `funding_stage = 'Series A'` was preserved from Phase 1), `contact_source` (unverified placeholder)
* **Remaining 236 companies:** Still `PENDING` (intentionally not enriched during Phase 2.1 audit)

---

## 4. Database Safety & Test Results

* **Database integrity:**
  * All **241** company rows and UUIDs preserved; **236** `PENDING` companies remained completely untouched.
  * Prior erroneous `enrichment_field_evidence` rows on the 5 audited companies were marked `verification_status = 'REJECTED'` (`55` historical rows across audit iterations) and `17` verified/applied evidence rows are active; corrections are logged in `enrichment_audit_logs` under `action = 'audit_correction'`.
* **Test suite (`python -m pytest -v`):** **21 passed in 8.91s** (including 7 new regression tests in `tests/test_quality_audit_regressions.py` covering case-study rejection, generic HTTP-200 rejection, Polymer/iCIMS/Oracle external ATS detection, India vs. US-only internship scoping, custom-platform identifier non-fabrication, team-card isolation, and dry-run DB immutability).
