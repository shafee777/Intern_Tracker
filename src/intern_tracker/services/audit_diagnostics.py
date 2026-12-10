"""Sanitization and passive per-company HTTP/browser diagnostic collection."""

from __future__ import annotations

from typing import Any

from intern_tracker.http.diagnostics import (
    get_http_trace,
    record_http_trace_event,
    redact_sensitive_text,
    redact_sensitive_url,
    start_http_trace,
    stop_http_trace,
)
from intern_tracker.schemas.enrichment import CompanyEnrichmentBundle

__all__ = [
    "get_http_trace",
    "record_http_trace_event",
    "redact_sensitive_text",
    "redact_sensitive_url",
    "start_http_trace",
    "stop_http_trace",
    "summarize_diagnostics",
]


def summarize_diagnostics(
    trace_events: list[dict[str, Any]] | None,
    bundle: CompanyEnrichmentBundle,
) -> dict[str, Any]:
    """Aggregate deduplicated HTTP errors, redirects, CAPTCHAs, SSL failures, and browser limits."""
    http_errors: list[dict[str, Any]] = []
    redirects: list[dict[str, Any]] = []
    captcha_detections: list[dict[str, Any]] = []
    ssl_failures: list[dict[str, Any]] = []
    browser_limitations: list[dict[str, Any]] = []
    blocked_reasons: list[str] = []

    seen_errors: set[tuple[str | None, int | None, str | None]] = set()
    seen_redirects: set[tuple[str | None, str | None]] = set()
    seen_captchas: set[tuple[str | None, str | None]] = set()
    seen_ssl: set[tuple[str | None, str | None]] = set()
    seen_browser: set[str] = set()
    seen_blocked: set[str] = set()

    for ev in trace_events or []:
        kind = ev.get("type")
        url = redact_sensitive_url(ev.get("url"))
        final_url = redact_sensitive_url(ev.get("final_url"))
        if kind == "redirect":
            key = (url, final_url)
            if key not in seen_redirects:
                seen_redirects.add(key)
                redirects.append(
                    {
                        "from_url": url,
                        "to_url": final_url,
                        "status_codes": list(ev.get("status_codes") or []),
                    }
                )
        elif kind == "captcha":
            reason = redact_sensitive_text(ev.get("reason"))
            key = (final_url or url, reason)
            if key not in seen_captchas:
                seen_captchas.add(key)
                captcha_detections.append(
                    {
                        "url": url,
                        "final_url": final_url,
                        "status_code": ev.get("status_code"),
                        "reason": reason,
                    }
                )
            if reason and reason not in seen_blocked:
                seen_blocked.add(reason)
                blocked_reasons.append(reason)
        elif kind == "blocked":
            reason = redact_sensitive_text(ev.get("reason"))
            err_key = (final_url or url, ev.get("status_code"), reason)
            if err_key not in seen_errors:
                seen_errors.add(err_key)
                http_errors.append(
                    {
                        "url": url,
                        "final_url": final_url,
                        "status_code": ev.get("status_code"),
                        "error": reason,
                    }
                )
            if reason and reason not in seen_blocked:
                seen_blocked.add(reason)
                blocked_reasons.append(reason)
        elif kind == "ssl_failure":
            err_txt = redact_sensitive_text(ev.get("error"))
            ssl_key = (url, err_txt)
            if ssl_key not in seen_ssl:
                seen_ssl.add(ssl_key)
                ssl_failures.append({"url": url, "error": err_txt})
        elif kind == "http_error":
            err_txt = redact_sensitive_text(ev.get("error"))
            err_key = (final_url or url, ev.get("status_code"), err_txt)
            if err_key not in seen_errors:
                seen_errors.add(err_key)
                http_errors.append(
                    {
                        "url": url,
                        "final_url": final_url,
                        "status_code": ev.get("status_code"),
                        "error": err_txt,
                    }
                )

    careers_blocked = redact_sensitive_text(bundle.careers.blocked_reason)
    if careers_blocked:
        lower_blocked = careers_blocked.lower()
        if "playwright" in lower_blocked or "browser" in lower_blocked:
            summary_msg = "Playwright browser fallback unavailable for JS-rendered page"
            if "pip install playwright" not in lower_blocked:
                summary_msg = careers_blocked
            if summary_msg not in seen_browser:
                seen_browser.add(summary_msg)
                browser_limitations.append(
                    {
                        "url": redact_sensitive_url(bundle.careers.final_url or bundle.careers.careers_url),
                        "reason": summary_msg,
                    }
                )
        elif "captcha" in lower_blocked or "anti-bot" in lower_blocked:
            c_url = redact_sensitive_url(bundle.careers.final_url or bundle.careers.careers_url)
            if (c_url, careers_blocked) not in seen_captchas:
                seen_captchas.add((c_url, careers_blocked))
                captcha_detections.append(
                    {
                        "url": c_url,
                        "final_url": c_url,
                        "status_code": bundle.careers.status_code,
                        "reason": careers_blocked,
                    }
                )
            if careers_blocked not in seen_blocked:
                seen_blocked.add(careers_blocked)
                blocked_reasons.append(careers_blocked)
        elif "ssl" in lower_blocked or "certificate" in lower_blocked:
            c_url = redact_sensitive_url(bundle.careers.final_url or bundle.careers.careers_url)
            if (c_url, careers_blocked) not in seen_ssl:
                seen_ssl.add((c_url, careers_blocked))
                ssl_failures.append({"url": c_url, "error": careers_blocked})
        elif "access restricted" in lower_blocked or "403" in lower_blocked or "401" in lower_blocked:
            if careers_blocked not in seen_blocked:
                seen_blocked.add(careers_blocked)
                blocked_reasons.append(careers_blocked)

    err_msg = redact_sensitive_text(bundle.error_message)
    if err_msg and ("ssl" in err_msg.lower() or "certificate" in err_msg.lower()):
        c_url = redact_sensitive_url(bundle.careers.final_url or bundle.careers.careers_url)
        if (c_url, err_msg) not in seen_ssl:
            seen_ssl.add((c_url, err_msg))
            ssl_failures.append({"url": c_url, "error": err_msg})

    candidate_careers_url = (
        redact_sensitive_url(bundle.careers.careers_url)
        if bundle.careers.careers_url and not bundle.careers.verified
        else None
    )

    return {
        "http_errors": http_errors,
        "redirects": redirects,
        "captcha_detections": captcha_detections,
        "ssl_failures": ssl_failures,
        "browser_limitations": browser_limitations,
        "blocked_reasons": blocked_reasons,
        "browser_fallback_used": bundle.careers.browser_fallback_used,
        "candidate_careers_url": candidate_careers_url,
    }
