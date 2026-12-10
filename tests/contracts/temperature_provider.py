from datetime import UTC, datetime

from heatops.providers.base import TemperatureProvider
from heatops.providers.schemas import (
    EnvironmentRequest,
    EnvironmentResult,
    RouteActivityStatus,
    RoutePollResult,
    RouteRequest,
    RouteResult,
    RouteSubmissionResult,
)
from heatops.schemas.assessments import Coordinate


def contract_environment_request() -> EnvironmentRequest:
    """Return provider input shared by every contract implementation."""
    return EnvironmentRequest(
        location=Coordinate(latitude=33.4484, longitude=-112.074),
        scheduled_at=datetime(2027, 1, 15, 14, 0, tzinfo=UTC),
        duration_minutes=120,
        reference_temperature_c=35.0,
    )


def contract_route_request() -> RouteRequest:
    """Return route input shared by every contract implementation."""
    return RouteRequest(
        origin=Coordinate(latitude=33.4484, longitude=-112.074),
        destination=Coordinate(latitude=33.455, longitude=-112.066),
        departure_at=datetime(2027, 1, 15, 14, 0, tzinfo=UTC),
    )


class ContractStubTemperatureProvider:
    """Minimal deterministic implementation used to validate the contract itself."""

    def __init__(self, provider_name: str = "contract-stub") -> None:
        self.provider_name = provider_name
        self._routes: dict[str, RouteRequest] = {}

    async def get_environment(self, request: EnvironmentRequest) -> EnvironmentResult:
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
        activity_id = f"activity-{len(self._routes) + 1}"
        self._routes[activity_id] = request
        return RouteSubmissionResult(activity_id=activity_id)

    async def read_route(self, activity_id: str) -> RoutePollResult:
        request = self._routes[activity_id]
        return RoutePollResult(
            activity_id=activity_id,
            status=RouteActivityStatus.COMPLETED,
            result=RouteResult(
                provider=self.provider_name,
                origin=request.origin,
                destination=request.destination,
                distance_meters=1800,
                duration_seconds=1500,
                average_temperature_c=39.5,
                maximum_temperature_c=41.0,
            ),
        )


class TemperatureProviderContract:
    """Tests inherited by every temperature provider implementation."""

    async def test_satisfies_runtime_protocol(self, provider: TemperatureProvider) -> None:
        assert isinstance(provider, TemperatureProvider)
        assert provider.provider_name.strip()

    async def test_returns_normalized_environment_result(
        self,
        provider: TemperatureProvider,
    ) -> None:
        request = contract_environment_request()

        result = await provider.get_environment(request)

        assert isinstance(result, EnvironmentResult)
        assert result.location == request.location
        assert result.valid_at.tzinfo is not None
        assert result.provider == provider.provider_name

    async def test_route_submission_and_read_share_activity_id(
        self,
        provider: TemperatureProvider,
    ) -> None:
        request = contract_route_request()

        submission = await provider.create_route(request)
        polled = await provider.read_route(submission.activity_id)

        assert isinstance(submission, RouteSubmissionResult)
        assert submission.status is RouteActivityStatus.PROCESSING
        assert isinstance(polled, RoutePollResult)
        assert polled.activity_id == submission.activity_id
        assert polled.status in set(RouteActivityStatus)
