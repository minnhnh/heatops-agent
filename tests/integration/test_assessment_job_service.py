from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from heatops.domain.job_state import InvalidJobTransitionError
from heatops.schemas.assessments import AssessmentRequest, JobStatus
from heatops.services.assessment_jobs import (
    AssessmentJobNotFoundError,
    AssessmentJobService,
    InvalidFailureDetailsError,
    InvalidIdempotencyKeyError,
    InvalidPaginationError,
)


def assessment_request() -> AssessmentRequest:
    """Return a fully validated assessment request."""
    return AssessmentRequest.model_validate(
        {
            "location": {"latitude": 33.4484, "longitude": -112.074},
            "scheduled_at": datetime(2027, 1, 15, 14, 0, tzinfo=UTC),
            "activity_type": "outdoor_maintenance",
            "duration_minutes": 120,
        }
    )


async def test_service_creates_and_reads_a_queued_job(db_session: AsyncSession) -> None:
    service = AssessmentJobService(db_session)

    created = await service.create_job(
        idempotency_key="  service-request-001  ",
        request=assessment_request(),
    )
    stored = await service.get_job(created.id)

    assert stored is not None
    assert stored.idempotency_key == "service-request-001"
    assert stored.status is JobStatus.QUEUED
    assert stored.request_payload["activity_type"] == "outdoor_maintenance"
    assert stored.request_payload["scheduled_at"] == "2027-01-15T14:00:00Z"


async def test_service_transitions_a_job_and_commits(db_session: AsyncSession) -> None:
    service = AssessmentJobService(db_session)
    job = await service.create_job(
        idempotency_key="transition-request",
        request=assessment_request(),
    )

    transitioned = await service.transition_job(job.id, JobStatus.PLANNING)

    assert transitioned.status is JobStatus.PLANNING
    assert transitioned.completed_at is None


async def test_service_rejects_illegal_transition_and_preserves_state(
    db_session: AsyncSession,
) -> None:
    service = AssessmentJobService(db_session)
    job = await service.create_job(
        idempotency_key="illegal-transition-request",
        request=assessment_request(),
    )
    job_id = job.id

    with pytest.raises(InvalidJobTransitionError):
        await service.transition_job(job_id, JobStatus.COMPLETED)

    stored = await service.get_job(job_id)
    assert stored is not None
    assert stored.status is JobStatus.QUEUED


async def test_service_fails_a_job_with_terminal_details(db_session: AsyncSession) -> None:
    service = AssessmentJobService(db_session)
    job = await service.create_job(
        idempotency_key="failure-request",
        request=assessment_request(),
    )
    await service.transition_job(job.id, JobStatus.PLANNING)

    failed = await service.fail_job(
        job.id,
        error_code="  PROVIDER_TIMEOUT  ",
        error_message="  Provider did not respond before the deadline.  ",
    )

    assert failed.status is JobStatus.FAILED
    assert failed.error_code == "PROVIDER_TIMEOUT"
    assert failed.error_message == "Provider did not respond before the deadline."
    assert failed.completed_at is not None

    with pytest.raises(InvalidJobTransitionError):
        await service.transition_job(job.id, JobStatus.PLANNING)


async def test_service_lists_filtered_jobs_with_pagination(db_session: AsyncSession) -> None:
    service = AssessmentJobService(db_session)
    jobs = [
        await service.create_job(
            idempotency_key=f"pagination-request-{index}",
            request=assessment_request(),
        )
        for index in range(3)
    ]
    await service.transition_job(jobs[0].id, JobStatus.PLANNING)

    queued_page = await service.list_jobs(JobStatus.QUEUED, limit=1, offset=1)

    assert len(queued_page) == 1
    queued_in_stable_order = sorted(jobs[1:], key=lambda job: (job.created_at, job.id))
    assert queued_page[0].id == queued_in_stable_order[1].id


@pytest.mark.parametrize(
    ("limit", "offset"),
    [(0, 0), (101, 0), (10, -1)],
)
async def test_service_rejects_invalid_pagination(
    db_session: AsyncSession,
    limit: int,
    offset: int,
) -> None:
    service = AssessmentJobService(db_session)

    with pytest.raises(InvalidPaginationError):
        await service.list_jobs(JobStatus.QUEUED, limit=limit, offset=offset)


@pytest.mark.parametrize("idempotency_key", ["", "   ", "x" * 256])
async def test_service_rejects_invalid_idempotency_key(
    db_session: AsyncSession,
    idempotency_key: str,
) -> None:
    service = AssessmentJobService(db_session)

    with pytest.raises(InvalidIdempotencyKeyError):
        await service.create_job(
            idempotency_key=idempotency_key,
            request=assessment_request(),
        )


@pytest.mark.parametrize(
    ("error_code", "error_message"),
    [("", "message"), ("x" * 101, "message"), ("ERROR", "   ")],
)
async def test_service_rejects_invalid_failure_details(
    db_session: AsyncSession,
    error_code: str,
    error_message: str,
) -> None:
    service = AssessmentJobService(db_session)

    with pytest.raises(InvalidFailureDetailsError):
        await service.fail_job(
            uuid4(),
            error_code=error_code,
            error_message=error_message,
        )


async def test_service_reports_missing_job_for_mutation(db_session: AsyncSession) -> None:
    service = AssessmentJobService(db_session)
    missing_id = uuid4()

    with pytest.raises(AssessmentJobNotFoundError) as error:
        await service.transition_job(missing_id, JobStatus.PLANNING)

    assert error.value.job_id == missing_id
