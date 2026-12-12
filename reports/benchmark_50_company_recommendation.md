# Checkpoint 4.5 — Benchmark Recommendation: `openroles` vs `strata-harvest`

Recommendation Classification: **`LIMITED_INTEGRATION`**

Recommend limited/selective integration of openroles's ATS readers or patterns (Ashby, Workday, Polymer, JSON-LD careersite) behind Intern Tracker's existing normalizer & provenance pipeline, rather than full replacement.

## Answers to Evaluation Questions

1. **Which library performed better?** `openroles` (openroles: 5 companies / 105 valid jobs; strata-harvest: 0 companies / 0 valid jobs).
2. **Which ATS providers were correctly detected?** `openroles`: ['Ashby', 'Gem', 'Greenhouse', 'Lever', 'Workday'] (6 correct on evidenced controls); `strata-harvest`: ['None'] (0 correct on evidenced controls).
3. **Which companies gained successful job extraction?** `openroles`: ['Groww', 'Hasura', 'Dozee', 'Razorpay', 'Composio']; `strata-harvest`: ['None'].
4. **Which companies remained inaccessible?** ['Dream11', 'Microsoft', 'Cisco', 'Freshworks', 'Swiggy', 'Meta (Facebook)', 'Goldman Sachs', 'Flipkart', 'Oracle', 'SAP Labs', 'Nutanix', 'Rubrik', 'Synopsys', 'Autodesk', 'AMD', 'Morgan Stanley', 'Myntra', 'Okta', 'PolicyBazaar', 'CRED', 'BrowserStack', 'American Express'].
5. **How many actual internships were discovered?** `openroles`: 10 valid internship postings; `strata-harvest`: 0 valid internship postings.
6. **How many relevant India opportunities were discovered?** `openroles`: 60 India-located valid jobs (1 matching candidate internship/grad/fresher + tech track); `strata-harvest`: 0 India-located valid jobs (0 matching candidate track).
7. **How many results were manually validated?** `openroles`: 25 sampled jobs; `strata-harvest`: 0 sampled jobs.
8. **What was the false-positive rate in the validated sample?** `openroles`: 0.0; `strata-harvest`: None.
9. **Which library is suitable for production integration?** `LIMITED_INTEGRATION` — `openroles` has zero external runtime dependencies, strict `robots.txt` + `Retry-After` compliance, and deterministic Ashby/Workday/Polymer/JSON-LD readers, whereas `strata-harvest` relies heavily on optional LLM/stealth/browser extras for non-API boards.
10. **Which specific components should be integrated?** Adopt/port specific deterministic ATS readers (Ashby public posting API, Workday CXS API with strict robots/paging caps, Polymer API, and `job-boards.eu.greenhouse.io` pattern support) directly into Intern Tracker's `ConnectorRegistry` rather than handing orchestration or DB state over to an external scraper.
11. **What are the operational and licensing risks?** Both packages are MIT-licensed (`openroles` 0.5.1, `strata-harvest` 0.1.11). Operational risks include undocumented Workday CXS endpoints changing without notice, `strata-harvest` tier-2/3 stealth escalation patterns (`curl_cffi`/`scrapling`) if extras are enabled, and `strata-harvest` returning 0 jobs on stub/JS boards without LLM fallback.
12. **Is LLM fallback worth its cost?** No for initial ATS discovery/structured boards (benchmark ran with LLM disabled: $0.00 cost, 0 LLM calls). LLM extraction sends raw company HTML to external model APIs and risks hallucinated fields unless strictly post-validated.
13. **Which failures still require manual investigation?** HTTP 403/CAPTCHA-gated portals, JS-rendered SPAs without public sitemaps/APIs, and companies whose careers page could not be verified from the corporate homepage still require manual portal verification.
