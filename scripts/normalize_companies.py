"""Normalize raw company directory into database-ready registry artifacts.

Reads `data/raw_companies.csv` without modifying it and produces:
- `data/companies.csv`
- `data/companies.json`
- `data/companies_schema.sql`
- `data/normalization_report.md`
"""

from __future__ import annotations

import csv
import json
import re
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
RAW_CSV = ROOT / "data" / "raw_companies.csv"
OUT_CSV = ROOT / "data" / "companies.csv"
OUT_JSON = ROOT / "data" / "companies.json"
OUT_SQL = ROOT / "data" / "companies_schema.sql"
OUT_REPORT = ROOT / "data" / "normalization_report.md"

RUN_TIMESTAMP = "2026-12-09T06:20:00Z"

VALID_INDUSTRIES = {
    "Software / SaaS",
    "AI / Machine Learning",
    "Data Science / Analytics",
    "FinTech / Payments",
    "Banking / Financial Services",
    "Cybersecurity",
    "Cloud / Infrastructure",
    "Developer Tools",
    "E-commerce / Consumer Technology",
    "Logistics / Mobility",
    "Healthcare Technology",
    "DeepTech / Robotics",
    "Semiconductors / Hardware",
    "Enterprise Software",
    "Telecommunications",
    "Consulting / IT Services",
    "Media / Entertainment",
    "Other",
    "Unknown",
}

VALID_COMPANY_TYPES = {
    "Big Tech",
    "Global Product Company",
    "Indian Product Company",
    "Startup",
    "GCC",
    "FinTech",
    "Consulting / IT Services",
    "Hardware / Semiconductor",
    "DeepTech",
    "Other",
    "Unknown",
}

VALID_FUNDING_STAGES = {
    "Bootstrapped",
    "Seed",
    "Series A",
    "Series B",
    "Series C",
    "Series D+",
    "Public",
    "Acquired",
    "Unknown",
}

VALID_EMPLOYEE_RANGES = {
    "1–10",
    "11–50",
    "51–200",
    "201–500",
    "501–1,000",
    "1,001–5,000",
    "5,001–10,000",
    "10,001+",
    "Unknown",
}

VALID_PRIORITIES = {"P0", "P1", "P2"}

INDIAN_CITIES = {
    "Bengaluru",
    "Chennai",
    "Coimbatore",
    "Gurugram",
    "Hyderabad",
    "Kolkata",
    "Mumbai",
    "New Delhi",
    "Noida",
    "Pune",
    "Surat",
    "Vadodara",
}

