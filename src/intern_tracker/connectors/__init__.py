"""Public ATS job-board connectors (Greenhouse & Lever) and board registry."""

from intern_tracker.connectors.base import (
    JobBoardConnector,
    build_non_fetch_result,
    parse_json_api_response,
)
from intern_tracker.connectors.greenhouse import DEFAULT_GREENHOUSE_API_BASE, GreenhouseConnector
from intern_tracker.connectors.lever import DEFAULT_LEVER_API_BASE, LeverConnector
from intern_tracker.connectors.registry import (
    SUPPORTED_ATS_PROVIDERS,
    VERIFIED_ENRICHMENT_STATUSES,
    ConnectorRegistry,
)
from intern_tracker.connectors.schemas import (
    CompanyBoardTarget,
    CompanyDiscoverySummary,
    ConnectorDiscoveryResult,
    DiscoveredRawJob,
    DiscoveryBatchReport,
    DiscoveryStatus,
    SourceCoverage,
)

__all__ = [
    "CompanyBoardTarget",
    "CompanyDiscoverySummary",
    "ConnectorDiscoveryResult",
    "ConnectorRegistry",
    "DEFAULT_GREENHOUSE_API_BASE",
    "DEFAULT_LEVER_API_BASE",
    "DiscoveredRawJob",
    "DiscoveryBatchReport",
    "DiscoveryStatus",
    "GreenhouseConnector",
    "JobBoardConnector",
    "LeverConnector",
    "SUPPORTED_ATS_PROVIDERS",
    "SourceCoverage",
    "VERIFIED_ENRICHMENT_STATUSES",
    "build_non_fetch_result",
    "parse_json_api_response",
]
