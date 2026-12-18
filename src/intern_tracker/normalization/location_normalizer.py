"""Location, workplace type, and geographic remote eligibility normalization."""

from __future__ import annotations

import re

from intern_tracker.normalization.schemas import (
    FieldProvenance,
    NormalizedLocation,
    ProvenanceSourceType,
    RemoteEligibility,
    WorkplaceType,
)

INDIAN_CITY_MAP: dict[str, tuple[str, str]] = {
    "bengaluru": ("Bengaluru", "Karnataka"),
    "bangalore": ("Bengaluru", "Karnataka"),
    "chennai": ("Chennai", "Tamil Nadu"),
    "madras": ("Chennai", "Tamil Nadu"),
    "hyderabad": ("Hyderabad", "Telangana"),
    "mumbai": ("Mumbai", "Maharashtra"),
    "bombay": ("Mumbai", "Maharashtra"),
    "pune": ("Pune", "Maharashtra"),
    "gurugram": ("Gurugram", "Haryana"),
    "gurgaon": ("Gurugram", "Haryana"),
    "noida": ("Noida", "Uttar Pradesh"),
    "new delhi": ("New Delhi", "Delhi"),
    "delhi": ("New Delhi", "Delhi"),
    "kolkata": ("Kolkata", "West Bengal"),
    "calcutta": ("Kolkata", "West Bengal"),
    "coimbatore": ("Coimbatore", "Tamil Nadu"),
    "ahmedabad": ("Ahmedabad", "Gujarat"),
    "jaipur": ("Jaipur", "Rajasthan"),
    "surat": ("Surat", "Gujarat"),
    "vadodara": ("Vadodara", "Gujarat"),
    "kochi": ("Kochi", "Kerala"),
    "cochin": ("Kochi", "Kerala"),
    "thiruvananthapuram": ("Thiruvananthapuram", "Kerala"),
    "trivandrum": ("Thiruvananthapuram", "Kerala"),
    "chandigarh": ("Chandigarh", "Chandigarh"),
    "mohali": ("Mohali", "Punjab"),
    "indore": ("Indore", "Madhya Pradesh"),
    "nagpur": ("Nagpur", "Maharashtra"),
    "bhubaneswar": ("Bhubaneswar", "Odisha"),
    "mysuru": ("Mysuru", "Karnataka"),
    "mysore": ("Mysuru", "Karnataka"),
    "visakhapatnam": ("Visakhapatnam", "Andhra Pradesh"),
    "vizag": ("Visakhapatnam", "Andhra Pradesh"),
    "lucknow": ("Lucknow", "Uttar Pradesh"),
}

NON_INDIA_COUNTRIES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(?:us only|u\.s\.|usa|united states)\b", re.I), "United States"),
    (re.compile(r"\b(?:uk|united kingdom)\b", re.I), "United Kingdom"),
    (re.compile(r"\b(?:canada)\b", re.I), "Canada"),
    (re.compile(r"\b(?:singapore)\b", re.I), "Singapore"),
    (re.compile(r"\b(?:malaysia)\b", re.I), "Malaysia"),
    (re.compile(r"\b(?:australia)\b", re.I), "Australia"),
    (re.compile(r"\b(?:germany)\b", re.I), "Germany"),
    (re.compile(r"\b(?:ireland)\b", re.I), "Ireland"),
    (re.compile(r"\b(?:netherlands)\b", re.I), "Netherlands"),
    (re.compile(r"\b(?:france)\b", re.I), "France"),
    (re.compile(r"\b(?:japan)\b", re.I), "Japan"),
    (re.compile(r"\b(?:uae|united arab emirates)\b", re.I), "United Arab Emirates"),
    (re.compile(r"\b(?:israel)\b", re.I), "Israel"),
    (re.compile(r"\b(?:poland)\b", re.I), "Poland"),
    (re.compile(r"\b(?:brazil)\b", re.I), "Brazil"),
    (re.compile(r"\b(?:mexico)\b", re.I), "Mexico"),
    (re.compile(r"\b(?:taiwan)\b", re.I), "Taiwan"),
    (re.compile(r"\b(?:south korea)\b", re.I), "South Korea"),
    (re.compile(r"\b(?:emea|europe|eu only|north america|americas|latam|apac)\b", re.I), "Region Restricted"),
]

