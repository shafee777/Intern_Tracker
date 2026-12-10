"""Non-destructive database update logic enforcing confidence precedence and provenance."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from intern_tracker.db.models import (
    Company,
    CompanyEnrichment,
    EnrichmentAuditLog,
    EnrichmentFieldEvidence,
)
from intern_tracker.schemas.enrichment import (
    CONFIDENCE_RANK,
    CompanyEnrichmentBundle,
    ConfidenceLevel,
    EnrichmentStats,
    EnrichmentStatus,
    FieldEvidenceRecord,
    VerificationStatus,
)
from intern_tracker.services.audit_diagnostics import (
    redact_sensitive_text,
    redact_sensitive_url,
    summarize_diagnostics,
)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _highest_applied_confidence(
    session: Session, company: Company, field_name: str
) -> str:
    rows = session.scalars(
        select(EnrichmentFieldEvidence.confidence_level).where(
            EnrichmentFieldEvidence.company_id == company.company_id,
            EnrichmentFieldEvidence.field_name == field_name,
            EnrichmentFieldEvidence.was_applied.is_(True),
        )
    ).all()
    if rows:
        return max(rows, key=lambda c: CONFIDENCE_RANK.get(c, 0))
    # Existing Phase 1 populated value without prior Phase 2 evidence
    return company.data_confidence or "Medium"


def _can_update_scalar_field(
    session: Session,
    company: Company,
    field_name: str,
    new_value: Any,
    evidence: FieldEvidenceRecord | None,
) -> tuple[bool, str]:
    if new_value is None or new_value == "Unknown":
        return False, "Incoming value is Unknown/NULL"
    if evidence is None or evidence.verification_status in {
        VerificationStatus.UNVERIFIED,
        VerificationStatus.REJECTED,
        VerificationStatus.CONFLICTING,
    }:
        return False, "Insufficient verification status"

    current = getattr(company, field_name)
    if current in (None, "Unknown"):
        return True, "Filled previously missing/Unknown field"

    if current == new_value:
        return False, "Value unchanged"

    existing_conf = _highest_applied_confidence(session, company, field_name)
    incoming_rank = CONFIDENCE_RANK.get(evidence.confidence_level.value, 0)
    existing_rank = CONFIDENCE_RANK.get(existing_conf, 0)
    if (
        evidence.verification_status == VerificationStatus.VERIFIED
        and incoming_rank > existing_rank
    ):
        return True, f"Upgraded from {existing_conf} to {evidence.confidence_level.value} verified evidence"

    return False, f"Preserved existing value (confidence={existing_conf} >= incoming={evidence.confidence_level.value})"


class EnrichmentRepository:
    """Applies enrichment bundles safely to PostgreSQL or SQLite."""

    def get_company(self, session: Session, company_id: uuid.UUID) -> Company | None:
        return session.get(Company, company_id)

    def select_companies(
        self,
        session: Session,
        *,
        statuses: list[str] | None = None,
        priority: str | None = None,
        limit: int | None = None,
        company_ids: list[uuid.UUID] | None = None,
    ) -> list[Company]:
        stmt = select(Company).outerjoin(
            CompanyEnrichment, Company.company_id == CompanyEnrichment.company_id
        )
        if company_ids:
            stmt = stmt.where(Company.company_id.in_(company_ids))
        if priority:
            stmt = stmt.where(Company.priority == priority)
        if statuses:
            if "PENDING" in statuses:
                stmt = stmt.where(
                    (CompanyEnrichment.enrichment_status.in_(statuses))
                    | (CompanyEnrichment.enrichment_status.is_(None))
                )
            else:
                stmt = stmt.where(CompanyEnrichment.enrichment_status.in_(statuses))

        stmt = stmt.order_by(Company.priority.asc(), Company.company_name.asc())
        if limit is not None:
            stmt = stmt.limit(limit)
        return list(session.scalars(stmt).all())

    def mark_in_progress(self, session: Session, company: Company, *, dry_run: bool) -> str | None:
        if dry_run:
            existing = session.scalar(
                select(CompanyEnrichment).where(CompanyEnrichment.company_id == company.company_id)
            )
            return existing.enrichment_status if existing else "PENDING"

        enrichment = session.scalar(
            select(CompanyEnrichment).where(CompanyEnrichment.company_id == company.company_id)
        )
        prev_status = enrichment.enrichment_status if enrichment else "PENDING"
        if enrichment is None:
            enrichment = CompanyEnrichment(
                enrichment_id=uuid.uuid4(),
                company_id=company.company_id,
                enrichment_status=EnrichmentStatus.IN_PROGRESS.value,
                last_attempted_at=utcnow(),
            )
            session.add(enrichment)
        else:
            enrichment.enrichment_status = EnrichmentStatus.IN_PROGRESS.value
            enrichment.last_attempted_at = utcnow()
        session.commit()
        return prev_status

    def apply_bundle(
        self,
        session: Session,
        company: Company,
        bundle: CompanyEnrichmentBundle,
        *,
        run_id: uuid.UUID,
        previous_status: str | None,
        dry_run: bool = False,
        diagnostics: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Persist enrichment updates, field provenance, and audit log (or simulate in dry-run)."""
        now = utcnow()
        fields_updated: list[str] = []
        fields_skipped: list[str] = []
        field_updates: list[dict[str, Any]] = []
        fields_skipped_details: list[dict[str, Any]] = []

        persisted_before: dict[str, Any] = {
            "careers_url": company.careers_url,
            "ats_provider": company.ats_provider,
            "ats_identifier": company.ats_identifier,
            "job_source_type": company.job_source_type,
            "funding_stage": company.funding_stage,
            "employee_range": company.employee_range,
            "internship_eligible": company.internship_eligible,
            "india_locations": list(company.india_locations or []),
            "contact_source": list(company.contact_source or []),
        }

        all_bundle_evidence = (
            bundle.careers.evidence
            + bundle.ats.evidence
            + bundle.research.evidence
            + bundle.contacts.evidence
        )
        evidence_map: dict[str, FieldEvidenceRecord] = {
            ev.field_name: ev for ev in all_bundle_evidence
        }

        candidate_scalars: dict[str, Any] = {
            "careers_url": bundle.careers.careers_url if bundle.careers.verified else None,
            "ats_provider": bundle.ats.ats_provider,
            "ats_identifier": bundle.ats.ats_identifier,
            "job_source_type": bundle.ats.job_source_type,
            "funding_stage": bundle.research.funding_stage,
            "employee_range": bundle.research.employee_range,
            "internship_eligible": bundle.research.internship_eligible,
        }

        proposed_values: dict[str, Any] = {
            "careers_url": redact_sensitive_url(bundle.careers.careers_url)
            if bundle.careers.verified
            else None,
            "ats_provider": bundle.ats.ats_provider or "Unknown",
            "ats_label": bundle.ats.ats_label or "Unknown",
            "ats_identifier": bundle.ats.ats_identifier,
            "job_source_type": bundle.ats.job_source_type or "Unknown",
            "job_source_label": bundle.ats.job_source_label or "Unknown",
            "funding_stage": bundle.research.funding_stage or "Unknown",
            "employee_range": bundle.research.employee_range or "Unknown",
            "internship_eligible": bundle.research.internship_eligible or "Unknown",
            "india_locations": list(bundle.research.india_locations),
            "contact_source": [c.model_dump() for c in bundle.contacts.contacts],
            "endpoint_url": redact_sensitive_url(bundle.ats.endpoint_url)
            if bundle.ats.endpoint_url
            else None,
            "endpoint_verified": bundle.ats.endpoint_verified,
        }

        evidence_rows: list[EnrichmentFieldEvidence] = []
        applied_field_set: set[str] = set()

        for field_name, candidate_val in candidate_scalars.items():
            before_val = persisted_before[field_name]
            ev = evidence_map.get(field_name)
            should_apply, reason = _can_update_scalar_field(
                session, company, field_name, candidate_val, ev
            )
            if should_apply and ev is not None:
                fields_updated.append(field_name)
                applied_field_set.add(field_name)
                field_updates.append(
                    {
                        "field": field_name,
                        "before": before_val,
                        "after": redact_sensitive_url(candidate_val)
                        if field_name == "careers_url"
                        else candidate_val,
                        "reason": reason,
                        "source_url": redact_sensitive_url(ev.source_url),
                        "confidence_level": ev.confidence_level.value,
                        "verification_status": ev.verification_status.value,
                    }
                )
                if not dry_run:
                    setattr(company, field_name, candidate_val)
            else:
                fields_skipped.append(f"{field_name}: {reason}")
                fields_skipped_details.append(
                    {
                        "field": field_name,
                        "current_value": before_val,
                        "proposed_value": redact_sensitive_url(candidate_val)
                        if field_name == "careers_url"
                        else candidate_val,
                        "reason": reason,
                    }
                )

            if ev is not None:
                evidence_rows.append(
                    EnrichmentFieldEvidence(
                        evidence_id=uuid.uuid4(),
                        company_id=company.company_id,
                        field_name=field_name,
                        observed_value=ev.observed_value,
                        applied_value=candidate_val if should_apply else getattr(company, field_name),
                        source_url=ev.source_url,
                        extraction_method=ev.extraction_method,
                        confidence_level=ev.confidence_level.value,
                        verification_status=ev.verification_status.value,
                        was_applied=should_apply,
                        notes=ev.notes or reason,
                        retrieved_at=ev.retrieved_at,
                    )
                )

        # Merge india_locations additively (never remove previously verified locations)
        loc_ev = evidence_map.get("india_locations")
        if bundle.research.india_locations and loc_ev is not None:
            existing_locs = list(company.india_locations or [])
            merged_locs = list(existing_locs)
            for loc in bundle.research.india_locations:
                if loc not in merged_locs:
                    merged_locs.append(loc)
            loc_changed = merged_locs != existing_locs
            if loc_changed:
                fields_updated.append("india_locations")
                applied_field_set.add("india_locations")
                field_updates.append(
                    {
                        "field": "india_locations",
                        "before": existing_locs,
                        "after": merged_locs,
                        "reason": "Merged newly discovered verified India locations",
                        "source_url": redact_sensitive_url(loc_ev.source_url),
                        "confidence_level": loc_ev.confidence_level.value,
                        "verification_status": loc_ev.verification_status.value,
                    }
                )
                if not dry_run:
                    company.india_locations = merged_locs
            else:
                reason_loc = "No new India locations discovered"
                fields_skipped.append(f"india_locations: {reason_loc}")
                fields_skipped_details.append(
                    {
                        "field": "india_locations",
                        "current_value": existing_locs,
                        "proposed_value": list(bundle.research.india_locations),
                        "reason": reason_loc,
                    }
                )

            evidence_rows.append(
                EnrichmentFieldEvidence(
                    evidence_id=uuid.uuid4(),
                    company_id=company.company_id,
                    field_name="india_locations",
                    observed_value=bundle.research.india_locations,
                    applied_value=merged_locs if loc_changed else existing_locs,
                    source_url=loc_ev.source_url,
                    extraction_method=loc_ev.extraction_method,
                    confidence_level=loc_ev.confidence_level.value,
                    verification_status=loc_ev.verification_status.value,
                    was_applied=loc_changed,
                    notes=loc_ev.notes,
                    retrieved_at=loc_ev.retrieved_at,
                )
            )
        else:
            fields_skipped_details.append(
                {
                    "field": "india_locations",
                    "current_value": persisted_before["india_locations"],
                    "proposed_value": [],
                    "reason": "No India locations discovered in current run",
                }
            )

        # Merge verified public contact_source entries without overwriting existing verified contacts
        contact_ev = evidence_map.get("contact_source")
        if bundle.contacts.contacts and contact_ev is not None:
            existing_contacts = list(company.contact_source or [])
            verified_existing = [c for c in existing_contacts if c.get("verified") is True]
            new_dicts = [c.model_dump() for c in bundle.contacts.contacts]
            merged_contacts = verified_existing + [
                c for c in new_dicts if c not in verified_existing
            ]
            if not merged_contacts:
                merged_contacts = existing_contacts
            contact_changed = merged_contacts != existing_contacts
            if contact_changed:
                fields_updated.append("contact_source")
                applied_field_set.add("contact_source")
                field_updates.append(
                    {
                        "field": "contact_source",
                        "before": existing_contacts,
                        "after": merged_contacts,
                        "reason": "Merged newly discovered verified public contacts",
                        "source_url": redact_sensitive_url(contact_ev.source_url),
                        "confidence_level": contact_ev.confidence_level.value,
                        "verification_status": contact_ev.verification_status.value,
                    }
                )
                if not dry_run:
                    company.contact_source = merged_contacts
            else:
                reason_ct = "Contacts unchanged"
                fields_skipped.append(f"contact_source: {reason_ct}")
                fields_skipped_details.append(
                    {
                        "field": "contact_source",
                        "current_value": existing_contacts,
                        "proposed_value": new_dicts,
                        "reason": reason_ct,
                    }
                )

            evidence_rows.append(
                EnrichmentFieldEvidence(
                    evidence_id=uuid.uuid4(),
                    company_id=company.company_id,
                    field_name="contact_source",
                    observed_value=new_dicts,
                    applied_value=merged_contacts if contact_changed else existing_contacts,
                    source_url=contact_ev.source_url,
                    extraction_method=contact_ev.extraction_method,
                    confidence_level=contact_ev.confidence_level.value,
                    verification_status=contact_ev.verification_status.value,
                    was_applied=contact_changed,
                    notes=contact_ev.notes,
                    retrieved_at=contact_ev.retrieved_at,
                )
            )
        else:
            fields_skipped_details.append(
                {
                    "field": "contact_source",
                    "current_value": persisted_before["contact_source"],
                    "proposed_value": [],
                    "reason": "No verified public contacts discovered in current run",
                }
            )

        if not dry_run:
            if bundle.status in {EnrichmentStatus.VERIFIED, EnrichmentStatus.PARTIALLY_VERIFIED}:
                company.last_verified_at = now
                if bundle.status == EnrichmentStatus.VERIFIED and company.data_confidence != "High":
                    company.data_confidence = "High"
            company.updated_at = now

            enrichment = session.scalar(
                select(CompanyEnrichment).where(CompanyEnrichment.company_id == company.company_id)
            )
            if enrichment is None:
                enrichment = CompanyEnrichment(
                    enrichment_id=uuid.uuid4(),
                    company_id=company.company_id,
                )
                session.add(enrichment)

            enrichment.enrichment_status = bundle.status.value
            enrichment.last_attempted_at = now
            if bundle.status in {EnrichmentStatus.VERIFIED, EnrichmentStatus.PARTIALLY_VERIFIED}:
                enrichment.last_succeeded_at = now
                enrichment.last_error = None
            elif bundle.status == EnrichmentStatus.FAILED:
                enrichment.retry_count = (enrichment.retry_count or 0) + 1
                enrichment.last_error = bundle.error_message
            else:
                enrichment.last_error = bundle.error_message

            enrichment.needs_manual_review_reason = bundle.needs_manual_review_reason
            enrichment.discovered_careers_url = bundle.careers.careers_url
            enrichment.detected_ats_label = bundle.ats.ats_label
            enrichment.detected_job_source_label = bundle.ats.job_source_label
            enrichment.browser_fallback_used = bundle.careers.browser_fallback_used

            for ev_row in evidence_rows:
                session.add(ev_row)

            session.add(
                EnrichmentAuditLog(
                    audit_id=uuid.uuid4(),
                    company_id=company.company_id,
                    run_id=run_id,
                    action="enrich_company",
                    previous_status=previous_status,
                    new_status=bundle.status.value,
                    fields_updated=fields_updated,
                    fields_skipped=fields_skipped,
                    error_message=bundle.error_message,
                    duration_ms=bundle.duration_ms,
                    dry_run=False,
                )
            )
            session.commit()

        evidence_urls: list[str] = []
        seen_urls: set[str] = set()
        evidence_snippets: list[dict[str, Any]] = []
        for ev in all_bundle_evidence:
            clean_url = redact_sensitive_url(ev.source_url)
            if clean_url and clean_url not in seen_urls:
                seen_urls.add(clean_url)
                evidence_urls.append(clean_url)
            obs_val = ev.observed_value
            if isinstance(obs_val, list) and len(obs_val) > 5:
                obs_preview: Any = obs_val[:5] + [f"... ({len(obs_val) - 5} more)"]
            else:
                obs_preview = obs_val
            raw_snippet = ev.notes or (f"Observed {ev.field_name}={obs_preview}")
            clean_snippet = redact_sensitive_text(raw_snippet) or ""
            if len(clean_snippet) > 240:
                clean_snippet = clean_snippet[:237] + "..."
            evidence_snippets.append(
                {
                    "field_name": ev.field_name,
                    "observed_value": obs_preview,
                    "source_url": clean_url,
                    "extraction_method": ev.extraction_method,
                    "confidence_level": ev.confidence_level.value,
                    "verification_status": ev.verification_status.value,
                    "was_applied": ev.field_name in applied_field_set,
                    "snippet": clean_snippet,
                }
            )

        resolved_diagnostics = (
            diagnostics if diagnostics is not None else summarize_diagnostics(None, bundle)
        )

        return {
            "company_id": str(company.company_id),
            "company_name": company.company_name,
            "priority": company.priority,
            "website": redact_sensitive_url(company.website),
            "previous_status": previous_status,
            "status": bundle.status.value,
            "fields_updated": fields_updated,
            "field_updates": field_updates,
            "fields_skipped": fields_skipped,
            "fields_skipped_details": fields_skipped_details,
            "persisted_before": persisted_before,
            "proposed_values": proposed_values,
            "evidence_count": len(evidence_rows),
            "evidence_urls": evidence_urls,
            "evidence_snippets": evidence_snippets,
            "diagnostics": resolved_diagnostics,
            "error_message": redact_sensitive_text(bundle.error_message),
            "needs_manual_review_reason": redact_sensitive_text(bundle.needs_manual_review_reason),
            "duration_ms": bundle.duration_ms,
            "dry_run": dry_run,
        }

    def get_stats(self, session: Session) -> EnrichmentStats:
        total = session.scalar(select(func.count()).select_from(Company)) or 0
        status_rows = session.execute(
            select(CompanyEnrichment.enrichment_status, func.count())
            .group_by(CompanyEnrichment.enrichment_status)
        ).all()
        counts = {status: cnt for status, cnt in status_rows}
        tracked = sum(counts.values())
        untracked_pending = max(0, total - tracked)

        careers_verified = (
            session.scalar(
                select(func.count()).select_from(Company).where(Company.careers_url.is_not(None))
            )
            or 0
        )
        ats_identified = (
            session.scalar(
                select(func.count()).select_from(Company).where(Company.ats_provider != "Unknown")
            )
            or 0
        )
        internship_yes = (
            session.scalar(
                select(func.count())
                .select_from(Company)
                .where(Company.internship_eligible == "Yes")
            )
            or 0
        )

        return EnrichmentStats(
            total_companies=total,
            pending=counts.get("PENDING", 0) + untracked_pending,
            in_progress=counts.get("IN_PROGRESS", 0),
            verified=counts.get("VERIFIED", 0),
            partially_verified=counts.get("PARTIALLY_VERIFIED", 0),
            failed=counts.get("FAILED", 0),
            needs_manual_review=counts.get("NEEDS_MANUAL_REVIEW", 0),
            careers_verified=careers_verified,
            ats_identified=ats_identified,
            internship_yes=internship_yes,
        )

    def apply_audit_correction(
        self,
        session: Session,
        company: Company,
        bundle: CompanyEnrichmentBundle,
        *,
        run_id: uuid.UUID,
        reset_fields_to_default: dict[str, Any] | None = None,
        reason: str = "Phase 2.1 quality audit correction",
    ) -> dict[str, Any]:
        """Safely correct previously misclassified fields on an audited company.

        - Preserves UUIDs, original raw metadata, and all unrelated companies.
        - Marks superseded prior Phase 2 applied evidence as REJECTED rather than deleting history.
        - Re-applies validated fields from the corrected bundle and logs an audit_correction entry.
        """
        now = utcnow()
        enrichment = session.scalar(
            select(CompanyEnrichment).where(CompanyEnrichment.company_id == company.company_id)
        )
        previous_status = enrichment.enrichment_status if enrichment else "PENDING"

        # Mark prior Phase 2 evidence for audited/reset fields as REJECTED to preserve audit history
        prior_evs = session.scalars(
            select(EnrichmentFieldEvidence).where(
                EnrichmentFieldEvidence.company_id == company.company_id,
                EnrichmentFieldEvidence.was_applied.is_(True),
            )
        ).all()
        for ev in prior_evs:
            ev.verification_status = VerificationStatus.REJECTED.value
            ev.was_applied = False
            ev.notes = f"{ev.notes or ''} [Superseded by audit: {reason}]".strip()

        # Reset erroneous Phase 2 fields to safe defaults before applying corrected bundle
        defaults: dict[str, Any] = {
            "careers_url": None,
            "ats_provider": "Unknown",
            "ats_identifier": None,
            "job_source_type": "Unknown",
            "internship_eligible": "Unknown",
            "data_confidence": "Medium",
        }
        if reset_fields_to_default:
            defaults.update(reset_fields_to_default)
        for k, v in defaults.items():
            setattr(company, k, v)
        session.flush()

        # Apply the new validated bundle via normal provenance-tracked path
        outcome = self.apply_bundle(
            session,
            company,
            bundle,
            run_id=run_id,
            previous_status=previous_status,
            dry_run=False,
        )
        # Tag the latest audit log as audit_correction
        latest_log = session.scalar(
            select(EnrichmentAuditLog)
            .where(
                EnrichmentAuditLog.company_id == company.company_id,
                EnrichmentAuditLog.run_id == run_id,
            )
            .order_by(EnrichmentAuditLog.created_at.desc())
        )
        if latest_log is not None:
            latest_log.action = "audit_correction"
            latest_log.error_message = reason
            latest_log.created_at = now
        session.commit()
        outcome["action"] = "audit_correction"
        return outcome
