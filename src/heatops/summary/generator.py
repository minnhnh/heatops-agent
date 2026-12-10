import json
from typing import Protocol

from pydantic import AwareDatetime, Field

from heatops.core.logging import redact_text
from heatops.risk.engine import RiskResult
from heatops.schemas.assessments import StrictSchema

SUMMARY_PROMPT_VERSION = "summary-v1"


class SummaryInput(StrictSchema):
    """Allowlisted facts; excludes request metadata, credentials and raw errors."""

    risk: RiskResult
    scheduled_at: AwareDatetime
    provider: str = Field(min_length=1, max_length=50, pattern=r"^[a-zA-Z0-9_-]+$")
    provider_valid_at: AwareDatetime


class SummaryNarrative(StrictSchema):
    """Optional model selection of an existing, verified sentence."""

    explanation: str = Field(min_length=1, max_length=500)


class StructuredSummaryModel(Protocol):
    """Model boundary accepting a schema and returning a JSON object."""

    async def generate_json(self, *, prompt: str, json_schema: dict[str, object]) -> str: ...


def fallback_summary(data: SummaryInput) -> str:
    """Render a complete, deterministic summary without a model."""
    risk = data.risk
    return "\n".join(
        [
            f"Heat risk: {risk.risk_level.value.upper()}.",
            f"Scheduled: {data.scheduled_at.isoformat()}.",
            f"Source: {data.provider}; conditions valid at {data.provider_valid_at.isoformat()}.",
            "Reasons: " + " ".join(risk.reasons),
            "Actions: " + " ".join(risk.recommended_actions),
            risk.disclaimer,
        ]
    )


async def generate_summary(
    data: SummaryInput,
    model: StructuredSummaryModel | None = None,
) -> str:
    """Use an optional validated explanation while retaining fixed risk facts."""
    base = fallback_summary(data)
    if model is None:
        return base
    prompt_facts = {
        "risk_level": data.risk.risk_level.value,
        "reasons": data.risk.reasons,
        "recommended_actions": data.risk.recommended_actions,
        "scheduled_at": data.scheduled_at.isoformat(),
        "provider": data.provider,
        "provider_valid_at": data.provider_valid_at.isoformat(),
    }
    prompt = (
        f"{SUMMARY_PROMPT_VERSION}. Select exactly one sentence from the supplied "
        "reasons or recommended_actions as explanation. Copy it verbatim. "
        "Do not invent missing data, advice, or a different risk level. "
        "Return only the JSON object matching the provided schema. "
        f"Facts: {json.dumps(prompt_facts, ensure_ascii=False)}"
    )
    try:
        raw = await model.generate_json(
            prompt=prompt,
            json_schema=SummaryNarrative.model_json_schema(),
        )
        explanation = SummaryNarrative.model_validate(json.loads(raw)).explanation.strip()
        allowed = {*data.risk.reasons, *data.risk.recommended_actions}
        if explanation not in allowed:
            return base
        if redact_text(explanation) != explanation:
            return base
        return base + "\nAdditional explanation: " + explanation
    except Exception:
        return base
