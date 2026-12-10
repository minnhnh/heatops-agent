from enum import StrEnum

from pydantic import Field

from heatops.schemas.assessments import StrictSchema


class PlannedToolName(StrEnum):
    ENVIRONMENT = "env_params"
    ROUTING = "temperature_routing"


class PlannedTool(StrictSchema):
    name: str = Field(min_length=1, max_length=100)
    reason: str = Field(min_length=1, max_length=300)


class PlannerDecision(StrictSchema):
    tools: list[PlannedTool] = Field(min_length=1)
    requires_approval: bool = False


class PersistedPlan(StrictSchema):
    prompt_version: str
    source: str
    tools: list[PlannedTool]
    requires_approval: bool
    fallback_reason: str | None = None
