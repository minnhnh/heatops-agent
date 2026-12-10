from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import SecretStr

from heatops.core.config import Settings
from heatops.providers.errors import (
    ProviderActivityPendingError,
    ProviderAuthenticationError,
    ProviderRateLimitError,
    ProviderTemporaryError,
    ProviderTerminalError,
    ProviderValidationError,
)
from heatops.providers.factory import create_temperature_provider
from heatops.providers.fortyguard import (
    FortyGuardTemperatureProvider,
    _exception_details,
    _safe_error,
)
from heatops.providers.schemas import EnvironmentRequest, RouteActivityStatus
from tests.contracts.temperature_provider import (
    contract_environment_request,
    contract_route_request,
)


class FakeMcpCaller:
    def __init__(self, responses: dict[str, dict[str, Any]]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.tools = {"env_params", "temperature_routing", "temperature_routing_read"}

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((name, arguments))
        return self.responses[name]

    async def list_tools(self) -> set[str]:
        return self.tools


def fake_provider() -> tuple[FortyGuardTemperatureProvider, FakeMcpCaller]:
    caller = FakeMcpCaller(
        {
            "env_params": {
                "result": {
                    "tool": "env_params",
                    "value": {
                        "parameters": {
                            "apparent_temperature_celsius": 41.2,
                            "relative_humidity_percent": 32,
                        }
                    },
                }
            },
            "temperature_routing": {
                "ok": True,
                "result": {
                    "tool": "temperature_routing",
                    "value": {"status": "processing", "activity_id": "route-123"},
                    "activity_id": "route-123",
                },
            },
            "temperature_routing_read": {"data": {"status": "processing"}},
        }
    )
    return FortyGuardTemperatureProvider(caller), caller


async def test_environment_mapping_uses_supplied_reference_and_local_hour() -> None:
    provider, caller = fake_provider()
    request = contract_environment_request()
    result = await provider.get_environment(request)

    assert result.feels_like_temperature_c == 41.2
    assert result.reference_temperature_c == 35
    assert result.valid_at.isoformat() == "2027-01-15T14:00:00+00:00"
    assert result.air_temperature_c is None
    assert result.wind_speed_mps is None
    assert result.wet_bulb_globe_temperature_c is None
    assert caller.calls == [
        (
            "env_params",
            {
                "latitude": 33.4484,
                "longitude": -112.074,
                "temperature": 35.0,
                "date_time": {
                    "filter_type": 1,
                    "start_date": "2027-01-15",
                    "start_time": "07:00",
                },
                "analysis": ["apparent_temperature_celsius", "relative_humidity_percent"],
            },
        )
    ]


async def test_missing_reference_fails_before_billable_tool_call() -> None:
    provider, caller = fake_provider()
    request = contract_environment_request().model_copy(update={"reference_temperature_c": None})
    with pytest.raises(ProviderValidationError, match="reference_temperature_c"):
        await provider.get_environment(request)
    assert caller.calls == []


async def test_environment_uses_previous_local_date_when_utc_crosses_midnight() -> None:
    provider, caller = fake_provider()
    request = contract_environment_request().model_copy(
        update={"scheduled_at": datetime(2025, 9, 20, 2, 0, tzinfo=UTC)}
    )
    await provider.get_environment(request)
    date_time = caller.calls[0][1]["date_time"]
    assert date_time == {
        "filter_type": 1,
        "start_date": "2025-09-19",
        "start_time": "19:00",
    }


async def test_route_submission_and_poll_do_not_resubmit() -> None:
    provider, caller = fake_provider()
    submission = await provider.create_route(contract_route_request())
    processing = await provider.read_route(submission.activity_id)
    assert submission.activity_id == "route-123"
    assert processing.status is RouteActivityStatus.PROCESSING
    assert [name for name, _ in caller.calls] == [
        "temperature_routing",
        "temperature_routing_read",
    ]
    assert caller.calls[1][1] == {"activity_id": "route-123"}
    assert caller.calls[0][1] == {
        "origin": {"lat": 33.4484, "lon": -112.074},
        "destination": {"lat": 33.455, "lon": -112.066},
        "departure_time": "2027-01-15T14:00:00+00:00",
    }


async def test_ambiguous_route_submit_timeout_is_not_retryable() -> None:
    class TimeoutCaller(FakeMcpCaller):
        async def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
            raise ProviderTemporaryError("Request timed out", code="FG_TEMPORARY")

    provider = FortyGuardTemperatureProvider(TimeoutCaller({}))
    with pytest.raises(ProviderTerminalError) as error:
        await provider.create_route(contract_route_request())
    assert error.value.code == "FG_SUBMISSION_UNKNOWN"
    assert error.value.retryable is False


async def test_early_route_read_404_exposes_pending_error() -> None:
    class NotReadyCaller(FakeMcpCaller):
        async def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
            raise ProviderActivityPendingError(
                "FortyGuard activity is not available", code="FG_NOT_FOUND"
            )

    provider = FortyGuardTemperatureProvider(NotReadyCaller({}))
    with pytest.raises(ProviderActivityPendingError):
        await provider.read_route("route-123")


def test_nested_transport_exception_keeps_status_but_not_secret() -> None:
    nested = ExceptionGroup(
        "transport failed", [RuntimeError("HTTP 401 authorization secret=private-key")]
    )
    classified = _safe_error(_exception_details(nested))
    assert isinstance(classified, ProviderAuthenticationError)
    assert "private-key" not in str(classified)


async def test_completed_route_maps_only_explicit_units() -> None:
    provider, caller = fake_provider()
    caller.responses["temperature_routing_read"] = {
        "data": {
            "status": "Completed",
            "result": {
                "selected_route": {
                    "distance_meters": 1234.0,
                    "duration_seconds": 900,
                    "average_temperature_celsius": 38.0,
                    "maximum_temperature_celsius": 42.0,
                }
            },
        }
    }
    poll = await provider.read_route("route-123")
    assert poll.status is RouteActivityStatus.COMPLETED
    assert poll.result is not None
    assert poll.result.maximum_temperature_c == 42


async def test_live_shaped_completed_route_selects_feature_and_converts_units() -> None:
    provider, caller = fake_provider()
    caller.responses["temperature_routing_read"] = {
        "ok": True,
        "result": {
            "tool": "temperature_routing_read",
            "value": {
                "activity_id": "route-123",
                "status": "completed",
                "routes": [
                    {
                        "type": "Feature",
                        "properties": {
                            "selected": False,
                            "distance_km": 4.07,
                            "duration_min": 5.85,
                            "thermal": {"mean_c": 20.804, "peak_c": 21.12},
                        },
                    },
                    {
                        "type": "Feature",
                        "properties": {
                            "selected": True,
                            "distance_km": 4.216,
                            "duration_min": 5.83,
                            "thermal": {"mean_c": 20.885, "peak_c": 21.12},
                        },
                    },
                ],
            },
            "activity_id": "route-123",
        },
    }
    poll = await provider.read_route("route-123")
    assert poll.status is RouteActivityStatus.COMPLETED
    assert poll.result is not None
    assert poll.result.distance_meters == 4216
    assert poll.result.duration_seconds == 350
    assert poll.result.average_temperature_c == 20.885
    assert poll.result.maximum_temperature_c == 21.12


async def test_live_shaped_processing_and_failed_route_statuses() -> None:
    provider, caller = fake_provider()
    caller.responses["temperature_routing_read"] = {
        "result": {"value": {"status": "processing", "activity_id": "route-123"}}
    }
    processing = await provider.read_route("route-123")
    assert processing.status is RouteActivityStatus.PROCESSING

    caller.responses["temperature_routing_read"] = {
        "result": {"value": {"status": "failed", "activity_id": "route-123"}}
    }
    failed = await provider.read_route("route-123")
    assert failed.status is RouteActivityStatus.FAILED
    assert failed.error_code == "FG_ROUTE_FAILED"


async def test_unknown_completed_route_shape_fails_closed() -> None:
    provider, caller = fake_provider()
    caller.responses["temperature_routing_read"] = {
        "status": "completed",
        "routes": [{"distance": 1.2, "duration": 15}],
    }
    with pytest.raises(ProviderTerminalError) as error:
        await provider.read_route("route-123")
    assert error.value.code == "FG_SHAPE"


async def test_missing_tool_fails_connection_probe() -> None:
    provider, caller = fake_provider()
    caller.tools.remove("temperature_routing_read")
    with pytest.raises(ProviderTerminalError) as error:
        await provider.check_connection()
    assert error.value.code == "FG_TOOLS"


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("HTTP 401 with secret=should-not-appear", ProviderAuthenticationError),
        ("429 too many requests", ProviderRateLimitError),
        ("403 plan unavailable", ProviderTerminalError),
    ],
)
def test_error_mapping_does_not_expose_upstream_body(
    message: str, expected: type[Exception]
) -> None:
    error = _safe_error(message)
    assert isinstance(error, expected)
    assert "should-not-appear" not in str(error)


def test_configured_provider_can_be_selected_without_network() -> None:
    settings = Settings(
        _env_file=None,
        temperature_provider="fortyguard",
        fortyguard_api_key=SecretStr("test-only-key"),
    )
    provider = create_temperature_provider(settings)
    assert isinstance(provider, FortyGuardTemperatureProvider)


def test_environment_input_allows_optional_reference_for_mock_mode() -> None:
    request: EnvironmentRequest = contract_environment_request().model_copy(
        update={"reference_temperature_c": None}
    )
    assert request.reference_temperature_c is None
