"""Temperature provider contracts and provider-independent domain models."""

from heatops.providers.base import TemperatureProvider
from heatops.providers.mock import MockProviderScenario, MockTemperatureProvider
from heatops.providers.schemas import (
    EnvironmentRequest,
    EnvironmentResult,
    RoutePollResult,
    RouteRequest,
    RouteSubmissionResult,
)

__all__ = [
    "EnvironmentRequest",
    "EnvironmentResult",
    "MockProviderScenario",
    "MockTemperatureProvider",
    "RoutePollResult",
    "RouteRequest",
    "RouteSubmissionResult",
    "TemperatureProvider",
]
