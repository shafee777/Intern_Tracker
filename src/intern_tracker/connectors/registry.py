"""Connector registry & verified company-to-board mapping without identifier fabrication."""

from __future__ import annotations

from intern_tracker.connectors.base import JobBoardConnector, build_non_fetch_result
from intern_tracker.connectors.greenhouse import GreenhouseConnector
from intern_tracker.connectors.lever import LeverConnector
from intern_tracker.connectors.schemas import (
    CompanyBoardTarget,
    ConnectorDiscoveryResult,
    DiscoveryStatus,
)
from intern_tracker.db.models import Company, CompanyEnrichment

SUPPORTED_ATS_PROVIDERS = {"Greenhouse", "Lever"}
VERIFIED_ENRICHMENT_STATUSES = {"VERIFIED", "PARTIALLY_VERIFIED"}


class ConnectorRegistry:
    """Resolves verified Greenhouse and Lever company records to concrete connectors."""

    def __init__(
        self,
        *,
        greenhouse_connector: GreenhouseConnector | None = None,
        lever_connector: LeverConnector | None = None,
    ) -> None:
        self._connectors: dict[str, JobBoardConnector] = {
            "Greenhouse": greenhouse_connector or GreenhouseConnector(),
            "Lever": lever_connector or LeverConnector(),
        }

    def get_connector(self, ats_provider: str | None) -> JobBoardConnector | None:
        provider = (ats_provider or "").strip()
        return self._connectors.get(provider)

    def resolve_company_target(
        self,
        company: Company,
        enrichment: CompanyEnrichment | None,
        *,
        require_verified: bool = True,
    ) -> tuple[CompanyBoardTarget, JobBoardConnector | None, ConnectorDiscoveryResult | None]:
        """Resolve a Company record to a verified target & connector.

        Never fabricates ats_identifier from company_name or website.
        Returns UNSUPPORTED for non-Greenhouse/non-Lever ATS providers, and
        FAILED for missing board identifiers or unverified enrichment when required.
        """
        provider = (company.ats_provider or "").strip() or "Unknown"
        board_id = (company.ats_identifier or "").strip() or None
        enr_status = enrichment.enrichment_status if enrichment is not None else "PENDING"
        source_scope = (
            f"{provider.lower()}:{board_id}" if board_id else f"{provider.lower()}:missing"
        )

        target = CompanyBoardTarget(
            company_id=company.company_id,
            company_name=company.company_name,
            ats_provider=provider,
            ats_identifier=board_id,
            source_scope=source_scope,
            enrichment_status=enr_status,
            careers_url=company.careers_url,
        )

        connector = self.get_connector(provider)
        if connector is None:
            return (
                target,
                None,
                build_non_fetch_result(
                    target,
                    connector_name=f"unsupported_{provider.lower().replace(' ', '_')}",
                    status=DiscoveryStatus.UNSUPPORTED,
                    error_details=(
                        f"ATS provider '{provider}' for '{company.company_name}' is unsupported in "
                        "Checkpoint 4 (only Greenhouse and Lever are supported)."
                    ),
                ),
            )

        if not board_id:
            return (
                target,
                connector,
                build_non_fetch_result(
                    target,
                    connector_name=connector.connector_name,
                    status=DiscoveryStatus.FAILED,
                    error_details=(
                        f"Missing verified ats_identifier for {provider} company "
                        f"'{company.company_name}'; refusing to infer slug from company name."
                    ),
                ),
            )

        if require_verified and enr_status not in VERIFIED_ENRICHMENT_STATUSES:
            return (
                target,
                connector,
                build_non_fetch_result(
                    target,
                    connector_name=connector.connector_name,
                    status=DiscoveryStatus.FAILED,
                    error_details=(
                        f"Company '{company.company_name}' has {provider} identifier '{board_id}' "
                        f"but enrichment_status is '{enr_status}' (verified enrichment required)."
                    ),
                ),
            )

        return target, connector, None
