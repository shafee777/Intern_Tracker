"""Lightweight Python stdlib HTTP server & JSON API for Phase 5 Personal Feed."""

from __future__ import annotations

import json
import re
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from sqlalchemy.orm import Session, sessionmaker

from intern_tracker.config.candidate_profile import CandidateProfile, get_candidate_profile
from intern_tracker.services.application_service import JobApplicationService
from intern_tracker.services.digest_service import DigestService
from intern_tracker.services.feed_service import FeedFilter, FeedTrack, PersonalFeedService

STATIC_DIR = Path(__file__).resolve().parent / "static"
MAX_JSON_BODY_BYTES = 1_048_576
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

_JOB_DETAIL_RX = re.compile(r"^/api/jobs/([^/]+)$")
_APPLICATION_RX = re.compile(r"^/api/applications/([^/]+)$")


def _parse_bool(raw: str | None, default: bool) -> bool:
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _parse_int(raw: str | None, default: int | None) -> int | None:
    if raw is None or raw.strip() == "":
        return default
    return int(raw.strip())


def _first(qs: dict[str, list[str]], key: str) -> str | None:
    vals = qs.get(key)
    return vals[0] if vals else None


class _Phase5Server(ThreadingHTTPServer):
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_cls: type[BaseHTTPRequestHandler],
        *,
        session_factory: sessionmaker[Session],
        profile: CandidateProfile | None = None,
    ) -> None:
        super().__init__(server_address, handler_cls)
        self.session_factory = session_factory
        self.profile = profile or get_candidate_profile()
        self.app_service = JobApplicationService()
        self.feed_service = PersonalFeedService(self.app_service)
        self.digest_service = DigestService(self.feed_service, self.app_service)


