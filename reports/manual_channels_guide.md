# Workday Tiered Cadence & Manual-Only Channels Playbook

Updated: `2026-12-19`

## 1. Workday Low-Volume Modes (Implemented in `WorkdayConnector` / `scripts/discover_jobs.py`)

Workday's edge WAF (`wd1`, `wd3`, `wd5`, `wd103`) currently returns `HTTP 429` even on `/robots.txt` and `/sitemap.xml` when bursts hit shared cluster IPs. Once cooldowns clear, use the three low-volume modes in rotation:

```powershell
# 1) Single-GET siteMap.xml + India-URL filter + JSON-LD JobPosting detail (verified on wd108 Postman & wd504 Walmart)
python scripts/discover_jobs.py discover-company --company "Postman" --workday-sitemap --persist

# 2) Incremental CXS sync (stops paging as soon as a full page matches stored external_path rows)
python scripts/discover_jobs.py discover-company --company "Walmart Global Tech" --workday-incremental --persist

# 3) Lightweight intern/graduate listing-only search (no per-job detail requests)
python scripts/discover_jobs.py discover-company --company "Target in India" --workday-fast --persist
```

### Recommended Tiered Cadence (Spread Across the Day)
- **Tier 1 (Active Internship / Early-Career Workday Boards):** Run `--workday-incremental` once daily, **max 1–2 tenants per cluster per hour**.
- **Tier 2 (Quiet / Experienced-Heavy Workday Boards):** Run `--workday-sitemap` or `--workday-fast` every **7–14 days**.
- **Weekly Full Audit:** At most 1 full CXS sync per week per tenant when cooldowns are clear.

---

## 2. Public In-House `MANUAL_ONLY` Portals (`changedetection.io` / Visualping)

All 13 public HTTP 200 in-house/WordPress portals probed on `2026-12-19` (including `Kissflow`'s `sitemap.xml` with 79 URLs) returned no `JobPosting` JSON-LD and no public ATS links. Import [changedetection_urls.txt](changedetection_urls.txt) directly into self-hosted `changedetection.io` or Visualping to receive diffs when new roles post.

*(Excluded from auto-polling: `BNP Paribas` returned `HTTP 403`; `Darwinbox`, `TurboHire`, `iCIMS`, `RippleHire`, `Rippling`, `Gem`, `IBM`, `Meta`, and `Scaler` remain strictly `MANUAL_ONLY`.)*

---

## 3. Hard-Gated Big Names & Highest-Value Student Channels

Per [AGENTS.md](../AGENTS.md), third-party job aggregators (e.g., Adzuna, Jooble, LinkedIn, Naukri, Internshala) must **not** be wired as official ATS endpoints. Use them cleanly as **user-owned alert/outreach channels**:
1. **Email Alerts (Gmail Labels):** Set up official job alerts on LinkedIn, Naukri, Internshala, Meta, IBM, AMD, Flipkart, and Zepto routed to one Gmail label (`job-alerts`).
2. **Direct High-Conversion Channels:** College placement cell drives, employee referrals, and concise recruiter outreach (often outperforming cold ATS applications).
3. **Optional Future Extension:** If you want Adzuna/Jooble or Gmail alerts stored inside SQLite later, add a separate `secondary_job_leads` table clearly tagged `source_trust = 'SECONDARY_ALERT'` so official ATS tables stay 100% pure.
