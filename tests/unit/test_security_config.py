import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_compose_requires_nonempty_secrets_and_binds_ports_to_loopback() -> None:
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    for name in ("POSTGRES_PASSWORD", "INTERNAL_API_TOKEN", "N8N_ENCRYPTION_KEY"):
        assert f"${{{name}:?" in compose
        assert f"${{{name}:-" not in compose
    for port in (5432, 8000, 5678):
        assert f'"127.0.0.1:{port}:{port}"' in compose


def test_workflow_exports_require_credentials_without_embedding_them() -> None:
    paths = list((ROOT / "n8n" / "workflows").glob("*.json"))
    assert paths
    for path in paths:
        workflow = json.loads(path.read_text(encoding="utf-8"))
        assert workflow["active"] is False
        for node in workflow["nodes"]:
            assert "credentials" not in node
            if node["type"] == "n8n-nodes-base.httpRequest":
                if node["name"] != "Create Assessment":
                    assert node["parameters"].get("genericAuthType") == "httpHeaderAuth"
    webhook = json.loads((ROOT / "n8n" / "workflows" / "assessment-webhook.json").read_text())
    trigger = next(node for node in webhook["nodes"] if node["name"] == "Receive Assessment")
    assert trigger["parameters"]["authentication"] == "headerAuth"
