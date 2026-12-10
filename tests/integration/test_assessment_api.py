import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from heatops.api.dependencies import get_db_session, get_temperature_provider
from heatops.core.config import Settings, get_settings
from heatops.db.base import Base
from heatops.db.models import AssessmentJob, ToolRun
from heatops.main import create_app
from heatops.providers.mock import MockProviderScenario, MockTemperatureProvider
from heatops.providers.schemas import RoutePollResult
from heatops.services.assessment_jobs import AssessmentJobService

INTERNAL_TOKEN = "integration-internal-token"


def assessment_payload(*, duration_minutes: int = 120) -> dict[str, Any]:
    """Return a valid public API payload."""
    return {
        "location": {"latitude": 33.4484, "longitude": -112.074},
        "scheduled_at": "2027-01-15T14:00:00Z",
        "activity_type": "outdoor_maintenance",
        "duration_minutes": duration_minutes,
    }


def routed_assessment_payload() -> dict[str, Any]:
    """Return an assessment that requires asynchronous routing."""
    payload = assessment_payload()
    payload["routing"] = {
        "enabled": True,
        "destination": {"latitude": 33.502, "longitude": -112.03},
    }
    return payload


@pytest_asyncio.fixture
async def api_client() -> AsyncIterator[tuple[AsyncClient, async_sessionmaker[AsyncSession]]]:
    """Provide an API client backed by isolated request-scoped sessions."""
    artifact_directory = Path(".test-artifacts")
    await asyncio.to_thread(artifact_directory.mkdir, exist_ok=True)
    database_path = artifact_directory / f"api-{uuid4()}.db"
    database_url = f"sqlite+aiosqlite:///{database_path.resolve().as_posix()}"
    engine = create_async_engine(database_url)

    @event.listens_for(engine.sync_engine, "connect")
    def configure_sqlite(dbapi_connection: object, connection_record: object) -> None:
        del connection_record
        cursor = dbapi_connection.cursor()  # type: ignore[attr-defined]
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.close()

    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)

    sessions = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    application = create_app()
    provider = MockTemperatureProvider(
        scenario=MockProviderScenario.ASYNC_SUCCESS,
        processing_polls=1,
    )

    async def override_db_session() -> AsyncIterator[AsyncSession]:
        async with sessions() as session:
            yield session

    def override_settings() -> Settings:
        return Settings(
            _env_file=None,
            app_env="test",
            database_url=database_url,
            internal_api_token=INTERNAL_TOKEN,
            provider_retry_base_seconds=0,
        )

    application.dependency_overrides[get_db_session] = override_db_session
    application.dependency_overrides[get_settings] = override_settings
    application.dependency_overrides[get_temperature_provider] = lambda: provider

    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client, sessions

    application.dependency_overrides.clear()
    await engine.dispose()
    await asyncio.to_thread(database_path.unlink, missing_ok=True)
    try:
        await asyncio.to_thread(artifact_directory.rmdir)
    except OSError:
        pass


async def count_jobs(sessions: async_sessionmaker[AsyncSession]) -> int:
    """Count persisted assessment jobs using an independent session."""
    async with sessions() as session:
        count = await session.scalar(select(func.count()).select_from(AssessmentJob))
    assert count is not None
    return count


async def test_create_assessment_requires_idempotency_header(
    api_client: tuple[AsyncClient, async_sessionmaker[AsyncSession]],
) -> None:
    client, _ = api_client

    response = await client.post("/api/v1/assessments", json=assessment_payload())

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"
    assert response.json()["error"]["field_errors"][0]["location"] == [
        "header",
        "Idempotency-Key",
    ]


async def test_unsupported_notification_channel_is_rejected_early(
    api_client: tuple[AsyncClient, async_sessionmaker[AsyncSession]],
) -> None:
    client, _ = api_client
    payload = assessment_payload()
    payload["notification"] = {"channel": "email"}
    response = await client.post(
        "/api/v1/assessments",
        json=payload,
        headers={"Idempotency-Key": "unsupported-notification"},
    )
    assert response.status_code == 422


