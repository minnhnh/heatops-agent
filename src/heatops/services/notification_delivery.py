import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from heatops.db.models import AssessmentJob, Notification, NotificationStatus
from heatops.db.repositories import AssessmentJobRepository, NotificationRepository
from heatops.domain.job_state import JobStateMachine
from heatops.notifications.delivery import (
    NotificationDeliveryError,
    NotificationTransport,
    build_notification_message,
)
from heatops.schemas.assessments import AssessmentRequest, JobStatus, NotificationChannel
from heatops.services.assessment_jobs import AssessmentJobNotFoundError

MAX_NOTIFICATION_ATTEMPTS = 3
SENDING_LEASE = timedelta(minutes=2)
logger = logging.getLogger("heatops.notification")


class NotificationNotReadyError(ValueError):
    """A notification cannot be sent for this job or channel."""


@dataclass(frozen=True, slots=True)
class NotificationOutcome:
    job: AssessmentJob
    notification: Notification
    message: str


class NotificationDeliveryService:
    """Retry delivery independently without re-running provider or risk operations."""

    def __init__(self, session: AsyncSession, transport: NotificationTransport) -> None:
        self._session = session
        self._transport = transport
        self._jobs = AssessmentJobRepository(session)
        self._notifications = NotificationRepository(session)

    async def deliver(self, job_id: UUID) -> NotificationOutcome:
        try:
            job = await self._jobs.get_for_update(job_id)
            if job is None:
                raise AssessmentJobNotFoundError(job_id)
            request = AssessmentRequest.model_validate(job.request_payload)
            if request.notification.channel is not NotificationChannel.SLACK:
                raise NotificationNotReadyError("only Slack notifications are supported")
            if job.status not in {JobStatus.NOTIFYING, JobStatus.FAILED}:
                raise NotificationNotReadyError("assessment is not ready for notification")
            notification = await self._notifications.get_for_job(job_id)
            if notification is not None:
                if notification.status is NotificationStatus.SENT:
                    raise NotificationNotReadyError("notification was already sent")
                if notification.attempt_count >= MAX_NOTIFICATION_ATTEMPTS:
                    raise NotificationNotReadyError("notification attempt limit reached")
                if (
                    notification.status is NotificationStatus.SENDING
                    and datetime.now(UTC) - notification.updated_at < SENDING_LEASE
                ):
                    raise NotificationNotReadyError("notification is already being sent")
            else:
                notification = await self._notifications.create(
                    job_id=job_id,
                    channel=NotificationChannel.SLACK,
                )
            message = build_notification_message(job)
            notification.status = NotificationStatus.SENDING
            notification.attempt_count += 1
            await self._session.commit()
        except Exception:
            await self._session.rollback()
            raise

        log_context = {
            "job_id": str(job_id),
            "notification_id": str(notification.id),
            "attempt": notification.attempt_count,
        }
        logger.info("notification_attempt_started", extra=log_context)

        try:
            provider_message_id = await self._transport.send(message, notification.id)
        except NotificationDeliveryError as error:
            notification.status = NotificationStatus.FAILED
            notification.error_message = "Notification delivery failed"
            if job.status is JobStatus.NOTIFYING and (
                not error.retryable or notification.attempt_count >= MAX_NOTIFICATION_ATTEMPTS
            ):
                JobStateMachine.transition(job, JobStatus.COMPLETED)
            await self._session.commit()
            logger.warning(
                "notification_attempt_failed",
                extra={**log_context, "retryable": error.retryable},
            )
            return NotificationOutcome(job=job, notification=notification, message=message)
        except Exception:
            notification.status = NotificationStatus.FAILED
            notification.error_message = "Notification delivery failed unexpectedly"
            if (
                job.status is JobStatus.NOTIFYING
                and notification.attempt_count >= MAX_NOTIFICATION_ATTEMPTS
            ):
                JobStateMachine.transition(job, JobStatus.COMPLETED)
            await self._session.commit()
            logger.error("notification_attempt_unexpected_failure", extra=log_context)
            return NotificationOutcome(job=job, notification=notification, message=message)

        notification.status = NotificationStatus.SENT
        notification.provider_message_id = provider_message_id
        notification.error_message = None
        notification.sent_at = datetime.now(UTC)
        if job.status is JobStatus.NOTIFYING:
            JobStateMachine.transition(job, JobStatus.COMPLETED)
        await self._session.commit()
        logger.info("notification_sent", extra=log_context)
        return NotificationOutcome(job=job, notification=notification, message=message)