class Phase5RequestHandler(BaseHTTPRequestHandler):
    """HTTP request handler serving static UI assets and Phase 5 JSON endpoints."""

    server: _Phase5Server

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send_security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")

    def _send_json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self._send_security_headers()
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, status: int, html_bytes: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(html_bytes)))
        self.send_header("Cache-Control", "no-store")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
        )
        self._send_security_headers()
        self.end_headers()
        self.wfile.write(html_bytes)

    def _read_json_body(self) -> dict[str, Any]:
        raw_len = (self.headers.get("Content-Length") or "0").strip()
        try:
            length = int(raw_len)
        except ValueError as exc:
            raise ValueError("Invalid Content-Length header.") from exc
        if length < 0:
            raise ValueError("Content-Length must be non-negative.")
        if length > MAX_JSON_BODY_BYTES:
            raise ValueError("Request body exceeds 1 MiB limit.")
        if length == 0:
            return {}
        raw = self.rfile.read(length)
        parsed = json.loads(raw.decode("utf-8"))
        if not isinstance(parsed, dict):
            raise ValueError("Request JSON body must be an object.")
        return parsed

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path in {"/", "/index.html"}:
            index_file = STATIC_DIR / "index.html"
            if not index_file.exists():
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "UI asset missing."})
                return
            self._send_html(HTTPStatus.OK, index_file.read_bytes())
            return

        if path == "/api/health":
            self._send_json(HTTPStatus.OK, {"status": "ok"})
            return

        if path == "/api/feed":
            try:
                track_raw = (_first(qs, "track") or "ALL").strip().upper()
                track = FeedTrack(track_raw)
                flt = FeedFilter(
                    track=track,
                    include_unknown_exp=_parse_bool(_first(qs, "include_unknown_exp"), False),
                    include_stale=_parse_bool(_first(qs, "include_stale"), False),
                    include_evergreen=_parse_bool(_first(qs, "include_evergreen"), True),
                    include_non_tech=_parse_bool(_first(qs, "include_non_tech"), False),
                    include_remote_global=_parse_bool(_first(qs, "include_remote_global"), False),
                    collapse_variants=_parse_bool(_first(qs, "collapse_variants"), True),
                    hide_tracked=_parse_bool(_first(qs, "hide_tracked"), True),
                    min_score=_parse_int(_first(qs, "min_score"), 0) or 0,
                    company=_first(qs, "company"),
                    role_family=_first(qs, "role_family"),
                    limit=_parse_int(_first(qs, "limit"), 50),
                    offset=_parse_int(_first(qs, "offset"), 0) or 0,
                )
            except (ValueError, KeyError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            with self.server.session_factory() as session:
                resp = self.server.feed_service.get_feed(
                    session, profile=self.server.profile, feed_filter=flt
                )
            self._send_json(HTTPStatus.OK, resp.model_dump(mode="json"))
            return

        if m := _JOB_DETAIL_RX.match(path):
            job_id = m.group(1)
            try:
                with self.server.session_factory() as session:
                    detail = self.server.feed_service.get_job_detail(
                        session, job_id, profile=self.server.profile
                    )
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            except LookupError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return
            except Exception:
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Internal server error."}
                )
                return
            self._send_json(HTTPStatus.OK, detail.model_dump(mode="json"))
            return

        if path == "/api/pipeline":
            statuses_raw = _first(qs, "status")
            statuses = (
                [s.strip().upper() for s in statuses_raw.split(",") if s.strip()]
                if statuses_raw
                else None
            )
            limit = _parse_int(_first(qs, "limit"), None)
            try:
                with self.server.session_factory() as session:
                    summary = self.server.app_service.get_pipeline_summary(session)
                    items = self.server.app_service.list_tracked(
                        session, statuses=statuses, limit=limit
                    )
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(
                HTTPStatus.OK,
                {
                    "summary": summary.model_dump(mode="json"),
                    "items": [item.model_dump(mode="json") for item in items],
                },
            )
            return

        if path == "/api/digest":
            try:
                since_hours = _parse_int(_first(qs, "since_hours"), 24) or 24
                include_unk = _parse_bool(_first(qs, "include_unknown_exp"), False)
                min_score = _parse_int(_first(qs, "min_score"), 50) or 50
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            with self.server.session_factory() as session:
                digest = self.server.digest_service.build_digest(
                    session,
                    since_hours=since_hours,
                    include_unknown_exp=include_unk,
                    min_score=min_score,
                    profile=self.server.profile,
                )
                md = self.server.digest_service.render_markdown(digest)
            self._send_json(
                HTTPStatus.OK,
                {"digest": digest.model_dump(mode="json"), "markdown": md},
            )
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown route: {path}"})

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if m := _APPLICATION_RX.match(parsed.path):
            job_id = m.group(1)
            try:
                body = self._read_json_body()
                status = str(body.get("status") or "").strip()
                notes = body.get("notes")
                applied_url = body.get("applied_url")
                resume_version = body.get("resume_version")
                with self.server.session_factory() as session:
                    app_rec = self.server.app_service.upsert_status(
                        session,
                        job_id,
                        status=status,
                        notes=notes,
                        applied_url=applied_url,
                        resume_version=resume_version,
                    )
                    summary = self.server.app_service.get_pipeline_summary(session)
                    session.commit()
            except json.JSONDecodeError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Invalid JSON: {exc.msg}"})
                return
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            except LookupError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return

            self._send_json(
                HTTPStatus.OK,
                {
                    "application": app_rec.model_dump(mode="json"),
                    "pipeline": summary.model_dump(mode="json"),
                },
            )
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown POST route: {parsed.path}"})

    def do_DELETE(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if m := _APPLICATION_RX.match(parsed.path):
            job_id = m.group(1)
            try:
                with self.server.session_factory() as session:
                    removed = self.server.app_service.remove_tracking(session, job_id)
                    summary = self.server.app_service.get_pipeline_summary(session)
                    session.commit()
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(
                HTTPStatus.OK,
                {"removed": removed, "pipeline": summary.model_dump(mode="json")},
            )
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown DELETE route: {parsed.path}"})


def create_web_server(
    session_factory: sessionmaker[Session],
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    profile: CandidateProfile | None = None,
    allow_public_bind: bool = False,
) -> ThreadingHTTPServer:
    """Create a configured local Phase 5 ThreadingHTTPServer."""
    clean_host = (host or "").strip() or "127.0.0.1"
    if not allow_public_bind and clean_host.lower() not in LOOPBACK_HOSTS:
        raise ValueError(
            f"Refusing to bind non-loopback host '{clean_host}' without explicit allow_public_bind=True."
        )
    return _Phase5Server(
        (clean_host, port),
        Phase5RequestHandler,
        session_factory=session_factory,
        profile=profile,
    )


def run_web_server(
    session_factory: sessionmaker[Session],
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    profile: CandidateProfile | None = None,
    allow_public_bind: bool = False,
) -> None:
    """Start the local Phase 5 HTTP server and block until KeyboardInterrupt."""
    server = create_web_server(
        session_factory,
        host=host,
        port=port,
        profile=profile,
        allow_public_bind=allow_public_bind,
    )
    print(f"Intern Tracker Phase 5 Dashboard listening on http://{server.server_address[0]}:{server.server_port}/")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