async def test_create_and_reuse_assessment_is_idempotent(
    api_client: tuple[AsyncClient, async_sessionmaker[AsyncSession]],
) -> None:
    client, sessions = api_client
    headers = {"Idempotency-Key": "api-request-001"}

    created = await client.post(
        "/api/v1/assessments",
        json=assessment_payload(),
        headers=headers,
    )
    reused = await client.post(
        "/api/v1/assessments",
        json=assessment_payload(),
        headers=headers,
    )

    assert created.status_code == 201
    assert reused.status_code == 200
    assert created.json()["created"] is True
    assert reused.json()["created"] is False
    assert created.json()["job_id"] == reused.json()["job_id"]
    assert created.json()["status"] == "evaluating"
    assert await count_jobs(sessions) == 1

    async with sessions() as session:
        job = await session.get(AssessmentJob, UUID(created.json()["job_id"]))
        assert job is not None
        assert job.plan_result is not None
        assert job.plan_result["source"] == "fallback"
        assert job.plan_result["prompt_version"] == "planner-v1"
        assert [tool["name"] for tool in job.plan_result["tools"]] == ["env_params"]


async def test_readiness_and_authenticated_operational_metrics(
    api_client: tuple[AsyncClient, async_sessionmaker[AsyncSession]],
) -> None:
    client, sessions = api_client
    ready = await client.get("/health/ready")
    assert ready.status_code == 200
    assert ready.json() == {"status": "ready", "database": "ok"}

    unauthorized = await client.get("/api/v1/internal/metrics")
    assert unauthorized.status_code == 401

    created = await client.post(
        "/api/v1/assessments",
        json=assessment_payload(),
        headers={"Idempotency-Key": "metrics-request"},
    )
    assert created.status_code == 201

    async with sessions() as session:
        tool_run = await session.scalar(select(ToolRun))
        assert tool_run is not None
        tool_run.attempt_count = 2
        await session.commit()

    metrics = await client.get(
        "/api/v1/internal/metrics",
        headers={"X-Internal-Token": INTERNAL_TOKEN},
    )
    assert metrics.status_code == 200
    body = metrics.json()
    assert body["job_counts"]["evaluating"] == 1
    assert body["tool_run_counts"]["completed"] == 1
    assert body["provider_retry_count"] == 1
    assert body["average_tool_latency_ms"] >= 0
    assert "request_payload" not in body


