import asyncio
from dataclasses import dataclass
from enum import StrEnum
from math import atan2, cos, radians, sin, sqrt

from heatops.providers.errors import (
    ProviderAuthenticationError,
    ProviderTemporaryError,
    ProviderTerminalError,
    ProviderValidationError,
)
from heatops.providers.schemas import (
    EnvironmentRequest,
    EnvironmentResult,
    RouteActivityStatus,
    RoutePollResult,
    RouteRequest,
    RouteResult,
    RouteSubmissionResult,
)

EARTH_RADIUS_METERS = 6_371_000
MOCK_WALKING_SPEED_MPS = 1.2


class MockProviderScenario(StrEnum):
    """Deterministic behavior profiles available in development and tests."""

    DIRECT_SUCCESS = "direct_success"
    ASYNC_SUCCESS = "async_success"
    TIMEOUT_ONCE_THEN_SUCCESS = "timeout_once_then_success"
    TERMINAL_FAILURE = "terminal_failure"
    INVALID_CREDENTIALS = "invalid_credentials"


@dataclass(slots=True)
class _MockRouteActivity:
    request: RouteRequest
    poll_count: int = 0


class MockTemperatureProvider:
    """Offline deterministic provider with isolated per-instance activity state."""

    provider_name = "mock"

    def __init__(
        self,
        *,
        scenario: MockProviderScenario = MockProviderScenario.DIRECT_SUCCESS,
        processing_polls: int = 1,
    ) -> None:
        if processing_polls < 1:
            raise ValueError("processing_polls must be at least 1")
        self.scenario = scenario
        self.processing_polls = processing_polls
        self._lock = asyncio.Lock()
        self._routes: dict[str, _MockRouteActivity] = {}
        self._next_activity_number = 1
        self._consumed_timeouts: set[str] = set()

    async def get_environment(self, request: EnvironmentRequest) -> EnvironmentResult:
        """Return fixed normalized conditions or the selected deterministic error."""
        self._raise_if_invalid_credentials()
        async with self._lock:
            self._raise_timeout_once_locked("get_environment")

        if self.scenario is MockProviderScenario.TERMINAL_FAILURE:
            raise ProviderTerminalError(
                "Mock environmental data is unavailable",
                code="MOCK_ENVIRONMENT_FAILURE",
            )

        return EnvironmentResult(
            provider=self.provider_name,
            location=request.location,
            valid_at=request.scheduled_at,
            air_temperature_c=39.0,
            feels_like_temperature_c=43.5,
            relative_humidity_percent=35.0,
            wind_speed_mps=2.5,
            wet_bulb_globe_temperature_c=33.0,
        )

    async def create_route(self, request: RouteRequest) -> RouteSubmissionResult:
        """Create exactly one in-memory route activity per successful call."""
        self._raise_if_invalid_credentials()
        async with self._lock:
            self._raise_timeout_once_locked("create_route")
            activity_id = f"mock-route-{self._next_activity_number:04d}"
            self._next_activity_number += 1
            self._routes[activity_id] = _MockRouteActivity(request=request)
        return RouteSubmissionResult(activity_id=activity_id)

    async def read_route(self, activity_id: str) -> RoutePollResult:
        """Read one route without creating or replacing an activity."""
        self._raise_if_invalid_credentials()
        normalized_activity_id = activity_id.strip()
        if not normalized_activity_id:
            raise ProviderValidationError(
                "Route activity ID must not be empty",
                code="INVALID_ACTIVITY_ID",
            )

        async with self._lock:
            activity = self._routes.get(normalized_activity_id)
            if activity is None:
                raise ProviderValidationError(
                    "Route activity was not found",
                    code="ACTIVITY_NOT_FOUND",
                )

            self._raise_timeout_once_locked(f"read_route:{normalized_activity_id}")
            if self.scenario is MockProviderScenario.TERMINAL_FAILURE:
                return RoutePollResult(
                    activity_id=normalized_activity_id,
                    status=RouteActivityStatus.FAILED,
                    error_code="MOCK_ROUTE_FAILURE",
                    error_message="Mock route processing failed",
                )

            activity.poll_count += 1
            if (
                self.scenario
                in {
                    MockProviderScenario.ASYNC_SUCCESS,
                    MockProviderScenario.TIMEOUT_ONCE_THEN_SUCCESS,
                }
                and activity.poll_count <= self.processing_polls
            ):
                return RoutePollResult(
                    activity_id=normalized_activity_id,
                    status=RouteActivityStatus.PROCESSING,
                )

            return RoutePollResult(
                activity_id=normalized_activity_id,
                status=RouteActivityStatus.COMPLETED,
                result=self._build_route_result(activity.request),
            )

    def _raise_if_invalid_credentials(self) -> None:
        if self.scenario is MockProviderScenario.INVALID_CREDENTIALS:
            raise ProviderAuthenticationError(
                "Mock provider credentials are invalid",
                code="MOCK_INVALID_CREDENTIALS",
            )

    def _raise_timeout_once_locked(self, operation_key: str) -> None:
        if (
            self.scenario is MockProviderScenario.TIMEOUT_ONCE_THEN_SUCCESS
            and operation_key not in self._consumed_timeouts
        ):
            self._consumed_timeouts.add(operation_key)
            raise ProviderTemporaryError(
                "Mock provider timed out once",
                code="MOCK_TIMEOUT",
            )

    def _build_route_result(self, request: RouteRequest) -> RouteResult:
        distance_meters = self._distance_meters(request)
        duration_seconds = max(1, round(distance_meters / MOCK_WALKING_SPEED_MPS))
        return RouteResult(
            provider=self.provider_name,
            origin=request.origin,
            destination=request.destination,
            distance_meters=distance_meters,
            duration_seconds=duration_seconds,
            average_temperature_c=39.5,
            maximum_temperature_c=41.0,
        )

    @staticmethod
    def _distance_meters(request: RouteRequest) -> float:
        origin_latitude = radians(request.origin.latitude)
        destination_latitude = radians(request.destination.latitude)
        latitude_delta = destination_latitude - origin_latitude
        longitude_delta = radians(request.destination.longitude - request.origin.longitude)
        haversine = sin(latitude_delta / 2) ** 2 + (
            cos(origin_latitude) * cos(destination_latitude) * sin(longitude_delta / 2) ** 2
        )
        haversine = min(1.0, max(0.0, haversine))
        angular_distance = 2 * atan2(sqrt(haversine), sqrt(1 - haversine))
        return max(1.0, EARTH_RADIUS_METERS * angular_distance)
