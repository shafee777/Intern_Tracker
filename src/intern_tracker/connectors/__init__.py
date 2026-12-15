"""Public ATS job-board connectors and verified board registry."""

from intern_tracker.connectors.ashby import DEFAULT_ASHBY_API_BASE, AshbyConnector
from intern_tracker.connectors.base import (
    JobBoardConnector,
    build_discovery_result,
    build_non_fetch_result,
    is_india_or_remote_india,
    join_unique_locations,
    parse_json_api_response,
)
from intern_tracker.connectors.greenhouse import DEFAULT_GREENHOUSE_API_BASE, GreenhouseConnector
from intern_tracker.connectors.lever import DEFAULT_LEVER_API_BASE, LeverConnector
from intern_tracker.connectors.oracle_cloud import OracleCloudConnector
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
from intern_tracker.connectors.smartrecruiters import (
    DEFAULT_SMARTRECRUITERS_API_BASE,
    SmartRecruitersConnector,
)
from intern_tracker.connectors.workable import DEFAULT_WORKABLE_API_BASE, WorkableConnector
from intern_tracker.connectors.workday import WorkdayConnector

__all__ = [
    "AshbyConnector",
    "CompanyBoardTarget",
    "CompanyDiscoverySummary",
    "ConnectorDiscoveryResult",
    "ConnectorRegistry",
    "DEFAULT_ASHBY_API_BASE",
    "DEFAULT_GREENHOUSE_API_BASE",
    "DEFAULT_LEVER_API_BASE",
    "DEFAULT_SMARTRECRUITERS_API_BASE",
    "DEFAULT_WORKABLE_API_BASE",
    "DiscoveredRawJob",
    "DiscoveryBatchReport",
    "DiscoveryStatus",
    "GreenhouseConnector",
    "JobBoardConnector",
    "LeverConnector",
    "OracleCloudConnector",
    "SUPPORTED_ATS_PROVIDERS",
    "SmartRecruitersConnector",
    "SourceCoverage",
    "VERIFIED_ENRICHMENT_STATUSES",
    "WorkableConnector",
    "WorkdayConnector",
    "build_discovery_result",
    "build_non_fetch_result",
    "is_india_or_remote_india",
    "join_unique_locations",
    "parse_json_api_response",
]
