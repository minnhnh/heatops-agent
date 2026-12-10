from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from heatops.db.models import (
    AssessmentJob,
    Notification,
    NotificationStatus,
    ToolRun,
    ToolRunStatus,
)
from heatops.schemas.assessments import JobStatus, NotificationChannel


class AssessmentJobRepository:
    """Persistence operations for assessment jobs.

    Transaction boundaries belong to the service layer. Repository writes flush
    pending changes so database constraints fail before control returns.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(
        self,
        *,
        idempotency_key: str,
        request_payload: Mapping[str, Any],
    ) -> AssessmentJob:
        """Create and flush a queued assessment job."""
        job = AssessmentJob(
            idempotency_key=idempotency_key,
            request_payload=dict(request_payload),
            status=JobStatus.QUEUED,
        )
        self._session.add(job)
        await self._session.flush()
        return job

    async def get(self, job_id: UUID) -> AssessmentJob | None:
        """Get a job by primary key."""
        return await self._session.get(AssessmentJob, job_id)

    async def get_for_update(self, job_id: UUID) -> AssessmentJob | None:
        """Get and lock a job for a state-changing transaction."""
        statement = select(AssessmentJob).where(AssessmentJob.id == job_id).with_for_update()
        return await self._session.scalar(statement)

    async def get_by_idempotency_key(self, idempotency_key: str) -> AssessmentJob | None:
        """Get the job associated with an idempotency key."""
        statement = select(AssessmentJob).where(AssessmentJob.idempotency_key == idempotency_key)
        return await self._session.scalar(statement)

    async def list_by_status(
        self,
        status: JobStatus,
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> Sequence[AssessmentJob]:
        """List jobs in a state using stable creation order and pagination."""
        statement = (
            select(AssessmentJob)
            .where(AssessmentJob.status == status)
            .order_by(AssessmentJob.created_at, AssessmentJob.id)
            .limit(limit)
            .offset(offset)
        )
        result = await self._session.scalars(statement)
        return result.all()

    async def list_failed_notification_candidates(
        self, *, limit: int = 25
    ) -> Sequence[AssessmentJob]:
        """Find failed Slack jobs whose alert has not exhausted delivery attempts."""
        statement = (
            select(AssessmentJob)
            .outerjoin(Notification, Notification.job_id == AssessmentJob.id)
            .where(
                AssessmentJob.status == JobStatus.FAILED,
                AssessmentJob.request_payload["notification"]["channel"].as_string()
                == NotificationChannel.SLACK.value,
                or_(
                    Notification.id.is_(None),
                    and_(
                        Notification.status == NotificationStatus.FAILED,
                        Notification.attempt_count < 3,
                    ),
                    and_(
                        Notification.status == NotificationStatus.SENDING,
                        Notification.attempt_count < 3,
                        Notification.updated_at < datetime.now(UTC) - timedelta(minutes=2),
                    ),
                ),
            )
            .order_by(AssessmentJob.created_at, AssessmentJob.id)
            .limit(limit)
        )
        result = await self._session.scalars(statement)
        return result.all()


class ToolRunRepository:
    """Persistence operations for provider tool executions."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(
        self,
        *,
        job_id: UUID,
        tool_name: str,
        provider: str,
        request_payload: Mapping[str, Any],
        operation_key: str | None = None,
        status: ToolRunStatus = ToolRunStatus.PENDING,
    ) -> ToolRun:
        """Create and flush a tool execution record."""
        tool_run = ToolRun(
            job_id=job_id,
            tool_name=tool_name,
            provider=provider,
            operation_key=operation_key,
            request_payload=dict(request_payload),
            status=status,
        )
        self._session.add(tool_run)
        await self._session.flush()
        return tool_run

    async def get(self, tool_run_id: UUID) -> ToolRun | None:
        """Get a tool run by primary key."""
        return await self._session.get(ToolRun, tool_run_id)

    async def get_by_operation_key(self, job_id: UUID, operation_key: str) -> ToolRun | None:
        """Get one idempotent logical operation for a job."""
        statement = select(ToolRun).where(
            ToolRun.job_id == job_id,
            ToolRun.operation_key == operation_key,
        )
        return await self._session.scalar(statement)

    async def list_for_job(self, job_id: UUID) -> Sequence[ToolRun]:
        """List tool runs for one assessment in creation order."""
        statement = (
            select(ToolRun).where(ToolRun.job_id == job_id).order_by(ToolRun.created_at, ToolRun.id)
        )
        result = await self._session.scalars(statement)
        return result.all()


class NotificationRepository:
    """Persistence operations for notification deliveries."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(
        self,
        *,
        job_id: UUID,
        channel: NotificationChannel,
        destination: str | None = None,
        status: NotificationStatus = NotificationStatus.PENDING,
    ) -> Notification:
        """Create and flush a notification delivery record."""
        notification = Notification(
            job_id=job_id,
            channel=channel,
            destination=destination,
            status=status,
        )
        self._session.add(notification)
        await self._session.flush()
        return notification

    async def get(self, notification_id: UUID) -> Notification | None:
        """Get a notification by primary key."""
        return await self._session.get(Notification, notification_id)

    async def get_for_job(self, job_id: UUID) -> Notification | None:
        """Get the single delivery record for a job."""
        statement = select(Notification).where(Notification.job_id == job_id)
        return await self._session.scalar(statement)

    async def list_for_job(self, job_id: UUID) -> Sequence[Notification]:
        """List notification records for one assessment in creation order."""
        statement = (
            select(Notification)
            .where(Notification.job_id == job_id)
            .order_by(Notification.created_at, Notification.id)
        )
        result = await self._session.scalars(statement)
        return result.all()
