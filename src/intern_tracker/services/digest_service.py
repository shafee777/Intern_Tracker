"""Phase 5 grounded delta digest service."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from intern_tracker.config.candidate_profile import CandidateProfile
from intern_tracker.db.models import Job, JobLifecycleEvent
from intern_tracker.matching import FreshnessStatus, MatchTier
from intern_tracker.services.application_service import (
    JobApplicationService,
    PipelineSummary,
)
from intern_tracker.services.feed_service import (
    FeedFilter,
    FeedItem,
    FeedTrack,
    PersonalFeedService,
)


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class ReopenedDigestEntry(BaseModel):
    """A job posting transitioned back to REOPENED inside the digest window."""

    job_id: str
    company_name: str
    title: str
    apply_url: str | None = None
    reopened_at: datetime


class DigestReport(BaseModel):
    """Grounded daily or batch delta digest."""

    generated_at: datetime
    window_start: datetime
    since_hours: int
    total_new_strong: int = 0
    total_new_good: int = 0
    internships_new_grad_count: int = 0
    entry_full_time_count: int = 0
    reopened_count: int = 0
    pipeline: PipelineSummary = Field(default_factory=PipelineSummary)
    new_matches: list[FeedItem] = Field(default_factory=list)
    reopened_jobs: list[ReopenedDigestEntry] = Field(default_factory=list)


class DigestService:
    """Produces Markdown and JSON delta digests grounded in stored DB records."""

    def __init__(
        self,
        feed_service: PersonalFeedService | None = None,
        app_service: JobApplicationService | None = None,
    ) -> None:
        self._app_service = app_service or JobApplicationService()
        self._feed_service = feed_service or PersonalFeedService(self._app_service)

    def build_digest(
        self,
        session: Session,
        *,
        since_hours: int = 24,
        include_unknown_exp: bool = False,
        min_score: int = 50,
        profile: CandidateProfile | None = None,
        as_of: datetime | None = None,
    ) -> DigestReport:
        now = _ensure_utc(as_of) or datetime.now(timezone.utc)
        window_start = now - timedelta(hours=max(1, since_hours))

        feed = self._feed_service.get_feed(
            session,
            profile=profile,
            feed_filter=FeedFilter(
                track=FeedTrack.ALL,
                include_unknown_exp=include_unknown_exp,
                include_stale=False,
                collapse_variants=True,
                hide_tracked=True,
                min_score=min_score,
                limit=None,
            ),
        )

        # Map job_id -> first_seen_at for matching jobs in one query
        candidate_ids = [item.job_id for item in feed.items]
        first_seen_map: dict[str, datetime] = {}
        if candidate_ids:
            import uuid

            uuids = [uuid.UUID(jid) for jid in candidate_ids]
            rows = session.execute(
                select(Job.id, Job.first_seen_at).where(Job.id.in_(uuids))
            ).all()
            first_seen_map = {
                str(jid): (_ensure_utc(fs) or now) for jid, fs in rows if fs is not None
            }

        new_matches: list[FeedItem] = []
        for item in feed.items:
            fs = first_seen_map.get(item.job_id)
            if fs is None or fs < window_start or fs > now:
                continue
            if item.freshness_status not in {FreshnessStatus.FRESH, FreshnessStatus.RECENT}:
                continue
            if item.tier not in {MatchTier.STRONG, MatchTier.GOOD}:
                continue
            new_matches.append(item)

        reopened_rows = session.scalars(
            select(JobLifecycleEvent)
            .options(joinedload(JobLifecycleEvent.job).joinedload(Job.company))
            .where(
                JobLifecycleEvent.new_state == "REOPENED",
                JobLifecycleEvent.dry_run.is_(False),
                JobLifecycleEvent.created_at >= window_start,
                JobLifecycleEvent.created_at <= now,
            )
            .order_by(JobLifecycleEvent.created_at.desc())
        ).all()

        reopened_entries: list[ReopenedDigestEntry] = []
        seen_reopened_ids: set[str] = set()
        for ev in reopened_rows:
            if ev.job is None:
                continue
            jid_str = str(ev.job_id)
            if jid_str in seen_reopened_ids:
                continue
            seen_reopened_ids.add(jid_str)
            cname = ev.job.company.company_name if ev.job.company is not None else "Unknown"
            reopened_entries.append(
                ReopenedDigestEntry(
                    job_id=jid_str,
                    company_name=cname,
                    title=ev.job.title,
                    apply_url=ev.job.application_url or ev.job.job_url,
                    reopened_at=_ensure_utc(ev.created_at) or now,
                )
            )

        strong_cnt = sum(1 for m in new_matches if m.tier == MatchTier.STRONG)
        good_cnt = sum(1 for m in new_matches if m.tier == MatchTier.GOOD)
        intern_ng_cnt = sum(
            1
            for m in new_matches
            if m.employment_category.value in {"Internship", "New Grad Full-time", "Apprenticeship"}
        )
        entry_ft_cnt = len(new_matches) - intern_ng_cnt

        return DigestReport(
            generated_at=now,
            window_start=window_start,
            since_hours=since_hours,
            total_new_strong=strong_cnt,
            total_new_good=good_cnt,
            internships_new_grad_count=intern_ng_cnt,
            entry_full_time_count=entry_ft_cnt,
            reopened_count=len(reopened_entries),
            pipeline=feed.pipeline,
            new_matches=new_matches,
            reopened_jobs=reopened_entries,
        )

    def render_markdown(self, report: DigestReport) -> str:
        lines: list[str] = [
            f"# Intern Tracker Delta Digest ({report.generated_at.strftime('%Y-%m-%d %H:%M UTC')})",
            "",
            f"- **Window:** Last `{report.since_hours}` hours (since `{report.window_start.isoformat()}`)",
            f"- **New Strong / Good Matches:** `{report.total_new_strong}` STRONG + `{report.total_new_good}` GOOD (`{report.internships_new_grad_count}` Internship/New-Grad, `{report.entry_full_time_count}` Entry Full-Time)",
            f"- **Reopened Matches:** `{report.reopened_count}`",
            f"- **Current Pipeline:** `{report.pipeline.counts.get('SAVED', 0)}` SAVED | `{report.pipeline.counts.get('APPLIED', 0)}` APPLIED | `{report.pipeline.counts.get('INTERVIEW', 0)}` INTERVIEW | `{report.pipeline.counts.get('OFFER', 0)}` OFFER",
            "",
        ]

        if not report.new_matches:
            lines.append("No new FRESH/RECENT STRONG or GOOD matches discovered in this window.")
        else:
            lines.append("## Newly Discovered Matches")
            lines.append("")
            for idx, m in enumerate(report.new_matches, start=1):
                age_str = f"{m.published_age_days:.0f}d" if m.published_age_days is not None else "?"
                variant_note = (
                    f" ({m.location_variant_count} locations)"
                    if m.location_variant_count > 1
                    else ""
                )
                url_part = f" — [Apply]({m.apply_url})" if m.apply_url else ""
                lines.append(
                    f"{idx}. **[{m.tier.value} {m.score}/100]** {m.company_name} — {m.title} "
                    f"`{m.freshness_status.value} {age_str}` · {m.employment_category.value} · "
                    f"{m.location or m.remote_eligibility}{variant_note}{url_part}"
                )

        if report.reopened_jobs:
            lines.extend(["", "## Reopened Roles", ""])
            for r in report.reopened_jobs:
                url_part = f" — [Apply]({r.apply_url})" if r.apply_url else ""
                lines.append(
                    f"- **{r.company_name}** — {r.title} (reopened {r.reopened_at.strftime('%Y-%m-%d')}){url_part}"
                )

        lines.append("")
        return "\n".join(lines)

    def write_digest_files(
        self,
        report: DigestReport,
        *,
        output_dir: Path | None = None,
    ) -> tuple[Path, Path, Path]:
        target_dir = output_dir or Path("reports")
        target_dir.mkdir(parents=True, exist_ok=True)
        day_stamp = report.generated_at.strftime("%Y%m%d")
        dated_md = target_dir / f"daily_digest_{day_stamp}.md"
        latest_md = target_dir / "latest_digest.md"
        latest_json = target_dir / "latest_digest.json"

        md_text = self.render_markdown(report)
        dated_md.write_text(md_text, encoding="utf-8")
        latest_md.write_text(md_text, encoding="utf-8")
        latest_json.write_text(report.model_dump_json(indent=2), encoding="utf-8")
        return dated_md, latest_md, latest_json
