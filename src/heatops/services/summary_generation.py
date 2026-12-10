from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from heatops.db.models import AssessmentJob, ToolRunStatus
from heatops.db.repositories import AssessmentJobRepository, ToolRunRepository
from heatops.domain.job_state import JobStateMachine
from heatops.providers.schemas import EnvironmentResult
from heatops.risk.engine import RiskResult
from heatops.schemas.assessments import AssessmentRequest, JobStatus, NotificationChannel
from heatops.services.assessment_jobs import AssessmentJobNotFoundError
from heatops.services.tool_execution import ENVIRONMENT_OPERATION_KEY
from heatops.summary.generator import StructuredSummaryModel, SummaryInput, generate_summary


class SummaryNotReadyError(ValueError):
    """The assessment has no validated risk or environment result to summarize."""


class SummaryGenerationService:
    """Persist a bounded summary without allowing a model to change risk facts."""

    def __init__(self, session: AsyncSession, model: StructuredSummaryModel | None = None) -> None:
        self._session = session
        self._model = model
        self._jobs = AssessmentJobRepository(session)
        self._runs = ToolRunRepository(session)

    async def summarize(self, job_id: UUID) -> AssessmentJob:
        try:
            job = await self._jobs.get_for_update(job_id)
            if job is None:
                raise AssessmentJobNotFoundError(job_id)
            if job.status is not JobStatus.SUMMARIZING:
                raise SummaryNotReadyError(
                    f"assessment job must be summarizing, but it is {job.status.value}"
                )
            if job.risk_result is None or job.risk_level is None:
                raise SummaryNotReadyError("risk result is missing")
            risk = RiskResult.model_validate(job.risk_result)
            if risk.risk_level is not job.risk_level:
                raise SummaryNotReadyError("stored risk level and risk result disagree")
            request = AssessmentRequest.model_validate(job.request_payload)
            environment_run = await self._runs.get_by_operation_key(
                job_id, ENVIRONMENT_OPERATION_KEY
            )
            if (
                environment_run is None
                or environment_run.status is not ToolRunStatus.COMPLETED
                or environment_run.response_payload is None
            ):
                raise SummaryNotReadyError("completed environmental facts are missing")
            environment = EnvironmentResult.model_validate(environment_run.response_payload)
            data = SummaryInput(
                risk=risk,
                scheduled_at=request.scheduled_at,
                provider=environment.provider,
                provider_valid_at=environment.valid_at,
            )
            job.summary = await generate_summary(data, self._model)
            target = (
                JobStatus.COMPLETED
                if request.notification.channel is NotificationChannel.NONE
                else JobStatus.NOTIFYING
            )
            JobStateMachine.transition(job, target)
            await self._session.commit()
            return job
        except Exception:
            await self._session.rollback()
            raise
