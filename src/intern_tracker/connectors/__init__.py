"""Public ATS job-board connectors and verified board registry."""

from intern_tracker.connectors.amazon_jobs import DEFAULT_AMAZON_JOBS_ENDPOINT, AmazonJobsConnector
from intern_tracker.connectors.apple_jobs import DEFAULT_APPLE_SEARCH_URL, AppleJobsConnector
from intern_tracker.connectors.ashby import DEFAULT_ASHBY_API_BASE, AshbyConnector
from intern_tracker.connectors.atlassian import DEFAULT_ATLASSIAN_ALL_JOBS_URL, AtlassianConnector
from intern_tracker.connectors.avature import AvatureConnector
from intern_tracker.connectors.brassring import BrassRingConnector
from intern_tracker.connectors.base import (
    JobBoardConnector,
    build_discovery_result,
    build_non_fetch_result,
    is_india_or_remote_india,
    join_unique_locations,
    parse_json_api_response,
)
from intern_tracker.connectors.deshaw import DEFAULT_DESHAW_URL, DEShawConnector
from intern_tracker.connectors.eightfold import EightfoldConnector
from intern_tracker.connectors.freshteam import FreshteamConnector
from intern_tracker.connectors.goldman import DEFAULT_GOLDMAN_GRAPHQL_URL, GoldmanSachsConnector
from intern_tracker.connectors.google_careers import DEFAULT_GOOGLE_RESULTS_URL, GoogleCareersConnector
from intern_tracker.connectors.greenhouse import DEFAULT_GREENHOUSE_API_BASE, GreenhouseConnector
from intern_tracker.connectors.jazzhr import JazzHRConnector
from intern_tracker.connectors.jsonld_adapter import (
    AsyncRobotsCache,
    crawl_jsonld_careers,
    extract_jobpostings,
    normalize_jsonld_job,
)
from intern_tracker.connectors.jsonld_connector import JsonLdCareersConnector
from intern_tracker.connectors.keka import KekaConnector
from intern_tracker.connectors.kula import KulaConnector
from intern_tracker.connectors.lever import DEFAULT_LEVER_API_BASE, LeverConnector
from intern_tracker.connectors.mynexthire import MyNextHireConnector
from intern_tracker.connectors.oracle_cloud import OracleCloudConnector
from intern_tracker.connectors.phenom import PhenomConnector
from intern_tracker.connectors.pyjamahr import PyjamaHRConnector
from intern_tracker.connectors.radancy import RadancyConnector
from intern_tracker.connectors.reczee import ReczeeConnector
from intern_tracker.connectors.registry import (
    SUPPORTED_ATS_PROVIDERS,
    VERIFIED_ENRICHMENT_STATUSES,
    ConnectorRegistry,
)
from intern_tracker.connectors.sapsf import SAPSuccessFactorsConnector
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
from intern_tracker.connectors.trakstar import TrakstarConnector
from intern_tracker.connectors.ukg_pro import UKGProConnector
from intern_tracker.connectors.upstox_careers import UpstoxCareersConnector
from intern_tracker.connectors.workable import DEFAULT_WORKABLE_API_BASE, WorkableConnector
from intern_tracker.connectors.workday import WorkdayConnector
from intern_tracker.connectors.zoho_recruit import ZohoRecruitConnector

__all__ = [
    "AmazonJobsConnector",
    "AppleJobsConnector",
    "AshbyConnector",
    "AsyncRobotsCache",
    "AtlassianConnector",
    "AvatureConnector",
    "BrassRingConnector",
    "CompanyBoardTarget",
    "CompanyDiscoverySummary",
    "ConnectorDiscoveryResult",
    "ConnectorRegistry",
    "DEFAULT_AMAZON_JOBS_ENDPOINT",
    "DEFAULT_APPLE_SEARCH_URL",
    "DEFAULT_ASHBY_API_BASE",
    "DEFAULT_ATLASSIAN_ALL_JOBS_URL",
    "DEFAULT_DESHAW_URL",
    "DEFAULT_GOLDMAN_GRAPHQL_URL",
    "DEFAULT_GOOGLE_RESULTS_URL",
    "DEFAULT_GREENHOUSE_API_BASE",
    "DEFAULT_LEVER_API_BASE",
    "DEFAULT_SMARTRECRUITERS_API_BASE",
    "DEFAULT_WORKABLE_API_BASE",
    "DEShawConnector",
    "DiscoveredRawJob",
    "DiscoveryBatchReport",
    "DiscoveryStatus",
    "EightfoldConnector",
    "FreshteamConnector",
    "GoldmanSachsConnector",
    "GoogleCareersConnector",
    "GreenhouseConnector",
    "JazzHRConnector",
    "JobBoardConnector",
    "JsonLdCareersConnector",
    "KekaConnector",
    "KulaConnector",
    "LeverConnector",
    "MyNextHireConnector",
    "OracleCloudConnector",
    "PhenomConnector",
    "PyjamaHRConnector",
    "RadancyConnector",
    "ReczeeConnector",
    "SAPSuccessFactorsConnector",
    "SUPPORTED_ATS_PROVIDERS",
    "SmartRecruitersConnector",
    "SourceCoverage",
    "TrakstarConnector",
    "UKGProConnector",
    "UpstoxCareersConnector",
    "VERIFIED_ENRICHMENT_STATUSES",
    "WorkableConnector",
    "WorkdayConnector",
    "ZohoRecruitConnector",
    "build_discovery_result",
    "build_non_fetch_result",
    "crawl_jsonld_careers",
    "extract_jobpostings",
    "is_india_or_remote_india",
    "join_unique_locations",
    "normalize_jsonld_job",
    "parse_json_api_response",
]
