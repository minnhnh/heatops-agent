from typing import Protocol, runtime_checkable

from heatops.providers.schemas import (
    EnvironmentRequest,
    EnvironmentResult,
    RoutePollResult,
    RouteRequest,
    RouteSubmissionResult,
)


@runtime_checkable
class TemperatureProvider(Protocol):
    """Provider boundary used by orchestration and business services."""

    provider_name: str

    async def get_environment(self, request: EnvironmentRequest) -> EnvironmentResult:
        """Return normalized environmental conditions."""
        ...

    async def create_route(self, request: RouteRequest) -> RouteSubmissionResult:
        """Submit one asynchronous temperature-aware route."""
        ...

    async def read_route(self, activity_id: str) -> RoutePollResult:
        """Read an existing route activity without submitting another."""
        ...
