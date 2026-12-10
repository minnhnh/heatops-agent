import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NOTIFIER = ROOT / "n8n" / "workflows" / "notification-poller.json"
FINALIZER = ROOT / "n8n" / "workflows" / "direct-finalizer.json"
ASYNC_POLLER = ROOT / "n8n" / "workflows" / "async-poller.json"


def test_notification_workflow_routes_success_and_failure_without_secrets() -> None:
    raw = NOTIFIER.read_text(encoding="utf-8")
    workflow = json.loads(raw)
    nodes = {node["name"]: node for node in workflow["nodes"]}
    assert workflow["active"] is False
    assert nodes["List Pending Notifications"]["parameters"]["queryParameters"]["parameters"][
        0
    ] == {"name": "status", "value": "notifying"}
    assert nodes["List Failed Alerts"]["parameters"]["url"].endswith("/failed-notifications")
    assert all(
        node["parameters"].get("genericAuthType") == "httpHeaderAuth"
        for node in nodes.values()
        if node["type"] == "n8n-nodes-base.httpRequest"
    )
    assert "credentials" not in raw
    assert "hooks.slack.com" not in raw


def test_finalizer_advances_direct_jobs_without_resubmitting_provider_tools() -> None:
    raw = FINALIZER.read_text(encoding="utf-8")
    workflow = json.loads(raw)
    nodes = {node["name"]: node for node in workflow["nodes"]}
    assert workflow["active"] is False
    assert (
        nodes["List Evaluating Jobs"]["parameters"]["queryParameters"]["parameters"][0]["value"]
        == "evaluating"
    )
    assert (
        nodes["List Summarizing Jobs"]["parameters"]["queryParameters"]["parameters"][0]["value"]
        == "summarizing"
    )
    assert (
        workflow["connections"]["Evaluate Direct Job"]["main"][0][0]["node"]
        == "Summarize Evaluated Job"
    )
    assert "/poll" not in raw
    assert "temperature_routing_submit" not in raw
    assert "credentials" not in raw


def test_failed_async_route_is_forwarded_to_notify_endpoint() -> None:
    workflow = json.loads(ASYNC_POLLER.read_text(encoding="utf-8"))
    nodes = {node["name"]: node for node in workflow["nodes"]}
    assert (
        workflow["connections"]["Prepare Error Event"]["main"][0][0]["node"]
        == "Notify Failed Route"
    )
    assert "'/notify'" in nodes["Notify Failed Route"]["parameters"]["url"]
