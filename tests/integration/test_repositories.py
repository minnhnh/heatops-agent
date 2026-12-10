from datetime import UTC, datetime

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from heatops.db.models import NotificationStatus, ToolRunStatus
from heatops.db.repositories import (
    AssessmentJobRepository,
    NotificationRepository,
    ToolRunRepository,
)
from heatops.domain.job_state import JobStateMachine
from heatops.schemas.assessments import JobStatus, NotificationChannel


def assessment_payload() -> dict[str, object]:
    """Return a JSON-compatible assessment payload."""
    return {
        "location": {"latitude": 33.4484, "longitude": -112.074},
        "scheduled_at": datetime(2027, 1, 15, 14, 0, tzinfo=UTC).isoformat(),
        "activity_type": "outdoor_maintenance",
        "duration_minutes": 120,
    }


async def test_assessment_repository_creates_and_reads_job(db_session: AsyncSession) -> None:
    repository = AssessmentJobRepository(db_session)

    created = await repository.create(
        idempotency_key="request-001",
        request_payload=assessment_payload(),
    )
    await db_session.commit()

    by_id = await repository.get(created.id)
    by_key = await repository.get_by_idempotency_key("request-001")

    assert by_id is not None
    assert by_key is not None
    assert by_id.id == created.id == by_key.id
    assert by_id.status is JobStatus.QUEUED
    assert by_id.created_at is not None


async def test_idempotency_key_is_unique(db_session: AsyncSession) -> None:
    repository = AssessmentJobRepository(db_session)
    await repository.create(
        idempotency_key="duplicate-key",
        request_payload=assessment_payload(),
    )
    await db_session.commit()

    with pytest.raises(IntegrityError):
        await repository.create(
            idempotency_key="duplicate-key",
            request_payload=assessment_payload(),
        )

    await db_session.rollback()


async def test_list_jobs_by_status_is_filtered(db_session: AsyncSession) -> None:
    repository = AssessmentJobRepository(db_session)
    queued = await repository.create(
        idempotency_key="queued-key",
        request_payload=assessment_payload(),
    )
    planning = await repository.create(
        idempotency_key="planning-key",
        request_payload=assessment_payload(),
    )
    JobStateMachine.transition(planning, JobStatus.PLANNING)
    await db_session.commit()

    queued_jobs = await repository.list_by_status(JobStatus.QUEUED)

    assert [job.id for job in queued_jobs] == [queued.id]


async def test_child_repositories_create_and_list_records(db_session: AsyncSession) -> None:
    jobs = AssessmentJobRepository(db_session)
    tool_runs = ToolRunRepository(db_session)
    notifications = NotificationRepository(db_session)
    job = await jobs.create(
        idempotency_key="children-key",
        request_payload=assessment_payload(),
    )

    tool_run = await tool_runs.create(
        job_id=job.id,
        tool_name="env_params",
        provider="mock",
        request_payload={"latitude": 33.4484, "longitude": -112.074},
    )
    notification = await notifications.create(
        job_id=job.id,
        channel=NotificationChannel.SLACK,
        destination="operations-channel",
    )
    await db_session.commit()

    stored_tool_runs = await tool_runs.list_for_job(job.id)
    stored_notifications = await notifications.list_for_job(job.id)

    assert [item.id for item in stored_tool_runs] == [tool_run.id]
    assert stored_tool_runs[0].status is ToolRunStatus.PENDING
    assert stored_tool_runs[0].attempt_count == 0
    assert [item.id for item in stored_notifications] == [notification.id]
    assert stored_notifications[0].status is NotificationStatus.PENDING


async def test_negative_attempt_count_violates_constraint(db_session: AsyncSession) -> None:
    jobs = AssessmentJobRepository(db_session)
    tool_runs = ToolRunRepository(db_session)
    job = await jobs.create(
        idempotency_key="constraint-key",
        request_payload=assessment_payload(),
    )
    tool_run = await tool_runs.create(
        job_id=job.id,
        tool_name="env_params",
        provider="mock",
        request_payload={},
    )
    tool_run.attempt_count = -1

    with pytest.raises(IntegrityError):
        await db_session.commit()

    await db_session.rollback()


async def test_tool_operation_key_is_unique_per_job(db_session: AsyncSession) -> None:
    jobs = AssessmentJobRepository(db_session)
    tool_runs = ToolRunRepository(db_session)
    job = await jobs.create(
        idempotency_key="operation-key-constraint",
        request_payload=assessment_payload(),
    )
    await tool_runs.create(
        job_id=job.id,
        tool_name="temperature_routing_submit",
        provider="mock",
        operation_key="temperature_routing_submit",
        request_payload={},
    )
    await db_session.commit()

    with pytest.raises(IntegrityError):
        await tool_runs.create(
            job_id=job.id,
            tool_name="temperature_routing_submit",
            provider="mock",
            operation_key="temperature_routing_submit",
            request_payload={},
        )

    await db_session.rollback()