async def test_parallel_poll_requests_read_existing_activity_once(
    api_client: tuple[AsyncClient, async_sessionmaker[AsyncSession]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, sessions = api_client
    entered = asyncio.Event()
    release = asyncio.Event()
    read_calls = 0
    original_read = MockTemperatureProvider.read_route

    async def blocked_read(self: MockTemperatureProvider, activity_id: str) -> RoutePollResult:
        nonlocal read_calls
        read_calls += 1
        entered.set()
        await release.wait()
        return await original_read(self, activity_id)

    monkeypatch.setattr(MockTemperatureProvider, "read_route", blocked_read)
    created = await client.post(
        "/api/v1/assessments",
        json=routed_assessment_payload(),
        headers={"Idempotency-Key": "parallel-poll"},
    )
    assert created.status_code == 201
    job_id = created.json()["job_id"]
    path = f"/api/v1/assessments/{job_id}/poll"
    headers = {"X-Internal-Token": INTERNAL_TOKEN}
    first = asyncio.create_task(client.post(path, headers=headers))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        duplicate = await client.post(path, headers=headers)
        assert duplicate.status_code == 409
        assert duplicate.json()["error"]["code"] == "assessment_not_pollable"
    finally:
        release.set()
    completed = await first
    assert completed.status_code == 200
    assert read_calls == 1
    async with sessions() as session:
        runs = (await session.scalars(select(ToolRun).where(ToolRun.job_id == UUID(job_id)))).all()
        assert len([run for run in runs if run.tool_name == "temperature_routing_read"]) == 1


async def test_concurrent_duplicate_routed_requests_submit_one_activity(
    api_client: tuple[AsyncClient, async_sessionmaker[AsyncSession]],
) -> None:
    client, sessions = api_client
    headers = {"Idempotency-Key": "concurrent-route"}

    first, second = await asyncio.gather(
        client.post("/api/v1/assessments", json=routed_assessment_payload(), headers=headers),
        client.post("/api/v1/assessments", json=routed_assessment_payload(), headers=headers),
    )

    assert sorted([first.status_code, second.status_code]) == [200, 201]
    assert first.json()["job_id"] == second.json()["job_id"]
    job_id = UUID(first.json()["job_id"])
    async with sessions() as session:
        runs = (await session.scalars(select(ToolRun).where(ToolRun.job_id == job_id))).all()
        submissions = [run for run in runs if run.tool_name == "temperature_routing_submit"]
        assert len(submissions) == 1
        assert submissions[0].activity_id is not None


async def test_reusing_key_for_different_request_returns_conflict(
    api_client: tuple[AsyncClient, async_sessionmaker[AsyncSession]],
) -> None:
    client, sessions = api_client
    headers = {"Idempotency-Key": "conflicting-request"}
    await client.post(
        "/api/v1/assessments",
        json=assessment_payload(),
        headers=headers,
    )

    response = await client.post(
        "/api/v1/assessments",
        json=assessment_payload(duration_minutes=180),
        headers=headers,
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "idempotency_conflict"
    assert await count_jobs(sessions) == 1


async def test_concurrent_duplicate_requests_create_one_job(
    api_client: tuple[AsyncClient, async_sessionmaker[AsyncSession]],
) -> None:
    client, sessions = api_client
    headers = {"Idempotency-Key": "concurrent-request"}

    first, second = await asyncio.gather(
        client.post("/api/v1/assessments", json=assessment_payload(), headers=headers),
        client.post("/api/v1/assessments", json=assessment_payload(), headers=headers),
    )

    assert sorted([first.status_code, second.status_code]) == [200, 201]
    assert {first.json()["created"], second.json()["created"]} == {False, True}
    assert first.json()["job_id"] == second.json()["job_id"]
    assert await count_jobs(sessions) == 1


async def test_get_assessment_returns_public_representation(
    api_client: tuple[AsyncClient, async_sessionmaker[AsyncSession]],
) -> None:
    client, _ = api_client
    created = await client.post(
        "/api/v1/assessments",
        json=assessment_payload(),
        headers={"Idempotency-Key": "read-request"},
    )

    response = await client.get(f"/api/v1/assessments/{created.json()['job_id']}")

    assert response.status_code == 200
    assert response.json()["job_id"] == created.json()["job_id"]
    assert response.json()["status"] == "evaluating"
    assert response.json()["risk_level"] is None
    assert "idempotency_key" not in response.json()
    assert "request_payload" not in response.json()


async def test_get_missing_assessment_returns_standard_error(
    api_client: tuple[AsyncClient, async_sessionmaker[AsyncSession]],
) -> None:
    client, _ = api_client

    response = await client.get(f"/api/v1/assessments/{uuid4()}")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "assessment_not_found"
    assert response.json()["correlation_id"]


async def test_internal_list_requires_valid_token(
    api_client: tuple[AsyncClient, async_sessionmaker[AsyncSession]],
) -> None:
    client, _ = api_client

    missing = await client.get("/api/v1/internal/assessments", params={"status": "queued"})
    invalid = await client.get(
        "/api/v1/internal/assessments",
        params={"status": "queued"},
        headers={"X-Internal-Token": "wrong-token"},
    )

    assert missing.status_code == 401
    assert invalid.status_code == 401
    assert missing.json()["error"]["code"] == "invalid_internal_token"
    assert invalid.json()["error"]["code"] == "invalid_internal_token"


async def test_internal_list_filters_and_paginates_jobs(
    api_client: tuple[AsyncClient, async_sessionmaker[AsyncSession]],
) -> None:
    client, _ = api_client
    for index in range(3):
        await client.post(
            "/api/v1/assessments",
            json=assessment_payload(),
            headers={"Idempotency-Key": f"list-request-{index}"},
        )

    response = await client.get(
        "/api/v1/internal/assessments",
        params={"status": "evaluating", "limit": 2, "offset": 1},
        headers={"X-Internal-Token": INTERNAL_TOKEN},
    )

    assert response.status_code == 200
    assert response.json()["limit"] == 2
    assert response.json()["offset"] == 1
    assert len(response.json()["items"]) == 2
    assert all(item["status"] == "evaluating" for item in response.json()["items"])


async def test_route_polling_reuses_one_submission_activity(
    api_client: tuple[AsyncClient, async_sessionmaker[AsyncSession]],
) -> None:
    client, sessions = api_client
    token = {"X-Internal-Token": INTERNAL_TOKEN}
    created = await client.post(
        "/api/v1/assessments",
        json=routed_assessment_payload(),
        headers={"Idempotency-Key": "routed-request"},
    )

    first_poll = await client.post(
        f"/api/v1/assessments/{created.json()['job_id']}/poll",
        headers=token,
    )
    second_poll = await client.post(
        f"/api/v1/assessments/{created.json()['job_id']}/poll",
        headers=token,
    )
    duplicate_poll = await client.post(
        f"/api/v1/assessments/{created.json()['job_id']}/poll",
        headers=token,
    )

    assert created.status_code == 201
    assert created.json()["status"] == "waiting_external"
    assert first_poll.status_code == 200
    assert first_poll.json()["activity_status"] == "processing"
    assert first_poll.json()["status"] == "waiting_external"
    assert second_poll.status_code == 200
    assert second_poll.json()["activity_status"] == "completed"
    assert second_poll.json()["status"] == "evaluating"
    assert first_poll.json()["activity_id"] == second_poll.json()["activity_id"]
    assert duplicate_poll.status_code == 409
    assert duplicate_poll.json()["error"]["code"] == "assessment_not_pollable"

    async with sessions() as session:
        runs = (
            await session.scalars(
                select(ToolRun)
                .where(ToolRun.job_id == UUID(created.json()["job_id"]))
                .order_by(ToolRun.created_at, ToolRun.id)
            )
        ).all()

    submit_runs = [run for run in runs if run.tool_name == "temperature_routing_submit"]
    read_runs = [run for run in runs if run.tool_name == "temperature_routing_read"]
    assert len(submit_runs) == 1
    assert len(read_runs) == 2
    assert {run.activity_id for run in [*submit_runs, *read_runs]} == {
        first_poll.json()["activity_id"]
    }


async def test_poll_requires_internal_token(
    api_client: tuple[AsyncClient, async_sessionmaker[AsyncSession]],
) -> None:
    client, _ = api_client
    created = await client.post(
        "/api/v1/assessments",
        json=routed_assessment_payload(),
        headers={"Idempotency-Key": "protected-poll"},
    )

    response = await client.post(f"/api/v1/assessments/{created.json()['job_id']}/poll")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_internal_token"


async def test_evaluate_direct_assessment_persists_versioned_risk(
    api_client: tuple[AsyncClient, async_sessionmaker[AsyncSession]],
) -> None:
    client, _ = api_client
    created = await client.post(
        "/api/v1/assessments",
        json=assessment_payload(),
        headers={"Idempotency-Key": "evaluate-direct"},
    )
    path = f"/api/v1/assessments/{created.json()['job_id']}/evaluate"
    unauthenticated = await client.post(path)
    evaluated = await client.post(path, headers={"X-Internal-Token": INTERNAL_TOKEN})
    repeated = await client.post(path, headers={"X-Internal-Token": INTERNAL_TOKEN})
    stored = await client.get(f"/api/v1/assessments/{created.json()['job_id']}")

    assert unauthenticated.status_code == 401
    assert evaluated.status_code == 200
    assert evaluated.json()["status"] == "summarizing"
    assert evaluated.json()["risk_level"] == "extreme"
    assert evaluated.json()["risk_result"]["ruleset_version"] == "demo-2026-12-01"
    assert evaluated.json()["risk_result"]["reasons"]
    assert stored.json()["risk_result"] == evaluated.json()["risk_result"]
    assert repeated.status_code == 409


async def test_evaluate_routed_assessment_waits_for_completed_route(
    api_client: tuple[AsyncClient, async_sessionmaker[AsyncSession]],
) -> None:
    client, _ = api_client
    token = {"X-Internal-Token": INTERNAL_TOKEN}
    created = await client.post(
        "/api/v1/assessments",
        json=routed_assessment_payload(),
        headers={"Idempotency-Key": "evaluate-routed"},
    )
    job_id = created.json()["job_id"]
    before = await client.post(f"/api/v1/assessments/{job_id}/evaluate", headers=token)
    await client.post(f"/api/v1/assessments/{job_id}/poll", headers=token)
    await client.post(f"/api/v1/assessments/{job_id}/poll", headers=token)
    evaluated = await client.post(f"/api/v1/assessments/{job_id}/evaluate", headers=token)

    assert before.status_code == 409
    assert evaluated.status_code == 200
    assert evaluated.json()["status"] == "summarizing"
    assert evaluated.json()["risk_result"]["ruleset_version"] == "demo-2026-12-01"


async def test_summarize_completes_assessment_with_fallback(
    api_client: tuple[AsyncClient, async_sessionmaker[AsyncSession]],
) -> None:
    client, _ = api_client
    token = {"X-Internal-Token": INTERNAL_TOKEN}
    created = await client.post(
        "/api/v1/assessments",
        json=assessment_payload(),
        headers={"Idempotency-Key": "summary-timeout"},
    )
    job_id = created.json()["job_id"]
    before = await client.post(f"/api/v1/assessments/{job_id}/summarize", headers=token)
    evaluated = await client.post(f"/api/v1/assessments/{job_id}/evaluate", headers=token)

    summarized = await client.post(f"/api/v1/assessments/{job_id}/summarize", headers=token)
    stored = await client.get(f"/api/v1/assessments/{job_id}")
    duplicate = await client.post(f"/api/v1/assessments/{job_id}/summarize", headers=token)

    assert before.status_code == 409
    assert summarized.status_code == 200
    assert summarized.json()["status"] == "completed"
    assert summarized.json()["completed_at"] is not None
    assert summarized.json()["risk_level"] == evaluated.json()["risk_level"]
    assert summarized.json()["risk_result"] == evaluated.json()["risk_result"]
    assert "Heat risk: EXTREME." in summarized.json()["summary"]
    assert "Source: mock" in summarized.json()["summary"]
    assert "2027-01-15" in summarized.json()["summary"]
    assert stored.json()["summary"] == summarized.json()["summary"]
    assert duplicate.status_code == 409


async def test_summarize_with_notification_moves_to_notifying(
    api_client: tuple[AsyncClient, async_sessionmaker[AsyncSession]],
) -> None:
    client, _ = api_client
    payload = assessment_payload()
    payload["notification"] = {"channel": "slack"}
    token = {"X-Internal-Token": INTERNAL_TOKEN}
    created = await client.post(
        "/api/v1/assessments",
        json=payload,
        headers={"Idempotency-Key": "summary-with-notification"},
    )
    job_id = created.json()["job_id"]
    await client.post(f"/api/v1/assessments/{job_id}/evaluate", headers=token)
    summarized = await client.post(f"/api/v1/assessments/{job_id}/summarize", headers=token)

    assert summarized.status_code == 200
    assert summarized.json()["status"] == "notifying"
    assert summarized.json()["summary"].startswith("Heat risk: EXTREME.")
    assert summarized.json()["completed_at"] is None


async def test_notify_mock_completes_without_reexecuting_tools(
    api_client: tuple[AsyncClient, async_sessionmaker[AsyncSession]],
) -> None:
    client, sessions = api_client
    payload = assessment_payload()
    payload["notification"] = {"channel": "slack"}
    token = {"X-Internal-Token": INTERNAL_TOKEN}
    created = await client.post(
        "/api/v1/assessments",
        json=payload,
        headers={"Idempotency-Key": "notify-api"},
    )
    job_id = created.json()["job_id"]
    await client.post(f"/api/v1/assessments/{job_id}/evaluate", headers=token)
    await client.post(f"/api/v1/assessments/{job_id}/summarize", headers=token)
    unauthorized = await client.post(f"/api/v1/assessments/{job_id}/notify")
    sent = await client.post(f"/api/v1/assessments/{job_id}/notify", headers=token)
    duplicate = await client.post(f"/api/v1/assessments/{job_id}/notify", headers=token)

    assert unauthorized.status_code == 401
    assert sent.status_code == 200
    assert sent.json()["job_status"] == "completed"
    assert sent.json()["notification_status"] == "sent"
    assert sent.json()["provider_message_id"].startswith("mock-")
    assert duplicate.status_code == 409
    async with sessions() as session:
        runs = (await session.scalars(select(ToolRun).where(ToolRun.job_id == UUID(job_id)))).all()
    assert len(runs) == 1


async def test_failed_alert_list_excludes_sent_jobs(
    api_client: tuple[AsyncClient, async_sessionmaker[AsyncSession]],
) -> None:
    client, sessions = api_client
    payload = assessment_payload()
    payload["notification"] = {"channel": "slack"}
    created = await client.post(
        "/api/v1/assessments",
        json=payload,
        headers={"Idempotency-Key": "failed-alert-api"},
    )
    job_id = UUID(created.json()["job_id"])
    async with sessions() as session:
        await AssessmentJobService(session).fail_job(
            job_id, error_code="provider_terminal", error_message="Provider failed"
        )
    token = {"X-Internal-Token": INTERNAL_TOKEN}
    before = await client.get("/api/v1/internal/assessments/failed-notifications", headers=token)
    sent = await client.post(f"/api/v1/assessments/{job_id}/notify", headers=token)
    after = await client.get("/api/v1/internal/assessments/failed-notifications", headers=token)

    assert before.status_code == 200
    assert [item["job_id"] for item in before.json()["items"]] == [str(job_id)]
    assert sent.status_code == 200
    assert sent.json()["job_status"] == "failed"
    assert after.json()["items"] == []
