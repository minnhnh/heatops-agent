from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from heatops.db.models import AssessmentJob, ToolRunStatus
from heatops.db.repositories import AssessmentJobRepository, ToolRunRepository
from heatops.domain.job_state import JobStateMachine
from heatops.providers.schemas import EnvironmentResult, RouteResult
from heatops.risk.engine import RiskInput, assess_risk, load_risk_thresholds
from heatops.schemas.assessments import AssessmentRequest, JobStatus
from heatops.services.assessment_jobs import AssessmentJobNotFoundError
from heatops.services.tool_execution import ENVIRONMENT_OPERATION_KEY, ROUTE_SUBMIT_OPERATION_KEY


class RiskEvaluationNotReadyError(ValueError):
    """The assessment lacks a completed provider result or valid state."""


class RiskEvaluationService:
    """Evaluate persisted normalized tool results exactly once per job."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._jobs = AssessmentJobRepository(session)
        self._runs = ToolRunRepository(session)

    async def evaluate(self, job_id: UUID) -> AssessmentJob:
        try:
            job = await self._jobs.get_for_update(job_id)
            if job is None:
                raise AssessmentJobNotFoundError(job_id)
            if job.status is not JobStatus.EVALUATING:
                raise RiskEvaluationNotReadyError(
                    f"assessment job must be evaluating, but it is {job.status.value}"
                )

            request = AssessmentRequest.model_validate(job.request_payload)
            environment_run = await self._runs.get_by_operation_key(
                job_id, ENVIRONMENT_OPERATION_KEY
            )
            if (
                environment_run is None
                or environment_run.status is not ToolRunStatus.COMPLETED
                or environment_run.response_payload is None
            ):
                raise RiskEvaluationNotReadyError("completed environment result is missing")
            environment = EnvironmentResult.model_validate(environment_run.response_payload)

            route = None
            if request.routing.enabled:
                submission = await self._runs.get_by_operation_key(
                    job_id, ROUTE_SUBMIT_OPERATION_KEY
                )
                if (
                    submission is None
                    or submission.status is not ToolRunStatus.COMPLETED
                    or submission.response_payload is None
                ):
                    raise RiskEvaluationNotReadyError("completed route result is missing")
                final = submission.response_payload.get("final")
                if not isinstance(final, dict) or not isinstance(final.get("result"), dict):
                    raise RiskEvaluationNotReadyError("normalized route result is missing")
                route = RouteResult.model_validate(final["result"])

            result = assess_risk(
                RiskInput(
                    environment=environment,
                    duration_minutes=request.duration_minutes,
                    route=route,
                ),
                load_risk_thresholds(),
            )
            job.risk_level = result.risk_level
            job.risk_result = result.model_dump(mode="json")
            JobStateMachine.transition(job, JobStatus.SUMMARIZING)
            await self._session.commit()
            return job
        except Exception:
            await self._session.rollback()
            raise
