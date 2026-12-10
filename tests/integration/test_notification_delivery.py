from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from heatops.db.models import NotificationStatus
from heatops.db.repositories import (
    AssessmentJobRepository,
    NotificationRepository,
    ToolRunRepository,
)
from heatops.notifications.delivery import (
    MockNotificationTransport,
    NotificationDeliveryError,
)
from heatops.providers.mock import MockTemperatureProvider
from heatops.schemas.assessments import AssessmentRequest, JobStatus
from heatops.services.assessment_jobs import AssessmentJobService
from heatops.services.notification_delivery import (
    NotificationDeliveryService,
    NotificationNotReadyError,
)
from heatops.services.risk_evaluation import RiskEvaluationService
from heatops.services.summary_generation import SummaryGenerationService
from heatops.services.tool_execution import ToolExecutionService


async def prepared_job(session: AsyncSession, key: str) -> UUID:
    request = AssessmentRequest.model_validate(
        {
            "location": {"latitude": 33.4484, "longitude": -112.074},
            "scheduled_at": datetime(2027, 1, 15, 14, tzinfo=UTC),
            "activity_type": "construction",
            "duration_minutes": 120,
            "notification": {"channel": "slack"},
        }
    )
    job = await AssessmentJobService(session).create_job(idempotency_key=key, request=request)
    await ToolExecutionService(
        session, MockTemperatureProvider(), retry_base_seconds=0
    ).start_assessment(job.id)
    await RiskEvaluationService(session).evaluate(job.id)
    await SummaryGenerationService(session).summarize(job.id)
    return job.id


class FlakyTransport:
    def __init__(self, failures: int, *, retryable: bool = True) -> None:
        self.failures = failures
        self.retryable = retryable
        self.calls = 0

    async def send(self, message: str, notification_id: UUID) -> str | None:
        del message, notification_id
        self.calls += 1
        if self.calls <= self.failures:
            raise NotificationDeliveryError(retryable=self.retryable)
        return "sent-id"


async def test_mock_notification_contains_risk_and_completes_job(db_session: AsyncSession) -> None:
    job_id = await prepared_job(db_session, "notify-mock")
    tool_count = len(await ToolRunRepository(db_session).list_for_job(job_id))
    outcome = await NotificationDeliveryService(db_session, MockNotificationTransport()).deliver(
        job_id
    )

    assert outcome.job.status is JobStatus.COMPLETED
    assert outcome.notification.status is NotificationStatus.SENT
    assert outcome.notification.provider_message_id == f"mock-{outcome.notification.id}"
    assert str(job_id) in outcome.message
    assert "EXTREME risk" in outcome.message
    assert "Reasons:" in outcome.message
    assert "Actions:" in outcome.message
    assert outcome.notification.sent_at is not None
    assert len(await ToolRunRepository(db_session).list_for_job(job_id)) == tool_count
    assert len(await NotificationRepository(db_session).list_for_job(job_id)) == 1
    with pytest.raises(NotificationNotReadyError):
        await NotificationDeliveryService(db_session, MockNotificationTransport()).deliver(job_id)


async def test_retry_only_resends_notification(db_session: AsyncSession) -> None:
    job_id = await prepared_job(db_session, "notify-retry")
    tool_count = len(await ToolRunRepository(db_session).list_for_job(job_id))
    transport = FlakyTransport(1)
    service = NotificationDeliveryService(db_session, transport)

    failed = await service.deliver(job_id)
    sent = await service.deliver(job_id)

    assert failed.notification.id == sent.notification.id
    assert sent.notification.attempt_count == 2
    assert sent.notification.status is NotificationStatus.SENT
    assert sent.job.status is JobStatus.COMPLETED
    assert transport.calls == 2
    assert len(await ToolRunRepository(db_session).list_for_job(job_id)) == tool_count


async def test_exhausted_notification_preserves_assessment_result(db_session: AsyncSession) -> None:
    job_id = await prepared_job(db_session, "notify-exhausted")
    transport = FlakyTransport(3)
    service = NotificationDeliveryService(db_session, transport)
    first = await service.deliver(job_id)
    risk_before = first.job.risk_result
    await service.deliver(job_id)
    final = await service.deliver(job_id)

    assert final.notification.status is NotificationStatus.FAILED
    assert final.notification.attempt_count == 3
    assert final.job.status is JobStatus.COMPLETED
    assert final.job.risk_result == risk_before
    with pytest.raises(NotificationNotReadyError):
        await service.deliver(job_id)


async def test_terminal_notification_failure_does_not_retry(db_session: AsyncSession) -> None:
    job_id = await prepared_job(db_session, "notify-terminal")
    service = NotificationDeliveryService(db_session, FlakyTransport(1, retryable=False))
    result = await service.deliver(job_id)

    assert result.notification.status is NotificationStatus.FAILED
    assert result.notification.attempt_count == 1
    assert result.job.status is JobStatus.COMPLETED


async def test_failed_assessment_can_send_safe_error_alert(db_session: AsyncSession) -> None:
    request = AssessmentRequest.model_validate(
        {
            "location": {"latitude": 33.4484, "longitude": -112.074},
            "scheduled_at": datetime(2027, 1, 15, 14, tzinfo=UTC),
            "activity_type": "construction",
            "duration_minutes": 120,
            "notification": {"channel": "slack"},
        }
    )
    jobs = AssessmentJobService(db_session)
    job = await jobs.create_job(idempotency_key="notify-failed-job", request=request)
    job_id = job.id
    await jobs.fail_job(job_id, error_code="provider_terminal", error_message="Provider failed")

    outcome = await NotificationDeliveryService(db_session, MockNotificationTransport()).deliver(
        job_id
    )

    assert outcome.job.status is JobStatus.FAILED
    assert "provider_terminal" in outcome.message
    assert "Error code:" in outcome.message
    assert outcome.notification.status is NotificationStatus.SENT


async def test_stale_failed_alert_is_eligible_for_retry(db_session: AsyncSession) -> None:
    request = AssessmentRequest.model_validate(
        {
            "location": {"latitude": 33.4484, "longitude": -112.074},
            "scheduled_at": datetime(2027, 1, 15, 14, tzinfo=UTC),
            "activity_type": "construction",
            "duration_minutes": 120,
            "notification": {"channel": "slack"},
        }
    )
    jobs = AssessmentJobService(db_session)
    job = await jobs.create_job(idempotency_key="stale-alert", request=request)
    await jobs.fail_job(job.id, error_code="provider_terminal", error_message="Provider failed")
    notification = await NotificationRepository(db_session).create(
        job_id=job.id, channel=request.notification.channel
    )
    notification.status = NotificationStatus.SENDING
    notification.attempt_count = 1
    notification.updated_at = datetime.now(UTC) - timedelta(minutes=3)
    await db_session.commit()

    candidates = await AssessmentJobRepository(db_session).list_failed_notification_candidates()

    assert [item.id for item in candidates] == [job.id]