REMOTE_INDIA_RX = re.compile(
    r"(?:remote[\s\-–/,:()]+india|india[\s\-–/,:()]+remote|work from home[\s\-–/,:()]+india)",
    re.I,
)
WORLDWIDE_REMOTE_RX = re.compile(
    r"\b(?:remote[\s\-–/,:()]+(?:worldwide|global|anywhere)|global remote|work from anywhere)\b",
    re.I,
)
HYBRID_RX = re.compile(r"\bhybrid\b", re.I)
ONSITE_RX = re.compile(r"\b(?:on[- ]?site|in[- ]?office|in[- ]?person)\b", re.I)
REMOTE_RX = re.compile(r"\b(?:remote|work from home|wfh)\b", re.I)


def normalize_location(
    raw_location: str | None,
    description_text: str = "",
    raw_workplace: str | None = None,
) -> tuple[NormalizedLocation, dict[str, FieldProvenance]]:
    """Normalize location while strictly separating workplace_type from remote_eligibility."""
    loc_text = (raw_location or "").strip()
    workplace_input = (raw_workplace or "").strip()
    combined_loc = f"{loc_text} {workplace_input}".strip()
    provenance: dict[str, FieldProvenance] = {}

    if not combined_loc and not description_text:
        return NormalizedLocation(original_location=raw_location), {
            "location": FieldProvenance(
                value=None,
                source_type=ProvenanceSourceType.UNKNOWN,
                evidence=None,
                reason="Location and workplace fields missing",
            ),
            "workplace_type": FieldProvenance(
                value=WorkplaceType.UNKNOWN.value,
                source_type=ProvenanceSourceType.UNKNOWN,
                evidence=None,
                reason="No workplace evidence supplied",
            ),
            "remote_eligibility": FieldProvenance(
                value=RemoteEligibility.UNKNOWN.value,
                source_type=ProvenanceSourceType.UNKNOWN,
                evidence=None,
                reason="No remote eligibility evidence supplied",
            ),
        }

    # 1. Extract City / State / Country conservatively
    city: str | None = None
    state_region: str | None = None
    country: str | None = None

    lower_loc = combined_loc.lower()
    matched_city_hits: list[tuple[int, str, str]] = []
    for alias, (std_city, std_state) in sorted(
        INDIAN_CITY_MAP.items(), key=lambda kv: len(kv[0]), reverse=True
    ):
        for m in re.finditer(rf"\b{re.escape(alias)}\b", lower_loc):
            matched_city_hits.append((m.start(), std_city, std_state))

    matched_city_hits.sort(key=lambda item: item[0])
    seen_cities: list[str] = []
    seen_states: list[str] = []
    for _, std_city, std_state in matched_city_hits:
        if std_city not in seen_cities:
            seen_cities.append(std_city)
        if std_state not in seen_states:
            seen_states.append(std_state)

    if seen_cities:
        city = ", ".join(seen_cities)
        state_region = ", ".join(seen_states)
        country = "India"

    if country is None and re.search(r"\bindia\b", lower_loc):
        country = "India"

    if country is None:
        for pat, cname in NON_INDIA_COUNTRIES:
            if pat.search(combined_loc):
                country = cname if cname != "Region Restricted" else None
                if cname == "Region Restricted" and state_region is None:
                    state_region = pat.search(combined_loc).group(0)  # type: ignore[union-attr]
                break

    if city or country:
        cities_explicit = bool(seen_cities) and all(c.lower() in lower_loc for c in seen_cities)
        country_explicit = bool(country) and country.lower() in lower_loc
        provenance["location"] = FieldProvenance(
            value={"city": city, "state_region": state_region, "country": country},
            source_type=ProvenanceSourceType.EXPLICIT
            if (cities_explicit or country_explicit)
            else ProvenanceSourceType.INFERRED,
            evidence=loc_text or workplace_input,
            reason="Extracted city/region/country from supplied location string",
        )
    else:
        provenance["location"] = FieldProvenance(
            value=None,
            source_type=ProvenanceSourceType.UNKNOWN,
            evidence=loc_text or None,
            reason="No recognizable city or country in supplied location",
        )

    # 2. Workplace type (HYBRID checked before REMOTE so 'Hybrid / Remote' is not treated as fully remote)
    workplace_type = WorkplaceType.UNKNOWN
    if HYBRID_RX.search(combined_loc) or (not combined_loc and HYBRID_RX.search(description_text)):
        workplace_type = WorkplaceType.HYBRID
        provenance["workplace_type"] = FieldProvenance(
            value=WorkplaceType.HYBRID.value,
            source_type=ProvenanceSourceType.EXPLICIT,
            evidence=combined_loc or "description",
            reason="Explicit hybrid workplace indicator",
        )
    elif ONSITE_RX.search(combined_loc) or (not combined_loc and ONSITE_RX.search(description_text)):
        workplace_type = WorkplaceType.ONSITE
        provenance["workplace_type"] = FieldProvenance(
            value=WorkplaceType.ONSITE.value,
            source_type=ProvenanceSourceType.EXPLICIT,
            evidence=combined_loc or "description",
            reason="Explicit onsite/in-office indicator",
        )
    elif REMOTE_RX.search(combined_loc):
        workplace_type = WorkplaceType.REMOTE
        provenance["workplace_type"] = FieldProvenance(
            value=WorkplaceType.REMOTE.value,
            source_type=ProvenanceSourceType.EXPLICIT,
            evidence=combined_loc,
            reason="Explicit remote indicator in location/workplace field",
        )
    else:
        provenance["workplace_type"] = FieldProvenance(
            value=WorkplaceType.UNKNOWN.value,
            source_type=ProvenanceSourceType.UNKNOWN,
            evidence=loc_text or None,
            reason="Workplace arrangement (ONSITE/HYBRID/REMOTE) not explicitly stated",
        )

    # 3. Remote geographic eligibility (strictly distinct from workplace_type!)
    remote_eligibility = RemoteEligibility.UNKNOWN
    full_remote_context = f"{combined_loc}\n{description_text}".strip()

    if workplace_type == WorkplaceType.REMOTE:
        if REMOTE_INDIA_RX.search(full_remote_context):
            remote_eligibility = RemoteEligibility.INDIA
            country = country or "India"
            provenance["remote_eligibility"] = FieldProvenance(
                value=RemoteEligibility.INDIA.value,
                source_type=ProvenanceSourceType.EXPLICIT,
                evidence=REMOTE_INDIA_RX.search(full_remote_context).group(0),  # type: ignore[union-attr]
                reason="Explicitly supports remote work from India",
            )
        elif any(pat.search(combined_loc) for pat, _ in NON_INDIA_COUNTRIES):
            remote_eligibility = RemoteEligibility.COUNTRY_RESTRICTED
            provenance["remote_eligibility"] = FieldProvenance(
                value=RemoteEligibility.COUNTRY_RESTRICTED.value,
                source_type=ProvenanceSourceType.EXPLICIT,
                evidence=combined_loc,
                reason="Remote work restricted to non-India country/region",
            )
        elif WORLDWIDE_REMOTE_RX.search(full_remote_context):
            remote_eligibility = RemoteEligibility.WORLDWIDE
            provenance["remote_eligibility"] = FieldProvenance(
                value=RemoteEligibility.WORLDWIDE.value,
                source_type=ProvenanceSourceType.EXPLICIT,
                evidence=WORLDWIDE_REMOTE_RX.search(full_remote_context).group(0),  # type: ignore[union-attr]
                reason="Explicitly states worldwide/global remote eligibility",
            )
        else:
            provenance["remote_eligibility"] = FieldProvenance(
                value=RemoteEligibility.UNKNOWN.value,
                source_type=ProvenanceSourceType.UNKNOWN,
                evidence=combined_loc,
                reason="Generic 'Remote' without explicit India or worldwide country scope",
            )
    else:
        provenance["remote_eligibility"] = FieldProvenance(
            value=RemoteEligibility.UNKNOWN.value,
            source_type=ProvenanceSourceType.UNKNOWN,
            evidence=combined_loc or None,
            reason="Not a fully remote listing; remote eligibility remains UNKNOWN",
        )

    parts = [p for p in (city, state_region, country) if p]
    if workplace_type == WorkplaceType.REMOTE and remote_eligibility == RemoteEligibility.INDIA:
        formatted = "Remote-India" if not city else f"{city}, India (Remote-India)"
    elif parts:
        formatted = ", ".join(parts)
    elif workplace_type != WorkplaceType.UNKNOWN:
        formatted = workplace_type.value
    else:
        formatted = None

    return (
        NormalizedLocation(
            original_location=raw_location,
            city=city,
            state_region=state_region,
            country=country,
            workplace_type=workplace_type,
            remote_eligibility=remote_eligibility,
            formatted_location=formatted,
        ),
        provenance,
    )
