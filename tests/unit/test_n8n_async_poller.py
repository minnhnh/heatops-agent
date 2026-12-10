import json
from pathlib import Path

from tests.unit.test_n8n_assessment_workflow import run_code_node

POLLER = Path(__file__).resolve().parents[2] / "n8n" / "workflows" / "async-poller.json"


def test_poller_export_limits_batch_and_only_uses_read_endpoint() -> None:
    workflow = json.loads(POLLER.read_text(encoding="utf-8"))
    nodes = {node["name"]: node for node in workflow["nodes"]}
    assert workflow["active"] is False
    assert nodes["Every Minute"]["parameters"]["rule"]["interval"][0] == {
        "field": "minutes",
        "minutesInterval": 1,
    }
    list_params = nodes["List Waiting Jobs"]["parameters"]
    assert list_params["url"] == "http://api:8000/api/v1/internal/assessments"
    assert {row["name"]: row["value"] for row in list_params["queryParameters"]["parameters"]} == {
        "status": "waiting_external",
        "limit": "25",
        "offset": "0",
    }
    assert all(
        node["parameters"].get("authentication") == "genericCredentialType"
        and node["parameters"].get("genericAuthType") == "httpHeaderAuth"
        for node in nodes.values()
        if node["type"] == "n8n-nodes-base.httpRequest"
    )
    urls = [
        node["parameters"].get("url", "")
        for node in nodes.values()
        if node["type"] == "n8n-nodes-base.httpRequest"
    ]
    assert not any("temperature_routing_submit" in url or "create_route" in url for url in urls)
    assert "'/poll'" in nodes["Poll Existing Activity"]["parameters"]["url"]
    assert "'/evaluate'" in nodes["Evaluate Risk"]["parameters"]["url"]
    assert "'/summarize'" in nodes["Summarize Assessment"]["parameters"]["url"]
    assert "credentials" not in POLLER.read_text(encoding="utf-8")


def test_poller_connections_complete_only_completed_jobs() -> None:
    workflow = json.loads(POLLER.read_text(encoding="utf-8"))
    connections = workflow["connections"]
    assert connections["Route Completed?"]["main"][0][0]["node"] == "Evaluate Risk"
    assert connections["Evaluate Risk"]["main"][0][0]["node"] == "Summarize Assessment"
    assert connections["Route Completed?"]["main"][1][0]["node"] == "Route Failed?"
    assert connections["Route Failed?"]["main"][0][0]["node"] == "Prepare Error Event"
    assert connections["Route Failed?"]["main"][1] == []


def test_poller_expands_at_most_25_waiting_jobs() -> None:
    workflow = json.loads(POLLER.read_text(encoding="utf-8"))
    expand_code = next(
        node["parameters"]["jsCode"]
        for node in workflow["nodes"]
        if node["name"] == "Expand Waiting Jobs"
    )
    assert ".slice(0, 25)" in expand_code
    response: dict[str, object] = {
        "items": [{"job_id": str(index), "status": "waiting_external"} for index in range(30)]
    }
    result = run_code_node("Expand Waiting Jobs", response, workflow_path=POLLER)
    assert result["job_id"] == "0"


def test_poller_classifies_processing_completed_failed_and_api_errors() -> None:
    expected = [
        (
            {
                "statusCode": 200,
                "body": {
                    "job_id": "a",
                    "activity_status": "processing",
                    "status": "waiting_external",
                },
            },
            "processing",
        ),
        (
            {
                "statusCode": 200,
                "body": {"job_id": "a", "activity_status": "completed", "status": "evaluating"},
            },
            "completed",
        ),
        (
            {
                "statusCode": 200,
                "body": {"job_id": "a", "activity_status": "failed", "status": "failed"},
            },
            "failed",
        ),
        ({"statusCode": 503, "body": {}}, "api_error"),
    ]
    for response, kind in expected:
        assert run_code_node("Classify Poll Result", response, workflow_path=POLLER)["kind"] == kind
