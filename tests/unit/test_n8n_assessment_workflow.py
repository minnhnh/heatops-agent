import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from heatops.schemas.assessments import AssessmentRequest

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / "n8n" / "workflows" / "assessment-webhook.json"
POLLER = ROOT / "n8n" / "workflows" / "async-poller.json"
SAMPLE = ROOT / "n8n" / "samples" / "assessment-request.json"


def test_webhook_export_has_secure_trigger_and_complete_response_paths() -> None:
    workflow = json.loads(WORKFLOW.read_text(encoding="utf-8"))
    nodes = {node["name"]: node for node in workflow["nodes"]}
    connections = workflow["connections"]

    assert workflow["active"] is False
    assert nodes["Receive Assessment"]["parameters"]["authentication"] == "headerAuth"
    assert nodes["Receive Assessment"]["parameters"]["responseMode"] == "responseNode"
    assert nodes["Receive Assessment"]["parameters"]["httpMethod"] == "POST"
    assert nodes["Create Assessment"]["parameters"]["url"] == ("http://api:8000/api/v1/assessments")
    assert nodes["Create Assessment"]["parameters"]["options"]["response"]["response"] == {
        "fullResponse": True,
        "neverError": True,
    }
    assert nodes["Create Assessment"]["onError"] == "continueRegularOutput"
    assert connections["Input Valid?"]["main"][1][0]["node"] == "Respond to Caller"
    assert connections["Classify API Response"]["main"][0][0]["node"] == ("Respond to Caller")
    assert "credentials" not in WORKFLOW.read_text(encoding="utf-8")
    assert "replace-with-a-long-random-value" not in WORKFLOW.read_text(encoding="utf-8")


def test_webhook_sample_matches_assessment_contract() -> None:
    request = AssessmentRequest.model_validate_json(SAMPLE.read_text(encoding="utf-8"))
    assert request.routing.enabled is True
    assert request.routing.destination is not None


def run_code_node(
    node_name: str,
    item: dict[str, object],
    *,
    workflow_path: Path = WORKFLOW,
) -> dict[str, Any]:
    """Exercise exported JavaScript with the same first-item shape as n8n."""
    if shutil.which("node") is None:
        pytest.skip("Node.js is not installed")
    workflow = json.loads(workflow_path.read_text(encoding="utf-8"))
    code = next(
        node["parameters"]["jsCode"] for node in workflow["nodes"] if node["name"] == node_name
    )
    runner = (
        "const source = process.argv[1];"
        "const item = JSON.parse(process.argv[2]);"
        "const input = {first: () => ({json: item}), all: () => [{json: item}]};"
        "const result = new Function('$input', source)(input);"
        "console.log(JSON.stringify(result[0].json));"
    )
    result = subprocess.run(
        ["node", "-e", runner, code, json.dumps(item)],
        capture_output=True,
        text=True,
        check=True,
    )
    parsed: dict[str, Any] = json.loads(result.stdout)
    return parsed


def test_normalize_forwards_stable_key_and_payload() -> None:
    sample = json.loads(SAMPLE.read_text(encoding="utf-8"))
    normalized = run_code_node(
        "Normalize Input",
        {"headers": {"idempotency-key": "same-request"}, "body": sample},
    )
    assert normalized["valid"] is True
    assert normalized["idempotencyKey"] == "same-request"
    assert normalized["payload"] == sample


def test_normalize_rejects_missing_idempotency_key() -> None:
    normalized = run_code_node("Normalize Input", {"headers": {}, "body": {}})
    assert normalized["valid"] is False
    assert normalized["statusCode"] == 400
    assert normalized["response"]["error"]["code"] == "invalid_idempotency_key"


@pytest.mark.parametrize(
    ("upstream", "expected_status", "expected_code"),
    [
        (
            {
                "statusCode": 201,
                "body": {"job_id": "job-1", "status": "evaluating", "created": True},
            },
            201,
            None,
        ),
        (
            {
                "statusCode": 200,
                "body": {"job_id": "job-1", "status": "evaluating", "created": False},
            },
            200,
            None,
        ),
        (
            {"statusCode": 422, "body": {"error": {"code": "validation_error"}}},
            422,
            "validation_error",
        ),
        ({"statusCode": 503, "body": {}}, 502, "assessment_api_unavailable"),
        ({"error": "connection refused"}, 502, "assessment_api_unavailable"),
    ],
)
def test_classify_api_response(
    upstream: dict[str, object], expected_status: int, expected_code: str | None
) -> None:
    classified = run_code_node("Classify API Response", upstream)
    assert classified["statusCode"] == expected_status
    if expected_code is None:
        assert classified["response"]["job_id"] == "job-1"
    else:
        assert classified["response"]["error"]["code"] == expected_code