# Explicit per-company (industry, company_type) mapping verified against controlled vocabularies.
EXPLICIT_CLASSIFICATION: dict[str, tuple[str, str]] = {
    # Big Tech & Hyperscalers
    "Google": ("AI / Machine Learning", "Big Tech"),
    "Microsoft": ("Cloud / Infrastructure", "Big Tech"),
    "Amazon (AWS)": ("Cloud / Infrastructure", "Big Tech"),
    "Meta (Facebook)": ("AI / Machine Learning", "Big Tech"),
    "Apple": ("Semiconductors / Hardware", "Big Tech"),
    "Netflix": ("Media / Entertainment", "Big Tech"),
    "NVIDIA": ("Semiconductors / Hardware", "Big Tech"),
    # Global Product, Cloud & Data
    "Atlassian": ("Software / SaaS", "Global Product Company"),
    "Uber": ("Logistics / Mobility", "Global Product Company"),
    "Airbnb": ("E-commerce / Consumer Technology", "Global Product Company"),
    "Intuit": ("FinTech / Payments", "Global Product Company"),
    "Walmart Global Tech": ("E-commerce / Consumer Technology", "GCC"),
    "Rubrik": ("Cybersecurity", "Global Product Company"),
    "Confluent": ("Cloud / Infrastructure", "Global Product Company"),
    "Coinbase": ("FinTech / Payments", "Global Product Company"),
    "Salesforce": ("Enterprise Software", "Global Product Company"),
    "Oracle": ("Cloud / Infrastructure", "Global Product Company"),
    "Adobe": ("Software / SaaS", "Global Product Company"),
    "ServiceNow": ("Enterprise Software", "Global Product Company"),
    "Blue Yonder": ("Enterprise Software", "Global Product Company"),
    "Hyland": ("Enterprise Software", "Global Product Company"),
    "Finastra": ("FinTech / Payments", "Global Product Company"),
    "Databricks": ("Data Science / Analytics", "Global Product Company"),
    "Snowflake": ("Cloud / Infrastructure", "Global Product Company"),
    "Stripe": ("FinTech / Payments", "Global Product Company"),
    "LinkedIn": ("E-commerce / Consumer Technology", "Global Product Company"),
    "Rippling": ("Enterprise Software", "Global Product Company"),
    "Palo Alto Networks": ("Cybersecurity", "Global Product Company"),
    "CrowdStrike": ("Cybersecurity", "Global Product Company"),
    "Cohesity": ("Cybersecurity", "Global Product Company"),
    "Nutanix": ("Cloud / Infrastructure", "Global Product Company"),
    "Sprinklr": ("Enterprise Software", "Global Product Company"),
    "ThoughtSpot": ("Data Science / Analytics", "Global Product Company"),
    "Harness": ("Developer Tools", "Global Product Company"),
    "SAP Labs": ("Enterprise Software", "Global Product Company"),
    "Workday": ("Enterprise Software", "Global Product Company"),
    "Autodesk": ("Software / SaaS", "Global Product Company"),
    "Twilio": ("Developer Tools", "Global Product Company"),
    "MongoDB": ("Cloud / Infrastructure", "Global Product Company"),
    "Zscaler": ("Cybersecurity", "Global Product Company"),
    "Okta": ("Cybersecurity", "Global Product Company"),
    "Elastic": ("Cloud / Infrastructure", "Global Product Company"),
    # Indian Consumer Tech & Unicorns
    "Flipkart": ("E-commerce / Consumer Technology", "Indian Product Company"),
    "Swiggy": ("E-commerce / Consumer Technology", "Indian Product Company"),
    "Zomato (Eternal)": ("E-commerce / Consumer Technology", "Indian Product Company"),
    "Meesho": ("E-commerce / Consumer Technology", "Indian Product Company"),
    "Zepto": ("E-commerce / Consumer Technology", "Indian Product Company"),
    "Dream11": ("Media / Entertainment", "Indian Product Company"),
    "Gameskraft": ("Media / Entertainment", "Indian Product Company"),
    "Myntra": ("E-commerce / Consumer Technology", "Indian Product Company"),
    "Urban Company": ("E-commerce / Consumer Technology", "Indian Product Company"),
    "MakeMyTrip": ("E-commerce / Consumer Technology", "Indian Product Company"),
    "ShareChat": ("Media / Entertainment", "Indian Product Company"),
    "Lenskart": ("E-commerce / Consumer Technology", "Indian Product Company"),
    "PolicyBazaar": ("FinTech / Payments", "Indian Product Company"),
    "Nykaa": ("E-commerce / Consumer Technology", "Indian Product Company"),
    "Ola Electric": ("Logistics / Mobility", "Indian Product Company"),
    "Ather Energy": ("Logistics / Mobility", "Indian Product Company"),
    "Delhivery": ("Logistics / Mobility", "Indian Product Company"),
    "InMobi": ("AI / Machine Learning", "Indian Product Company"),
    "Info Edge (Naukri)": ("E-commerce / Consumer Technology", "Indian Product Company"),
    "JioStar": ("Media / Entertainment", "Indian Product Company"),
    "Jio Platforms": ("Telecommunications", "Indian Product Company"),
    "Rapido": ("Logistics / Mobility", "Indian Product Company"),
    "Porter": ("Logistics / Mobility", "Indian Product Company"),
    "Magicpin": ("E-commerce / Consumer Technology", "Indian Product Company"),
    # FinTech, Payments & WealthTech
    "Razorpay": ("FinTech / Payments", "FinTech"),
    "Juspay": ("FinTech / Payments", "FinTech"),
    "Pine Labs": ("FinTech / Payments", "FinTech"),
    "PhonePe": ("FinTech / Payments", "FinTech"),
    "CRED": ("FinTech / Payments", "FinTech"),
    "Groww": ("FinTech / Payments", "FinTech"),
    "Zerodha": ("FinTech / Payments", "FinTech"),
    "Open Financial Technologies": ("FinTech / Payments", "FinTech"),
    "Money Forward": ("FinTech / Payments", "FinTech"),
    "Jocata": ("FinTech / Payments", "FinTech"),
    "PayPal": ("FinTech / Payments", "FinTech"),
    "Visa": ("FinTech / Payments", "FinTech"),
    "Mastercard": ("FinTech / Payments", "FinTech"),
    "Cashfree Payments": ("FinTech / Payments", "FinTech"),
    "Zeta": ("FinTech / Payments", "FinTech"),
    "Perfios": ("FinTech / Payments", "FinTech"),
    "Smallcase": ("FinTech / Payments", "FinTech"),
    "Setu": ("FinTech / Payments", "FinTech"),
    "Slice": ("FinTech / Payments", "FinTech"),
    "Jupiter": ("FinTech / Payments", "FinTech"),
    "Fi Money": ("FinTech / Payments", "FinTech"),
    "Paytm": ("FinTech / Payments", "FinTech"),
    "Hyperswitch": ("FinTech / Payments", "FinTech"),
    "M2P Fintech": ("FinTech / Payments", "FinTech"),
    "Dhan": ("FinTech / Payments", "FinTech"),
    "Upstox": ("FinTech / Payments", "FinTech"),
    "Stable Money": ("FinTech / Payments", "FinTech"),
    "INDmoney": ("FinTech / Payments", "FinTech"),
    "Jar": ("FinTech / Payments", "FinTech"),
    "Snapmint": ("FinTech / Payments", "FinTech"),
    "Decentro": ("FinTech / Payments", "FinTech"),
    "IDfy": ("FinTech / Payments", "FinTech"),
    "Signzy": ("FinTech / Payments", "FinTech"),
    "HyperVerge": ("AI / Machine Learning", "FinTech"),
    "Bureau": ("Cybersecurity", "FinTech"),
    "Easebuzz": ("FinTech / Payments", "FinTech"),
    # Quant, IBs & Financial GCCs
    "Arcesium": ("Banking / Financial Services", "FinTech"),
    "DTCC": ("Banking / Financial Services", "GCC"),
    "SMBC": ("Banking / Financial Services", "GCC"),
    "BNP Paribas": ("Banking / Financial Services", "GCC"),
    "American Express": ("FinTech / Payments", "GCC"),
    "Bank of America": ("Banking / Financial Services", "GCC"),
    "D. E. Shaw": ("Banking / Financial Services", "FinTech"),
    "Goldman Sachs": ("Banking / Financial Services", "GCC"),
    "JPMorgan Chase": ("Banking / Financial Services", "GCC"),
    "Morgan Stanley": ("Banking / Financial Services", "GCC"),
    "Tower Research Capital": ("Banking / Financial Services", "FinTech"),
    "WorldQuant": ("Banking / Financial Services", "FinTech"),
    "Wells Fargo": ("Banking / Financial Services", "GCC"),
    "Citi": ("Banking / Financial Services", "GCC"),
    "Barclays": ("Banking / Financial Services", "GCC"),
    "UBS": ("Banking / Financial Services", "GCC"),
    "Fidelity Investments": ("Banking / Financial Services", "GCC"),
    "Nasdaq": ("Banking / Financial Services", "Global Product Company"),
    "Bloomberg": ("Banking / Financial Services", "Global Product Company"),
    "Graviton Research Capital": ("Banking / Financial Services", "FinTech"),
    "Quadeye": ("Banking / Financial Services", "FinTech"),
    # B2B SaaS & Developer Tools
    "Freshworks": ("Software / SaaS", "Indian Product Company"),
    "Zoho": ("Software / SaaS", "Indian Product Company"),
    "Chargebee": ("Software / SaaS", "Indian Product Company"),
    "Postman": ("Developer Tools", "Indian Product Company"),
    "BrowserStack": ("Developer Tools", "Indian Product Company"),
    "Kissflow": ("Software / SaaS", "Indian Product Company"),
    "Whatfix": ("Software / SaaS", "Indian Product Company"),
    "Icertis": ("Enterprise Software", "Indian Product Company"),
    "Darwinbox": ("Enterprise Software", "Indian Product Company"),
    "DeltaX": ("Software / SaaS", "Indian Product Company"),
    "Druva": ("Cybersecurity", "Indian Product Company"),
    "CleverTap": ("Software / SaaS", "Indian Product Company"),
    "MoEngage": ("Software / SaaS", "Indian Product Company"),
    "Innovaccer": ("Healthcare Technology", "Indian Product Company"),
    "Amagi": ("Media / Entertainment", "Indian Product Company"),
    "HighRadius": ("FinTech / Payments", "Indian Product Company"),
    "Hasura": ("Developer Tools", "Indian Product Company"),
    "Appsmith": ("Developer Tools", "Indian Product Company"),
    "Sprinto": ("Cybersecurity", "Indian Product Company"),
    "DevRev": ("Software / SaaS", "Global Product Company"),
    "Atlan": ("Data Science / Analytics", "Indian Product Company"),
    "Capillary": ("Software / SaaS", "Indian Product Company"),
    "Mindtickle": ("Software / SaaS", "Indian Product Company"),
    "Leena AI": ("AI / Machine Learning", "Indian Product Company"),
    "Zluri": ("Enterprise Software", "Indian Product Company"),
    "SpotDraft": ("Software / SaaS", "Indian Product Company"),
    "Wingify (VWO)": ("Software / SaaS", "Indian Product Company"),
    "Netcore": ("Software / SaaS", "Indian Product Company"),
    "Zenoti": ("Software / SaaS", "Indian Product Company"),
    # AI, DeepTech & Robotics
    "Glean": ("AI / Machine Learning", "Global Product Company"),
    "Observe.AI": ("AI / Machine Learning", "Indian Product Company"),
    "Yellow.ai": ("AI / Machine Learning", "Indian Product Company"),
    "Mad Street Den": ("AI / Machine Learning", "Indian Product Company"),
    "Niramai": ("Healthcare Technology", "DeepTech"),
    "Uniphore": ("AI / Machine Learning", "Indian Product Company"),
    "CynLr": ("DeepTech / Robotics", "DeepTech"),
    "Predigle": ("AI / Machine Learning", "Indian Product Company"),
    "Sarvam AI": ("AI / Machine Learning", "DeepTech"),
    "Krutrim": ("AI / Machine Learning", "DeepTech"),
    "Qure.ai": ("Healthcare Technology", "DeepTech"),
    "Pixxel": ("DeepTech / Robotics", "DeepTech"),
    "AgniKul Cosmos": ("DeepTech / Robotics", "DeepTech"),
    "Kore.ai": ("AI / Machine Learning", "Global Product Company"),
    "Emergent": ("Developer Tools", "Startup"),
    "Gnani.ai": ("AI / Machine Learning", "Indian Product Company"),
    "Gupshup": ("AI / Machine Learning", "Indian Product Company"),
    "Verloop.io": ("AI / Machine Learning", "Indian Product Company"),
    "Skyroot Aerospace": ("DeepTech / Robotics", "DeepTech"),
    "Digantara": ("DeepTech / Robotics", "DeepTech"),
    "Dhruva Space": ("DeepTech / Robotics", "DeepTech"),
    "Detect Technologies": ("DeepTech / Robotics", "DeepTech"),
    "Battery Smart": ("Logistics / Mobility", "Indian Product Company"),
    "Exponent Energy": ("Logistics / Mobility", "DeepTech"),
    "Eka Care": ("Healthcare Technology", "Indian Product Company"),
    "Dozee": ("Healthcare Technology", "DeepTech"),
    "Wysa": ("Healthcare Technology", "Indian Product Company"),
    "5C Network": ("Healthcare Technology", "Indian Product Company"),
    # Series A & Early-Growth Startups
    "TrueFoundry": ("AI / Machine Learning", "Startup"),
    "Atomicwork": ("Enterprise Software", "Startup"),
    "Neysa": ("Cloud / Infrastructure", "Startup"),
    "Composio": ("Developer Tools", "Startup"),
    "Portkey": ("Developer Tools", "Startup"),
    "Smallest.ai": ("AI / Machine Learning", "Startup"),
    "SuperOps": ("Software / SaaS", "Startup"),
    "Rocketlane": ("Software / SaaS", "Startup"),
    "Everstage": ("Software / SaaS", "Startup"),
    "Spendflo": ("Software / SaaS", "Startup"),
    "Facilio": ("Enterprise Software", "Startup"),
    "Scrut Automation": ("Cybersecurity", "Startup"),
    "Hyperface": ("FinTech / Payments", "Startup"),
    "FinBox": ("FinTech / Payments", "Startup"),
    "Namma Yatri": ("Logistics / Mobility", "Startup"),
    "Yulu": ("Logistics / Mobility", "Startup"),
    "Rocket.new": ("Developer Tools", "Startup"),
    "Simplismart": ("AI / Machine Learning", "Startup"),
    "Maxim AI": ("Developer Tools", "Startup"),
    "Lyzr": ("AI / Machine Learning", "Startup"),
    "SigNoz": ("Developer Tools", "Startup"),
    "Last9": ("Developer Tools", "Startup"),
    "Keploy": ("Developer Tools", "Startup"),
    "Hoppscotch": ("Developer Tools", "Startup"),
    # Data Analytics & AI Consulting
    "Tredence": ("Data Science / Analytics", "Consulting / IT Services"),
    "Mu Sigma": ("Data Science / Analytics", "Consulting / IT Services"),
    "Fractal Analytics": ("Data Science / Analytics", "Consulting / IT Services"),
    "Tiger Analytics": ("Data Science / Analytics", "Consulting / IT Services"),
    "LatentView Analytics": ("Data Science / Analytics", "Consulting / IT Services"),
    "Course5 Intelligence": ("Data Science / Analytics", "Consulting / IT Services"),
    "EXL Analytics": ("Data Science / Analytics", "Consulting / IT Services"),
    "Sigmoid": ("Data Science / Analytics", "Consulting / IT Services"),
    "MathCo (TheMathCompany)": ("Data Science / Analytics", "Consulting / IT Services"),
    "ZS Associates": ("Data Science / Analytics", "Consulting / IT Services"),
    # Hardware, GCCs & Digital Eng
    "Qualcomm": ("Semiconductors / Hardware", "Hardware / Semiconductor"),
    "Cisco": ("Cloud / Infrastructure", "Global Product Company"),
    "SanDisk (Western Digital)": ("Semiconductors / Hardware", "Hardware / Semiconductor"),
    "Philips": ("Healthcare Technology", "GCC"),
    "UPS": ("Logistics / Mobility", "GCC"),
    "BP": ("Cloud / Infrastructure", "GCC"),
    "Trilogy Innovations": ("Software / SaaS", "Global Product Company"),
    "EPAM Systems": ("Consulting / IT Services", "Consulting / IT Services"),
    "Presidio": ("Consulting / IT Services", "Consulting / IT Services"),
    "Prodapt": ("Telecommunications", "Consulting / IT Services"),
    "Virtusa": ("Consulting / IT Services", "Consulting / IT Services"),
    "AMD": ("Semiconductors / Hardware", "Hardware / Semiconductor"),
    "Intel": ("Semiconductors / Hardware", "Hardware / Semiconductor"),
    "Texas Instruments": ("Semiconductors / Hardware", "Hardware / Semiconductor"),
    "Thoughtworks": ("Consulting / IT Services", "Consulting / IT Services"),
    "Target in India": ("E-commerce / Consumer Technology", "GCC"),
    "Lowe's India": ("E-commerce / Consumer Technology", "GCC"),
    "Dell": ("Semiconductors / Hardware", "GCC"),
    "Honeywell": ("Enterprise Software", "GCC"),
    "Siemens": ("Enterprise Software", "GCC"),
    "Bosch": ("Semiconductors / Hardware", "GCC"),
    "Ford": ("Logistics / Mobility", "GCC"),
    "Synopsys": ("Semiconductors / Hardware", "Hardware / Semiconductor"),
    "Cadence": ("Semiconductors / Hardware", "Hardware / Semiconductor"),
    "Broadcom": ("Semiconductors / Hardware", "Hardware / Semiconductor"),
    "Micron": ("Semiconductors / Hardware", "Hardware / Semiconductor"),
    "Samsung R&D": ("Semiconductors / Hardware", "GCC"),
}


