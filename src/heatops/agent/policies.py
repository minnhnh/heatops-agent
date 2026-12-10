from heatops.agent.schemas import PlannedToolName, PlannerDecision
from heatops.schemas.assessments import AssessmentRequest

MAX_TOOL_CALLS = 2


class PlannerPolicyError(ValueError):
    """A proposed plan violates the fixed tool access policy."""


def validate_plan(decision: PlannerDecision, request: AssessmentRequest) -> None:
    """Require the exact tools needed by the validated request, in safe order."""
    if decision.requires_approval:
        raise PlannerPolicyError("approval-required plans are not supported")
    if len(decision.tools) > MAX_TOOL_CALLS:
        raise PlannerPolicyError("tool call limit exceeded")
    actual = [tool.name for tool in decision.tools]
    expected = [PlannedToolName.ENVIRONMENT.value]
    if request.routing.enabled and request.routing.destination is not None:
        expected.append(PlannedToolName.ROUTING.value)
    if actual != expected:
        raise PlannerPolicyError(
            "plan contains an unknown, duplicate, unnecessary, or missing tool"
        )
