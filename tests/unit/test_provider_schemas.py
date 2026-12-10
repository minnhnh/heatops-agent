from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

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

ORIGIN = Coordinate(latitude=33.4484, longitude=-112.074)
DESTINATION = Coordinate(latitude=33.455, longitude=-112.066)
SCHEDULED_AT = datetime(2027, 1, 15, 14, 0, tzinfo=UTC)


def route_result() -> RouteResult:
    """Return one valid normalized route result."""
    return RouteResult(
        provider="mock",
        origin=ORIGIN,
        destination=DESTINATION,
        distance_meters=1800,
        duration_seconds=1500,
        average_temperature_c=39.5,
        maximum_temperature_c=41.0,
    )


def test_environment_models_accept_normalized_domain_data() -> None:
    request = EnvironmentRequest(
        location=ORIGIN,
        scheduled_at=SCHEDULED_AT,
        duration_minutes=120,
    )
    result = EnvironmentResult(
        provider="mock",
        location=ORIGIN,
        valid_at=SCHEDULED_AT,
        air_temperature_c=39,
        feels_like_temperature_c=43,
        relative_humidity_percent=35,
        wind_speed_mps=2.5,
    )

    assert request.scheduled_at.tzinfo is not None
    assert result.relative_humidity_percent == 35


@pytest.mark.parametrize(
    "invalid_fields",
    [
        {"relative_humidity_percent": 101},
        {"wind_speed_mps": -1},
        {"air_temperature_c": 101},
        {"raw_response": {"provider_secret": "must-not-enter-domain"}},
    ],
)
def test_environment_result_rejects_invalid_or_raw_provider_data(
    invalid_fields: dict[str, object],
) -> None:
    fields: dict[str, object] = {
        "provider": "mock",
        "location": ORIGIN,
        "valid_at": SCHEDULED_AT,
        "air_temperature_c": 39,
        "feels_like_temperature_c": 43,
        "relative_humidity_percent": 35,
        "wind_speed_mps": 2.5,
    }
    fields.update(invalid_fields)

    with pytest.raises(ValidationError):
        EnvironmentResult.model_validate(fields)


def test_route_request_requires_distinct_endpoints() -> None:
    with pytest.raises(ValidationError, match="destination must differ"):
        RouteRequest(origin=ORIGIN, destination=ORIGIN, departure_at=SCHEDULED_AT)


def test_route_submission_can_only_start_processing() -> None:
    with pytest.raises(ValidationError, match="processing status"):
        RouteSubmissionResult(
            activity_id="activity-1",
            status=RouteActivityStatus.COMPLETED,
        )


@pytest.mark.parametrize(
    "payload",
    [
        {
            "activity_id": "activity-1",
            "status": RouteActivityStatus.PROCESSING,
            "result": route_result(),
        },
        {
            "activity_id": "activity-1",
            "status": RouteActivityStatus.COMPLETED,
        },
        {
            "activity_id": "activity-1",
            "status": RouteActivityStatus.COMPLETED,
            "result": route_result(),
            "error_code": "UPSTREAM_ERROR",
            "error_message": "Unexpected failure",
        },
        {
            "activity_id": "activity-1",
            "status": RouteActivityStatus.FAILED,
            "error_code": "UPSTREAM_ERROR",
        },
    ],
)
def test_route_poll_result_rejects_inconsistent_status_payload(
    payload: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        RoutePollResult.model_validate(payload)


def test_route_poll_result_accepts_each_consistent_state() -> None:
    processing = RoutePollResult(
        activity_id="activity-1",
        status=RouteActivityStatus.PROCESSING,
    )
    completed = RoutePollResult(
        activity_id="activity-1",
        status=RouteActivityStatus.COMPLETED,
        result=route_result(),
    )
    failed = RoutePollResult(
        activity_id="activity-1",
        status=RouteActivityStatus.FAILED,
        error_code="ROUTE_FAILED",
        error_message="The external route could not be completed",
    )

    assert processing.result is None
    assert completed.result is not None
    assert failed.error_code == "ROUTE_FAILED"


def test_route_result_rejects_maximum_below_average() -> None:
    with pytest.raises(ValidationError, match="maximum_temperature_c"):
        RouteResult(
            provider="mock",
            origin=ORIGIN,
            destination=DESTINATION,
            distance_meters=1800,
            duration_seconds=1500,
            average_temperature_c=40,
            maximum_temperature_c=39,
        )