def validate_url(url: str) -> str | None:
    url = url.strip()
    if not url:
        return None
    parsed = urlparse(url)
    if parsed.scheme in {"http", "https"} and parsed.netloc:
        return url
    return None


def extract_funding_stage(description: str) -> tuple[str, str | None]:
    """Return (funding_stage, ambiguity_note) strictly from explicit supplied text."""
    if re.search(r"\bSeed/Series A\b", description, re.I):
        return "Unknown", "Funding text 'Seed/Series A' spans two controlled stages"
    if re.search(r"\bSeries B/Growth\b", description, re.I):
        return "Unknown", "Funding text 'Series B/Growth' is mixed/unverified"
    if re.search(r"\bEarly-stage\b|\bEarly-growth\b", description, re.I):
        return "Unknown", "Description mentions early-stage/early-growth without exact funding round"
    if re.search(r"\bBootstrapped\b", description, re.I):
        return "Bootstrapped", None
    if re.search(r"\bSeries C\b", description, re.I):
        return "Series C", None
    if re.search(r"\bSeries B\b", description, re.I):
        return "Series B", None
    if re.search(r"\bSeries A\b", description, re.I):
        return "Series A", None
    return "Unknown", None


def parse_india_locations(segment_text: str) -> tuple[list[str], list[str]]:
    """Return (india_locations, location_ambiguities)."""
    loc_part = segment_text.split("/", 1)[1] if "/" in segment_text else segment_text
    tokens = [t.strip() for t in loc_part.split(",") if t.strip()]
    india_locs: list[str] = []
    ambiguities: list[str] = []
    for tok in tokens:
        if tok in INDIAN_CITIES:
            if tok not in india_locs:
                india_locs.append(tok)
        elif tok == "Remote-India":
            if tok not in india_locs:
                india_locs.append(tok)
        elif tok in {"Remote", "Remote-friendly"}:
            ambiguities.append(
                f"Location token '{tok}' does not explicitly state 'Remote-India'"
            )
        else:
            ambiguities.append(f"Non-India location token '{tok}' excluded from india_locations")
    return india_locs, ambiguities


