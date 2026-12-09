"""Title normalization and HTML description text extraction utilities."""

from __future__ import annotations

import re

from bs4 import BeautifulSoup

from intern_tracker.normalization.schemas import FieldProvenance, ProvenanceSourceType

EDGE_PUNCT = " \t\n\r.,;:!?/\\|-–—()[]{}\"'`~"


def clean_description_html(raw_description: str | None) -> str:
    """Convert raw HTML or plain-text description into cleaned readable text without dropping info."""
    if not raw_description or not isinstance(raw_description, str):
        return ""
    if "<" in raw_description and ">" in raw_description:
        soup = BeautifulSoup(raw_description, "lxml")
        text = soup.get_text(" ")
    else:
        text = raw_description
    return re.sub(r"\s+", " ", text).strip()


def normalize_title(raw_title: str | None) -> tuple[str, FieldProvenance]:
    """Normalize whitespace and edge punctuation while preserving meaningful tokens."""
    if not raw_title or not isinstance(raw_title, str) or not raw_title.strip():
        return "", FieldProvenance(
            value="",
            source_type=ProvenanceSourceType.UNKNOWN,
            evidence=None,
            reason="Original job title is missing or empty",
        )

    collapsed = re.sub(r"\s+", " ", raw_title).strip()
    cleaned = collapsed.strip(EDGE_PUNCT).strip()
    if not cleaned:
        cleaned = collapsed

    is_exact = cleaned == raw_title
    return cleaned, FieldProvenance(
        value=cleaned,
        source_type=ProvenanceSourceType.EXPLICIT if is_exact else ProvenanceSourceType.INFERRED,
        evidence=raw_title,
        reason=(
            "Exact non-empty title from source"
            if is_exact
            else "Whitespace/punctuation normalized from original title"
        ),
    )
