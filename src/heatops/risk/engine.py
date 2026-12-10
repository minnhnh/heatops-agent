import json
from pathlib import Path
from typing import Self

from pydantic import Field, model_validator

from heatops.providers.schemas import EnvironmentResult, RouteResult
from heatops.schemas.assessments import RiskLevel, StrictSchema

DEFAULT_RULES_PATH = Path("config/risk-thresholds.yaml")
LEVELS = (RiskLevel.LOW, RiskLevel.MODERATE, RiskLevel.HIGH, RiskLevel.EXTREME)


class RiskThresholds(StrictSchema):
    """Validated thresholds; JSON syntax is used because JSON is valid YAML."""

    ruleset_version: str = Field(min_length=1)
    disclaimer: str = Field(min_length=1)
    wbgt_c: tuple[float, float, float]
    feels_like_c: tuple[float, float, float]
    route_max_c: tuple[float, float, float]
    long_duration_minutes: int = Field(ge=1, le=1440)

    @model_validator(mode="after")
    def increasing_thresholds(self) -> Self:
        for thresholds in (self.wbgt_c, self.feels_like_c, self.route_max_c):
            if not thresholds[0] < thresholds[1] < thresholds[2]:
                raise ValueError("risk thresholds must be strictly increasing")
        return self


class RiskInput(StrictSchema):
    """Provider-independent facts required for an operational assessment."""

    environment: EnvironmentResult
    duration_minutes: int = Field(ge=1, le=1440)
    route: RouteResult | None = None


class RiskResult(StrictSchema):
    """Explainable risk output persisted as JSON on the assessment job."""

    risk_level: RiskLevel
    reasons: list[str] = Field(min_length=1)
    recommended_actions: list[str] = Field(min_length=1)
    ruleset_version: str
    disclaimer: str


def load_risk_thresholds(path: Path = DEFAULT_RULES_PATH) -> RiskThresholds:
    """Load the versioned JSON-compatible YAML with strict validation."""
    return RiskThresholds.model_validate(json.loads(path.read_text(encoding="utf-8")))


def _severity(value: float, thresholds: tuple[float, float, float]) -> int:
    return sum(value >= threshold for threshold in thresholds)


def assess_risk(data: RiskInput, rules: RiskThresholds) -> RiskResult:
    """Classify heat exposure using fixed, auditable demo rules."""
    wbgt = data.environment.wet_bulb_globe_temperature_c
    if wbgt is not None:
        metric_name = "WBGT"
        metric_value = wbgt
        thresholds = rules.wbgt_c
    else:
        metric_name = "feels-like temperature"
        metric_value = data.environment.feels_like_temperature_c
        thresholds = rules.feels_like_c

    severity = _severity(metric_value, thresholds)
    reasons = [f"{metric_name} {metric_value:g} °C maps to {LEVELS[severity].value}."]

    if data.route is not None:
        route_severity = _severity(data.route.maximum_temperature_c, rules.route_max_c)
        if route_severity > severity:
            severity = route_severity
            reasons.append(
                f"Route maximum {data.route.maximum_temperature_c:g} °C raises risk to "
                f"{LEVELS[severity].value}."
            )

    if data.duration_minutes >= rules.long_duration_minutes and severity < 3:
        severity += 1
        reasons.append(
            f"Duration {data.duration_minutes} min meets the long-exposure rule "
            f"({rules.long_duration_minutes} min); risk increases one level."
        )

    actions = {
        RiskLevel.LOW: ["Monitor conditions and provide drinking water."],
        RiskLevel.MODERATE: ["Plan regular breaks and monitor workers for heat stress."],
        RiskLevel.HIGH: ["Reduce outdoor exposure and arrange frequent cooling breaks."],
        RiskLevel.EXTREME: ["Postpone non-essential outdoor work and use local safety procedures."],
    }
    level = LEVELS[severity]
    return RiskResult(
        risk_level=level,
        reasons=reasons,
        recommended_actions=actions[level],
        ruleset_version=rules.ruleset_version,
        disclaimer=rules.disclaimer,
    )
