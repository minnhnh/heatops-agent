from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from heatops.providers.schemas import EnvironmentResult, RouteResult
from heatops.risk.engine import RiskInput, RiskThresholds, assess_risk, load_risk_thresholds
from heatops.schemas.assessments import Coordinate, RiskLevel


def risk_input(
    wbgt: float | None, *, duration: int = 30, route_max: float | None = None
) -> RiskInput:
    origin = Coordinate(latitude=33.4, longitude=-112.0)
    route = None
    if route_max is not None:
        route = RouteResult(
            provider="mock",
            origin=origin,
            destination=Coordinate(latitude=33.5, longitude=-112.1),
            distance_meters=1000,
            duration_seconds=900,
            average_temperature_c=min(route_max, 25),
            maximum_temperature_c=route_max,
        )
    return RiskInput(
        environment=EnvironmentResult(
            provider="mock",
            location=origin,
            valid_at=datetime(2027, 1, 1, tzinfo=UTC),
            air_temperature_c=30,
            feels_like_temperature_c=37,
            relative_humidity_percent=40,
            wind_speed_mps=2,
            wet_bulb_globe_temperature_c=wbgt,
        ),
        duration_minutes=duration,
        route=route,
    )


@pytest.mark.parametrize(
    ("wbgt", "expected"),
    [
        (25.99, RiskLevel.LOW),
        (26.0, RiskLevel.MODERATE),
        (26.01, RiskLevel.MODERATE),
        (28.99, RiskLevel.MODERATE),
        (29.0, RiskLevel.HIGH),
        (29.01, RiskLevel.HIGH),
        (31.99, RiskLevel.HIGH),
        (32.0, RiskLevel.EXTREME),
        (32.01, RiskLevel.EXTREME),
    ],
)
def test_wbgt_threshold_boundaries(wbgt: float, expected: RiskLevel) -> None:
    assert assess_risk(risk_input(wbgt), load_risk_thresholds()).risk_level is expected


@pytest.mark.parametrize(
    ("feels_like", "expected"),
    [
        (31.99, RiskLevel.LOW),
        (32.0, RiskLevel.MODERATE),
        (32.01, RiskLevel.MODERATE),
        (37.99, RiskLevel.MODERATE),
        (38.0, RiskLevel.HIGH),
        (38.01, RiskLevel.HIGH),
        (43.99, RiskLevel.HIGH),
        (44.0, RiskLevel.EXTREME),
        (44.01, RiskLevel.EXTREME),
    ],
)
def test_feels_like_fallback_boundaries(feels_like: float, expected: RiskLevel) -> None:
    data = risk_input(None)
    data.environment.feels_like_temperature_c = feels_like
    assert assess_risk(data, load_risk_thresholds()).risk_level is expected


@pytest.mark.parametrize(
    ("route_max", "expected"),
    [
        (34.99, RiskLevel.LOW),
        (35.0, RiskLevel.MODERATE),
        (35.01, RiskLevel.MODERATE),
        (39.99, RiskLevel.MODERATE),
        (40.0, RiskLevel.HIGH),
        (40.01, RiskLevel.HIGH),
        (44.99, RiskLevel.HIGH),
        (45.0, RiskLevel.EXTREME),
        (45.01, RiskLevel.EXTREME),
    ],
)
def test_route_max_threshold_boundaries(route_max: float, expected: RiskLevel) -> None:
    assert (
        assess_risk(risk_input(20, route_max=route_max), load_risk_thresholds()).risk_level
        is expected
    )


def test_duration_boundary_and_extreme_cap() -> None:
    rules = load_risk_thresholds()
    assert assess_risk(risk_input(26, duration=119), rules).risk_level is RiskLevel.MODERATE
    elevated = assess_risk(risk_input(26, duration=120), rules)
    assert elevated.risk_level is RiskLevel.HIGH
    assert any("Duration 120" in reason for reason in elevated.reasons)
    assert assess_risk(risk_input(33, duration=120), rules).risk_level is RiskLevel.EXTREME


def test_same_input_and_rules_are_deterministic() -> None:
    data = risk_input(29, duration=120, route_max=45)
    rules = load_risk_thresholds()
    first = assess_risk(data, rules)
    assert first == assess_risk(data, rules)
    assert first.ruleset_version == "demo-2026-12-01"
    assert "not medical advice" in first.disclaimer
    assert first.recommended_actions


def test_thresholds_must_be_increasing() -> None:
    rules = load_risk_thresholds().model_dump()
    rules["wbgt_c"] = [26, 26, 32]
    with pytest.raises(ValidationError):
        RiskThresholds.model_validate(rules)