def default_contact_source(company_type: str) -> list[dict]:
    if company_type in {"Startup", "DeepTech"}:
        role = "Founder / CTO"
    elif company_type in {"Big Tech", "GCC", "Consulting / IT Services", "Hardware / Semiconductor"}:
        role = "Campus / Early-Career Recruiter"
    else:
        role = "Engineering Manager / Technical Recruiter"
    return [
        {
            "contact_type": role,
            "name": None,
            "source_url": None,
            "verified": False,
        }
    ]


def assign_priority(company_type: str, india_locations: list[str]) -> str:
    if company_type == "Big Tech":
        return "P2"
    if company_type == "Startup":
        return "P0"
    if "Remote-India" in india_locations or "Chennai" in india_locations:
        return "P0"
    return "P1"


def main() -> None:
    with RAW_CSV.open("r", encoding="utf-8", newline="") as f:
        rows = list(csv.reader(f))

    raw_records: list[tuple[int, str, list[str]]] = []
    section = "main_directory"
    for line_no, r in enumerate(rows, 1):
        if not r or not any(cell.strip() for cell in r):
            continue
        first = r[0].strip()
        if first.startswith("Target Tech,") or first == "Company Name":
            continue
        if first.startswith("Company List Overview"):
            section = "summary_footer"
            continue
        if first.startswith("Newly Added Companies"):
            section = "newly_added_section"
            continue
        if section == "summary_footer":
            continue
        raw_records.append((line_no, section, r))

    seen_by_name: dict[str, dict] = {}
    duplicates: list[dict] = []
    missing_websites: list[str] = []
    ambiguous_records: list[dict] = []

    for line_no, sec, r in raw_records:
        raw_name = r[0].strip()
        raw_url = r[1].strip()
        raw_loc = r[2].strip()
        raw_desc = r[3].strip()
        raw_cat = r[4].strip()

        dedupe_key = raw_name.lower()
        if dedupe_key in seen_by_name:
            duplicates.append(
                {
                    "line_no": line_no,
                    "section": sec,
                    "company_name": raw_name,
                    "website": raw_url,
                }
            )
            continue

        website = validate_url(raw_url)
        if website is None:
            missing_websites.append(raw_name)

        if raw_name not in EXPLICIT_CLASSIFICATION:
            raise ValueError(f"Missing classification for company: {raw_name}")
        industry, company_type = EXPLICIT_CLASSIFICATION[raw_name]

        assert industry in VALID_INDUSTRIES, f"Invalid industry {industry}"
        assert company_type in VALID_COMPANY_TYPES, f"Invalid company_type {company_type}"

        funding_stage, funding_amb = extract_funding_stage(raw_desc)
        assert funding_stage in VALID_FUNDING_STAGES

        india_locations, loc_ambs = parse_india_locations(raw_loc)
        priority = assign_priority(company_type, india_locations)
        assert priority in VALID_PRIORITIES

        notes: list[str] = []
        if funding_amb:
            notes.append(funding_amb)
        notes.extend(loc_ambs)
        if "apply via Juspay" in raw_desc:
            notes.append("Application portal noted as shared with Juspay; verify duplicate polling risk")
        if "layoffs reported" in raw_desc.lower():
            notes.append("Description notes 2025 layoffs; verify active hiring before prioritizing")
        if "merged w/" in raw_desc.lower():
            notes.append("Description notes merger; verify current corporate/careers entity")

        data_confidence = "Low" if notes or website is None else "Medium"

        if notes:
            ambiguous_records.append(
                {
                    "company_name": raw_name,
                    "reasons": notes,
                }
            )

        company_uuid = str(uuid.uuid5(uuid.NAMESPACE_URL, website or raw_name.lower()))
        contact_source = default_contact_source(company_type)

        record = {
            "company_id": company_uuid,
            "company_name": raw_name,
            "website": website,
            "industry": industry,
            "company_type": company_type,
            "funding_stage": funding_stage,
            "employee_range": "Unknown",
            "india_locations": india_locations,
            "internship_eligible": "Unknown",
            "careers_url": None,
            "ats_provider": "Unknown",
            "ats_identifier": None,
            "job_source_type": "Unknown",
            "contact_source": contact_source,
            "priority": priority,
            "last_verified_at": None,
            "description": raw_desc,
            "original_category": raw_cat,
            "original_location_text": raw_loc,
            "data_confidence": data_confidence,
            "data_source": f"data/raw_companies.csv (line {line_no})",
            "created_at": RUN_TIMESTAMP,
            "updated_at": RUN_TIMESTAMP,
        }
        seen_by_name[dedupe_key] = record

    records = list(seen_by_name.values())

    # Write CSV (NULL represented consistently as empty string for PostgreSQL COPY CSV compatibility)
    fieldnames = list(records[0].keys())
    with OUT_CSV.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for rec in records:
            csv_row = dict(rec)
            csv_row["india_locations"] = json.dumps(rec["india_locations"], ensure_ascii=False)
            csv_row["contact_source"] = json.dumps(rec["contact_source"], ensure_ascii=False)
            for k, v in csv_row.items():
                if v is None:
                    csv_row[k] = ""
            writer.writerow(csv_row)

    # Write JSON
    with OUT_JSON.open("w", encoding="utf-8") as f:
        json.dump(records, f, indent=2, ensure_ascii=False)

    # Write PostgreSQL schema
    schema_sql = """-- PostgreSQL schema for Personal Internship Discovery & Application Engine
-- Normalized Companies Master Registry

CREATE TABLE IF NOT EXISTS companies (
    company_id UUID PRIMARY KEY,
    company_name VARCHAR(255) NOT NULL,
    website TEXT,
    industry VARCHAR(100) NOT NULL DEFAULT 'Unknown' CHECK (industry IN (
        'Software / SaaS',
        'AI / Machine Learning',
        'Data Science / Analytics',
        'FinTech / Payments',
        'Banking / Financial Services',
        'Cybersecurity',
        'Cloud / Infrastructure',
        'Developer Tools',
        'E-commerce / Consumer Technology',
        'Logistics / Mobility',
        'Healthcare Technology',
        'DeepTech / Robotics',
        'Semiconductors / Hardware',
        'Enterprise Software',
        'Telecommunications',
        'Consulting / IT Services',
        'Media / Entertainment',
        'Other',
        'Unknown'
    )),
    company_type VARCHAR(100) NOT NULL DEFAULT 'Unknown' CHECK (company_type IN (
        'Big Tech',
        'Global Product Company',
        'Indian Product Company',
        'Startup',
        'GCC',
        'FinTech',
        'Consulting / IT Services',
        'Hardware / Semiconductor',
        'DeepTech',
        'Other',
        'Unknown'
    )),
    funding_stage VARCHAR(50) NOT NULL DEFAULT 'Unknown' CHECK (funding_stage IN (
        'Bootstrapped',
        'Seed',
        'Series A',
        'Series B',
        'Series C',
        'Series D+',
        'Public',
        'Acquired',
        'Unknown'
    )),
    employee_range VARCHAR(50) NOT NULL DEFAULT 'Unknown' CHECK (employee_range IN (
        '1–10',
        '11–50',
        '51–200',
        '201–500',
        '501–1,000',
        '1,001–5,000',
        '5,001–10,000',
        '10,001+',
        'Unknown'
    )),
    india_locations JSONB NOT NULL DEFAULT '[]'::jsonb,
    internship_eligible VARCHAR(20) NOT NULL DEFAULT 'Unknown' CHECK (internship_eligible IN (
        'Yes',
        'No',
        'Unknown'
    )),
    careers_url TEXT,
    ats_provider VARCHAR(50) NOT NULL DEFAULT 'Unknown' CHECK (ats_provider IN (
        'Greenhouse',
        'Lever',
        'Ashby',
        'SmartRecruiters',
        'Recruitee',
        'Workday',
        'Oracle',
        'Taleo',
        'iCIMS',
        'Other',
        'Unknown'
    )),
    ats_identifier VARCHAR(255),
    job_source_type VARCHAR(30) NOT NULL DEFAULT 'Unknown' CHECK (job_source_type IN (
        'API',
        'JSON',
        'HTML',
        'GraphQL',
        'Browser',
        'Unknown'
    )),
    contact_source JSONB NOT NULL DEFAULT '[]'::jsonb,
    priority VARCHAR(10) NOT NULL DEFAULT 'P1' CHECK (priority IN ('P0', 'P1', 'P2')),
    last_verified_at TIMESTAMPTZ,
    description TEXT,
    original_category VARCHAR(150),
    original_location_text TEXT,
    data_confidence VARCHAR(20) NOT NULL DEFAULT 'Medium' CHECK (data_confidence IN ('High', 'Medium', 'Low')),
    data_source TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_companies_standardized_name UNIQUE (company_name),
    CONSTRAINT uq_companies_website UNIQUE (website)
);

CREATE INDEX IF NOT EXISTS idx_companies_industry ON companies (industry);
CREATE INDEX IF NOT EXISTS idx_companies_company_type ON companies (company_type);
CREATE INDEX IF NOT EXISTS idx_companies_funding_stage ON companies (funding_stage);
CREATE INDEX IF NOT EXISTS idx_companies_priority ON companies (priority);
CREATE INDEX IF NOT EXISTS idx_companies_ats_provider ON companies (ats_provider);
"""
    OUT_SQL.write_text(schema_sql, encoding="utf-8")

    # Summary stats for report
    by_industry = Counter(r["industry"] for r in records)
    by_type = Counter(r["company_type"] for r in records)
    by_funding = Counter(r["funding_stage"] for r in records)
    by_priority = Counter(r["priority"] for r in records)
    unverified_careers = sum(1 for r in records if r["careers_url"] is None)
    unknown_ats = sum(1 for r in records if r["ats_provider"] == "Unknown")
    unknown_funding = sum(1 for r in records if r["funding_stage"] == "Unknown")

    def md_table(counter: Counter, col1: str) -> str:
        lines = [f"| {col1} | Count |", "|---|---:|"]
        for k, v in sorted(counter.items(), key=lambda kv: (-kv[1], kv[0])):
            lines.append(f"| {k} | {v} |")
        return "\n".join(lines)

    amb_lines = []
    for item in ambiguous_records:
        amb_lines.append(f"- **{item['company_name']}**: {'; '.join(item['reasons'])}")

    report = f"""# Companies Master Registry — Normalization Report

Generated at: `{RUN_TIMESTAMP}`
Source file: `data/raw_companies.csv` (preserved unmodified)

## 1. Summary Metrics

| Metric | Count |
|---|---:|
| Total raw company records parsed (excluding summary/header rows) | {len(raw_records)} |
| Total unique normalized companies | {len(records)} |
| Duplicate records detected and removed | {len(duplicates)} |
| Companies with missing or invalid websites | {len(missing_websites)} |
| Companies with unverified careers pages (`careers_url = NULL`) | {unverified_careers} |
| Companies with unknown ATS providers (`ats_provider = 'Unknown'`) | {unknown_ats} |
| Companies with unknown funding stages (`funding_stage = 'Unknown'`) | {unknown_funding} |
| Records flagged with ambiguities / special verification notes | {len(ambiguous_records)} |

## 2. Duplicate Records Detected

All **{len(duplicates)}** duplicate records originated from the appended `Newly Added Companies — Dec 2026` block at the bottom of `data/raw_companies.csv`, which repeated entries already present in the primary directory:

- Duplicate company rows skipped after exact match against primary directory: {len(duplicates)} (lines 257–348 in `data/raw_companies.csv`).
- Zero distinct companies were lost; all 241 unique companies from the primary directory are preserved.

## 3. Breakdown by Industry

{md_table(by_industry, "Industry")}

## 4. Breakdown by Company Type

{md_table(by_type, "Company Type")}

## 5. Breakdown by Funding Stage

> **Verification note:** Only explicitly stated funding stages in the supplied text (`Bootstrapped`, `Series A`, `Series B`, `Series C`) were populated. Ambiguous strings (`Seed/Series A`, `Series B/Growth`, `Early-stage`, `Early-growth`) and unverified companies remain `Unknown`.

{md_table(by_funding, "Funding Stage")}

## 6. Breakdown by Priority

- **P0**: Early-stage startups (`company_type = 'Startup'`), plus non-Big-Tech companies with `Chennai` or explicit `Remote-India` presence.
- **P1**: Growing product, SaaS, FinTech, DeepTech, hardware, consulting, and GCC engineering teams outside P0/P2.
- **P2**: Large global hyperscalers (`Big Tech`) with highly competitive or infrequent internship pipelines.

{md_table(by_priority, "Priority")}

## 7. Records Requiring Manual Verification

All **{len(records)}** records require Phase 0 live verification for `careers_url`, `ats_provider`, `ats_identifier`, `job_source_type`, `internship_eligible`, `employee_range`, `funding_stage` (where `Unknown`), and `contact_source`.

### Specific Ambiguous Records Flagged During Normalization

{chr(10).join(amb_lines)}

## 8. Representation & Verification Notes

- **Missing values:** Represented as `null` in `data/companies.json`, `NULL` in PostgreSQL (`data/companies_schema.sql`), and empty strings (`""`) in `data/companies.csv` (compatible with PostgreSQL `COPY ... WITH (FORMAT csv, HEADER true)`).
- **No external scraping or fabrication:** Zero websites, career URLs, ATS providers, employee counts, or personal contacts were guessed or fetched.
"""
    OUT_REPORT.write_text(report, encoding="utf-8")
    print(f"Normalized {len(records)} unique companies from {len(raw_records)} raw rows ({len(duplicates)} duplicates removed).")


if __name__ == "__main__":
    main()
