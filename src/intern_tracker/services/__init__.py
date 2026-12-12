"""Service layer exports."""

from intern_tracker.services.ats_detection import ATSDetectionService
from intern_tracker.services.careers_discovery import CareersDiscoveryService
from intern_tracker.services.company_research import CompanyResearchService
from intern_tracker.services.contact_discovery import ContactDiscoveryService
from intern_tracker.services.db_updater import EnrichmentRepository
from intern_tracker.services.deepseek_integration import (
    run_deepseek_integration,
    write_deepseek_integration_report,
)
from intern_tracker.services.enrichment_service import CompanyEnrichmentService
from intern_tracker.services.job_discovery_service import JobDiscoveryService
from intern_tracker.services.job_repository import JobDiscoveryRepository
from intern_tracker.services.manual_verification import (
    ManualVerificationItem,
    apply_manual_verifications,
)
from intern_tracker.services.report_service import generate_enrichment_report
from intern_tracker.services.seed_loader import load_companies_from_json
from intern_tracker.services.validation_report_service import (
    build_full_validation_report,
    capture_persisted_snapshot,
    run_full_validation_audit,
    write_validation_report_files,
)

__all__ = [
    "ATSDetectionService",
    "CareersDiscoveryService",
    "CompanyEnrichmentService",
    "CompanyResearchService",
    "ContactDiscoveryService",
    "EnrichmentRepository",
    "JobDiscoveryRepository",
    "JobDiscoveryService",
    "ManualVerificationItem",
    "apply_manual_verifications",
    "build_full_validation_report",
    "capture_persisted_snapshot",
    "generate_enrichment_report",
    "load_companies_from_json",
    "run_deepseek_integration",
    "run_full_validation_audit",
    "write_deepseek_integration_report",
    "write_validation_report_files",
]
