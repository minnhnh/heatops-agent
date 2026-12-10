import json
from datetime import UTC, datetime

import pytest

from heatops.risk.engine import RiskResult
from heatops.schemas.assessments import RiskLevel
from heatops.summary.generator import SummaryInput, fallback_summary, generate_summary


def summary_input() -> SummaryInput:
    return SummaryInput(
        risk=RiskResult(
            risk_level=RiskLevel.HIGH,
            reasons=["WBGT 29 °C maps to high."],
            recommended_actions=["Reduce outdoor exposure."],
            ruleset_version="demo-1",
            disclaimer="Demo only; not medical advice.",
        ),
        scheduled_at=datetime(2027, 1, 15, 14, tzinfo=UTC),
        provider="mock",
        provider_valid_at=datetime(2027, 1, 15, 14, tzinfo=UTC),
    )


class FakeModel:
    def __init__(self, response: str | Exception) -> None:
        self.response = response
        self.prompt = ""

    async def generate_json(self, *, prompt: str, json_schema: dict[str, object]) -> str:
        self.prompt = prompt
        assert json_schema["type"] == "object"
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


async def test_model_explanation_preserves_fixed_risk_facts() -> None:
    data = summary_input()
    model = FakeModel(json.dumps({"explanation": "Reduce outdoor exposure."}))
    summary = await generate_summary(data, model)

    assert summary.startswith("Heat risk: HIGH.")
    assert "Additional explanation: Reduce outdoor exposure." in summary
    assert "Reduce outdoor exposure." in summary
    assert "mock" in summary
    assert "2027-01-15T14:00:00+00:00" in summary
    assert "summary-v1" in model.prompt
    assert "WBGT 29" in model.prompt
    assert "api_key" not in model.prompt


@pytest.mark.parametrize(
    "response",
    [
        TimeoutError("LLM timeout"),
        "not json",
        '{"explanation":"Risk is low."}',
        '{"explanation":"Temperature will reach 60 °C."}',
        '{"explanation":"Bearer sk-this-is-a-secret-token-123456"}',
        '{"explanation":"okay","risk_level":"low"}',
    ],
)
async def test_unavailable_or_untrusted_model_uses_fallback(response: str | Exception) -> None:
    data = summary_input()
    assert await generate_summary(data, FakeModel(response)) == fallback_summary(data)


async def test_no_model_summary_is_deterministic() -> None:
    data = summary_input()
    assert await generate_summary(data) == await generate_summary(data)
