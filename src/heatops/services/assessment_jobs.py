from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from heatops.db.models import AssessmentJob
from heatops.db.repositories import AssessmentJobRepository
from heatops.domain.job_state import JobStateMachine
from heatops.schemas.assessments import AssessmentRequest, JobStatus


class AssessmentJobNotFoundError(LookupError):
    """Raised when a requested assessment job does not exist."""

    def __init__(self, job_id: UUID) -> None:
        self.job_id = job_id
        super().__init__(f"assessment job {job_id} was not found")


class InvalidIdempotencyKeyError(ValueError):
    """Raised when an idempotency key cannot be persisted safely."""


class InvalidPaginationError(ValueError):
    """Raised when list pagination falls outside the service contract."""


class InvalidFailureDetailsError(ValueError):
    """Raised when terminal failure details are incomplete or too large."""


class IdempotencyConflictError(ValueError):
    """Raised when one idempotency key is reused for a different request."""


@dataclass(frozen=True, slots=True)
class JobCreationResult:
    """Result of an idempotent create operation."""

    job: AssessmentJob
    created: bool


class AssessmentJobService:
    """Coordinate job persistence, transactions, and lifecycle transitions."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._jobs = AssessmentJobRepository(session)

    async def create_job(
        self,
        *,
        idempotency_key: str,
        request: AssessmentRequest,
    ) -> AssessmentJob:
        """Create and commit a new queued assessment job."""
        normalized_key = self._normalize_idempotency_key(idempotency_key)

        try:
            job = await self._jobs.create(
                idempotency_key=normalized_key,
                request_payload=request.model_dump(mode="json"),
            )
            await self._session.commit()
        except Exception:
            await self._session.rollback()
            raise
        return job

    async def get_or_create_job(
        self,
        *,
        idempotency_key: str,
        request: AssessmentRequest,
    ) -> JobCreationResult:
        """Return an existing equivalent job or atomically create a new one."""
        normalized_key = self._normalize_idempotency_key(idempotency_key)
        request_payload = request.model_dump(mode="json")
        existing = await self._jobs.get_by_idempotency_key(normalized_key)
        if existing is not None:
            return await self._reuse_existing(existing, request_payload)

        try:
            job = await self._jobs.create(
                idempotency_key=normalized_key,
                request_payload=request_payload,
            )
            await self._session.commit()
            return JobCreationResult(job=job, created=True)
        except IntegrityError as integrity_error:
            await self._session.rollback()
            existing = await self._jobs.get_by_idempotency_key(normalized_key)
            if existing is None:
                raise integrity_error
            return await self._reuse_existing(existing, request_payload)
        except Exception:
            await self._session.rollback()
            raise

    async def get_job(self, job_id: UUID) -> AssessmentJob | None:
        """Return a job by ID, or None when it does not exist."""
        return await self._jobs.get(job_id)

    async def list_jobs(
        self,
        status: JobStatus,
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> Sequence[AssessmentJob]:
        """List jobs in a state with bounded offset pagination."""
        if not 1 <= limit <= 100:
            raise InvalidPaginationError("limit must be between 1 and 100")
        if offset < 0:
            raise InvalidPaginationError("offset must be greater than or equal to 0")
        return await self._jobs.list_by_status(status, limit=limit, offset=offset)

    async def list_failed_notification_candidates(
        self, *, limit: int = 25
    ) -> Sequence[AssessmentJob]:
        if not 1 <= limit <= 100:
            raise InvalidPaginationError("limit must be between 1 and 100")
        return await self._jobs.list_failed_notification_candidates(limit=limit)

    async def transition_job(
        self,
        job_id: UUID,
        target: JobStatus,
    ) -> AssessmentJob:
        """Lock, transition, and commit an existing assessment job."""
        try:
            job = await self._get_required_for_update(job_id)
            JobStateMachine.transition(job, target)
            await self._session.commit()
        except Exception:
            await self._session.rollback()
            raise
        return job

    async def fail_job(
        self,
        job_id: UUID,
        *,
        error_code: str,
        error_message: str,
    ) -> AssessmentJob:
        """Move a non-terminal job to failed and persist safe failure details."""
        normalized_code = error_code.strip()
        normalized_message = error_message.strip()
        if not normalized_code or len(normalized_code) > 100 or not normalized_message:
            raise InvalidFailureDetailsError(
                "error_code must be 1-100 characters and error_message must not be empty"
            )

        try:
            job = await self._get_required_for_update(job_id)
            JobStateMachine.transition(job, JobStatus.FAILED)
            job.error_code = normalized_code
            job.error_message = normalized_message
            await self._session.commit()
        except Exception:
            await self._session.rollback()
            raise
        return job

    async def _get_required_for_update(self, job_id: UUID) -> AssessmentJob:
        job = await self._jobs.get_for_update(job_id)
        if job is None:
            raise AssessmentJobNotFoundError(job_id)
        return job

    @staticmethod
    def _normalize_idempotency_key(idempotency_key: str) -> str:
        normalized_key = idempotency_key.strip()
        if not normalized_key or len(normalized_key) > 255:
            raise InvalidIdempotencyKeyError(
                "idempotency_key must contain between 1 and 255 characters"
            )
        return normalized_key

    async def _reuse_existing(
        self,
        existing: AssessmentJob,
        request_payload: Mapping[str, Any],
    ) -> JobCreationResult:
        if existing.request_payload != request_payload:
            await self._session.rollback()
            raise IdempotencyConflictError(
                "idempotency key is already associated with a different request"
            )
        await self._session.commit()
        return JobCreationResult(job=existing, created=False)
