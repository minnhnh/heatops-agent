"""Exercise migrations and API idempotency against CI's real PostgreSQL service."""

import asyncio
import os
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from heatops.api.dependencies import get_db_session, get_temperature_provider
from heatops.core.config import Settings, get_settings
from heatops.db.models import AssessmentJob, ToolRun
from heatops.main import create_app
from heatops.providers.mock import MockProviderScenario, MockTemperatureProvider

POSTGRES_URL = os.getenv("TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(
    not POSTGRES_URL, reason="Set TEST_POSTGRES_URL for the PostgreSQL CI integration test"
)


def routed_assessment_payload() -> dict[str, Any]:
    return {
        "location": {"latitude": 33.4484, "longitude": -112.074},
        "scheduled_at": "2027-01-15T14:00:00Z",
        "activity_type": "outdoor_maintenance",
        "duration_minutes": 120,
        "routing": {
            "enabled": True,
            "destination": {"latitude": 33.502, "longitude": -112.03},
        },
    }


async def test_postgres_migrations_and_concurrent_route_idempotency() -> None:
    assert POSTGRES_URL is not None
    engine = create_async_engine(POSTGRES_URL, pool_pre_ping=True)
    sessions = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    application = create_app()
    provider = MockTemperatureProvider(scenario=MockProviderScenario.ASYNC_SUCCESS)
    key = f"postgres-ci-{uuid4()}"
    job_id: UUID | None = None

    async def override_db_session() -> AsyncIterator[AsyncSession]:
        async with sessions() as session:
            yield session

    def override_settings() -> Settings:
        return Settings(
            _env_file=None,
            app_env="test",
            temperature_provider="mock",
            database_url=POSTGRES_URL,
            internal_api_token="ci-internal-token",
            provider_retry_base_seconds=0,
        )

    application.dependency_overrides[get_db_session] = override_db_session
    application.dependency_overrides[get_temperature_provider] = lambda: provider
    application.dependency_overrides[get_settings] = override_settings

    try:
        async with AsyncClient(
            transport=ASGITransport(app=application), base_url="http://test"
        ) as client:
            headers = {"Idempotency-Key": key}
            first, duplicate = await asyncio.gather(
                client.post(
                    "/api/v1/assessments", json=routed_assessment_payload(), headers=headers
                ),
                client.post(
                    "/api/v1/assessments", json=routed_assessment_payload(), headers=headers
                ),
            )
            assert sorted((first.status_code, duplicate.status_code)) == [200, 201]
            assert first.json()["job_id"] == duplicate.json()["job_id"]
            job_id = UUID(first.json()["job_id"])

            token = {"X-Internal-Token": "ci-internal-token"}
            path = f"/api/v1/assessments/{job_id}/poll"
            processing = await client.post(path, headers=token)
            completed = await client.post(path, headers=token)
            assert processing.status_code == completed.status_code == 200
            assert processing.json()["activity_status"] == "processing"
            assert completed.json()["activity_status"] == "completed"
            assert completed.json()["status"] == "evaluating"

        async with sessions() as session:
            assert (
                await session.scalar(
                    select(func.count())
                    .select_from(AssessmentJob)
                    .where(AssessmentJob.id == job_id)
                )
                == 1
            )
            runs = (await session.scalars(select(ToolRun).where(ToolRun.job_id == job_id))).all()
            assert len([run for run in runs if run.tool_name == "temperature_routing_submit"]) == 1
            assert len([run for run in runs if run.tool_name == "temperature_routing_read"]) == 2
    finally:
        application.dependency_overrides.clear()
        if job_id is not None:
            async with sessions() as session:
                await session.execute(delete(AssessmentJob).where(AssessmentJob.id == job_id))
                await session.commit()
        await engine.dispose()
