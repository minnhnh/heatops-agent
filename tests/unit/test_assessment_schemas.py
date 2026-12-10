from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from heatops.schemas.assessments import AssessmentRequest


def valid_request_data() -> dict[str, object]:
    """Return a fresh valid request dictionary for schema tests."""
    return {
        "location": {"latitude": 33.4484, "longitude": -112.074},
        "scheduled_at": datetime(2027, 1, 15, 14, 0, tzinfo=UTC),
        "activity_type": "outdoor_maintenance",
        "duration_minutes": 120,
        "routing": {
            "enabled": True,
            "destination": {"latitude": 33.455, "longitude": -112.066},
        },
        "notification": {"channel": "slack"},
    }


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("latitude", -90.01),
        ("latitude", 90.01),
        ("longitude", -180.01),
        ("longitude", 180.01),
    ],
)
def test_coordinate_range_is_validated(field: str, value: float) -> None:
    data = valid_request_data()
    location = data["location"]
    assert isinstance(location, dict)
    location[field] = value

    with pytest.raises(ValidationError):
        AssessmentRequest.model_validate(data)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("latitude", -90),
        ("latitude", 90),
        ("longitude", -180),
        ("longitude", 180),
    ],
)
def test_coordinate_boundary_is_accepted(field: str, value: float) -> None:
    data = valid_request_data()
    location = data["location"]
    assert isinstance(location, dict)
    location[field] = value

    request = AssessmentRequest.model_validate(data)

    assert getattr(request.location, field) == value


def test_scheduled_at_requires_timezone() -> None:
    data = valid_request_data()
    data["scheduled_at"] = datetime(2027, 1, 15, 14, 0)

    with pytest.raises(ValidationError, match="timezone_aware"):
        AssessmentRequest.model_validate(data)


@pytest.mark.parametrize("duration", [0, 1441])
def test_duration_is_bounded(duration: int) -> None:
    data = valid_request_data()
    data["duration_minutes"] = duration

    with pytest.raises(ValidationError):
        AssessmentRequest.model_validate(data)


def test_routing_requires_destination_when_enabled() -> None:
    data = valid_request_data()
    data["routing"] = {"enabled": True}

    with pytest.raises(ValidationError, match="destination is required"):
        AssessmentRequest.model_validate(data)


def test_routing_rejects_destination_when_disabled() -> None:
    data = valid_request_data()
    data["routing"] = {
        "enabled": False,
        "destination": {"latitude": 33.455, "longitude": -112.066},
    }

    with pytest.raises(ValidationError, match="destination must be omitted"):
        AssessmentRequest.model_validate(data)


def test_route_destination_must_differ_from_origin() -> None:
    data = valid_request_data()
    data["routing"] = {
        "enabled": True,
        "destination": {"latitude": 33.4484, "longitude": -112.074},
    }

    with pytest.raises(ValidationError, match="must differ"):
        AssessmentRequest.model_validate(data)


def test_unknown_fields_are_rejected() -> None:
    data = valid_request_data()
    data["unexpected"] = "value"

    with pytest.raises(ValidationError, match="extra_forbidden"):
        AssessmentRequest.model_validate(data)


def test_valid_request_is_normalized() -> None:
    request = AssessmentRequest.model_validate(valid_request_data())

    assert request.location.latitude == 33.4484
    assert request.scheduled_at.tzinfo is not None
    assert request.routing.destination is not None
    assert request.notification.channel == "slack"


def test_routing_and_notification_have_safe_defaults() -> None:
    data = valid_request_data()
    data.pop("routing")
    data.pop("notification")

    request = AssessmentRequest.model_validate(data)

    assert request.routing.enabled is False
    assert request.routing.destination is None
    assert request.notification.channel == "none"
