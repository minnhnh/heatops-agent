"""Run isolated HeatOps API demo scenarios without Docker or external services."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from collections import Counter
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

# The module-level FastAPI app reads settings during import. Force safe demo defaults first.
os.environ.update(
    {
        "APP_ENV": "test",
        "LOG_LEVEL": "ERROR",
        "DATABASE_URL": "sqlite+aiosqlite:///:memory:",
        "TEMPERATURE_PROVIDER": "mock",
        "NOTIFICATION_MODE": "mock",
        "RUN_FORTYGUARD_LIVE_TESTS": "0",
        "INTERNAL_API_TOKEN": "demo-only-internal-token",
    }
)

from heatops.api.dependencies import get_db_session, get_temperature_provider
from heatops.core.config import Settings, get_settings
from heatops.db.base import Base
from heatops.db.models import AssessmentJob, ToolRun
from heatops.main import create_app
from heatops.providers.mock import MockProviderScenario, MockTemperatureProvider

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "n8n" / "samples" / "assessment-request.json"
TOKEN = "demo-only-internal-token"
SCENARIOS = (
    MockProviderScenario.DIRECT_SUCCESS,
    MockProviderScenario.ASYNC_SUCCESS,
    MockProviderScenario.TIMEOUT_ONCE_THEN_SUCCESS,
    MockProviderScenario.TERMINAL_FAILURE,
)


def require_status(response: Response, expected: int) -> dict[str, Any]:
    """Fail with a safe error code if a demo API step changes unexpectedly."""
    body: dict[str, Any] = response.json()
    if response.status_code != expected:
        error = body.get("error", {})
        code = error.get("code", "unexpected_response") if isinstance(error, dict) else "error"
        raise RuntimeError(f"HTTP {response.status_code}, expected {expected}: {code}")
    return body


async def run_scenario(scenario: MockProviderScenario) -> dict[str, Any]:
    """Run one complete scenario against a fresh, in-memory database."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)

    @event.listens_for(engine.sync_engine, "connect")
    def enable_foreign_keys(dbapi_connection: Any, connection_record: Any) -> None:
        del connection_record
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)

    sessions = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    application = create_app()
    provider = MockTemperatureProvider(scenario=scenario, processing_polls=1)
    settings = Settings(
        _env_file=None,
        app_env="test",
        database_url="sqlite+aiosqlite:///:memory:",
        temperature_provider="mock",
        notification_mode="mock",
        internal_api_token=TOKEN,
        provider_retry_base_seconds=0,
    )

    async def override_db_session() -> AsyncIterator[AsyncSession]:
        async with sessions() as session:
            yield session

    application.dependency_overrides[get_db_session] = override_db_session
    application.dependency_overrides[get_temperature_provider] = lambda: provider
    application.dependency_overrides[get_settings] = lambda: settings

    try:
        payload = json.loads(SAMPLE.read_text(encoding="utf-8"))
        payload["notification"] = {
            "channel": "slack" if scenario is MockProviderScenario.DIRECT_SUCCESS else "none"
        }
        key = f"demo-{scenario.value}-{uuid4()}"
        headers = {"Idempotency-Key": key}
        internal_headers = {"X-Internal-Token": TOKEN}

        async with AsyncClient(
            transport=ASGITransport(app=application), base_url="http://demo"
        ) as client:
            created = require_status(
                await client.post("/api/v1/assessments", json=payload, headers=headers), 201
            )
            job_id = UUID(created["job_id"])
            path = f"/api/v1/assessments/{job_id}"
            polls: list[str] = []
            activity_id: str | None = None
            risk_level: str | None = None
            ruleset_version: str | None = None
            notification_status: str | None = None

            if scenario is MockProviderScenario.TERMINAL_FAILURE:
                assert created["status"] == "failed"
            else:
                assert created["status"] == "waiting_external"
                for _ in range(4):
                    result = require_status(
                        await client.post(f"{path}/poll", headers=internal_headers), 200
                    )
                    polls.append(result["activity_status"])
                    activity_id = result["activity_id"]
                    if result["activity_status"] == "completed":
                        break
                assert polls[-1] == "completed", polls

                evaluated = require_status(
                    await client.post(f"{path}/evaluate", headers=internal_headers), 200
                )
                summarized = require_status(
                    await client.post(f"{path}/summarize", headers=internal_headers), 200
                )
                assert evaluated["risk_result"] == summarized["risk_result"]
                risk_level = summarized["risk_level"]
                ruleset_version = summarized["risk_result"]["ruleset_version"]
                assert risk_level == "extreme"
                assert ruleset_version == "demo-2026-12-01"
                assert summarized["summary"].startswith("Heat risk:")

                if scenario is MockProviderScenario.DIRECT_SUCCESS:
                    notification = require_status(
                        await client.post(f"{path}/notify", headers=internal_headers), 200
                    )
                    notification_status = notification["notification_status"]
                    assert notification["provider_message_id"].startswith("mock-")

            async with sessions() as session:
                runs_before = (
                    await session.scalars(select(ToolRun).where(ToolRun.job_id == job_id))
                ).all()
                job_count_before = await session.scalar(
                    select(func.count()).select_from(AssessmentJob)
                )

            duplicate = require_status(
                await client.post("/api/v1/assessments", json=payload, headers=headers), 200
            )
            assert duplicate["job_id"] == created["job_id"]
            assert duplicate["created"] is False

            async with sessions() as session:
                runs_after = (
                    await session.scalars(select(ToolRun).where(ToolRun.job_id == job_id))
                ).all()
                job_count_after = await session.scalar(
                    select(func.count()).select_from(AssessmentJob)
                )

            assert len(runs_before) == len(runs_after)
            assert job_count_before == job_count_after == 1
            counts = Counter(run.tool_name for run in runs_after)
            if scenario is not MockProviderScenario.TERMINAL_FAILURE:
                assert counts["temperature_routing_submit"] == 1
                assert counts["temperature_routing_read"] == len(polls)
                assert all(
                    run.activity_id == activity_id
                    for run in runs_after
                    if run.tool_name.startswith("temperature_routing_")
                )

            finished = require_status(await client.get(path), 200)
            if scenario is MockProviderScenario.TERMINAL_FAILURE:
                assert finished["error_code"] == "provider_terminal"
            return {
                "scenario": scenario.value,
                "job_id": str(job_id),
                "final_status": finished["status"],
                "error_code": finished["error_code"],
                "activity_id": activity_id,
                "poll_statuses": polls,
                "risk_level": risk_level,
                "ruleset_version": ruleset_version,
                "notification_status": notification_status,
                "duplicate_created": duplicate["created"],
                "job_count": job_count_after,
                "tool_runs": dict(sorted(counts.items())),
                "provider_attempts": {
                    run.tool_name: max(
                        (
                            other.attempt_count
                            for other in runs_after
                            if other.tool_name == run.tool_name
                        ),
                        default=0,
                    )
                    for run in runs_after
                },
            }
    finally:
        application.dependency_overrides.clear()
        await engine.dispose()


async def run_selected(names: list[str]) -> None:
    for name in names:
        result = await run_scenario(MockProviderScenario(name))
        print(json.dumps(result, indent=2, sort_keys=True))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--scenario",
        choices=[scenario.value for scenario in SCENARIOS] + ["all"],
        default="all",
    )
    args = parser.parse_args()
    names = (
        [scenario.value for scenario in SCENARIOS] if args.scenario == "all" else [args.scenario]
    )
    asyncio.run(run_selected(names))


if __name__ == "__main__":
    main()
