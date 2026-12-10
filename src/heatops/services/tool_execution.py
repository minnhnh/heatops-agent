import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from time import perf_counter
from typing import Any, cast
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from heatops.agent.planner import AgentPlanner
from heatops.agent.policies import validate_plan
from heatops.agent.schemas import PlannerDecision
from heatops.core.logging import redact_data, redact_text
from heatops.db.base import utc_now
from heatops.db.models import AssessmentJob, ToolRun, ToolRunStatus
from heatops.db.repositories import AssessmentJobRepository, ToolRunRepository
from heatops.domain.job_state import JobStateMachine
from heatops.providers.base import TemperatureProvider
from heatops.providers.errors import (
    ProviderActivityPendingError,
    ProviderError,
    ProviderRateLimitError,
)
from heatops.providers.schemas import (
    EnvironmentRequest,
    RouteActivityStatus,
    RoutePollResult,
    RouteRequest,
    RouteSubmissionResult,
)
from heatops.schemas.assessments import AssessmentRequest, JobStatus
from heatops.services.assessment_jobs import AssessmentJobNotFoundError

ENVIRONMENT_OPERATION_KEY = "environment_fetch"
ROUTE_SUBMIT_OPERATION_KEY = "temperature_routing_submit"
ACTIVITY_VISIBILITY_GRACE = timedelta(minutes=5)
POLL_LEASE = timedelta(minutes=10)
logger = logging.getLogger("heatops.tool_execution")

Sleep = Callable[[float], Awaitable[None]]


class InvalidAssessmentExecutionStateError(ValueError):
    """Raised when execution or polling is requested in the wrong job state."""

    def __init__(self, current: JobStatus, expected: JobStatus) -> None:
        self.current = current
        self.expected = expected
        super().__init__(f"assessment job must be {expected.value}, but it is {current.value}")


class RouteSubmissionNotFoundError(LookupError):
    """Raised when a waiting job has no persisted route activity."""


class RoutePollInProgressError(ValueError):
    """Raised when another worker is already reading this route activity."""


@dataclass(frozen=True, slots=True)
class ToolCallOutcome[ResultT: BaseModel]:
    """Persisted result of one logical provider call with bounded retries."""

    tool_run: ToolRun
    result: ResultT | None = None
    error: ProviderError | None = None


@dataclass(frozen=True, slots=True)
class RoutePollOutcome:
    """Job and activity state returned after reading an existing route."""

    job: AssessmentJob
    tool_run: ToolRun
    activity_id: str
    activity_status: RouteActivityStatus
    error_code: str | None = None
    error_message: str | None = None


class ToolExecutionService:
    """Execute provider tools with durable audit records and bounded retries."""

    def __init__(
        self,
        session: AsyncSession,
        provider: TemperatureProvider,
        *,
        max_attempts: int = 3,
        retry_base_seconds: float = 0.1,
        sleep: Sleep = asyncio.sleep,
        planner: AgentPlanner | None = None,
    ) -> None:
        if not 1 <= max_attempts <= 5:
            raise ValueError("max_attempts must be between 1 and 5")
        if not 0 <= retry_base_seconds <= 10:
            raise ValueError("retry_base_seconds must be between 0 and 10")
        self._session = session
        self._provider = provider
        self._jobs = AssessmentJobRepository(session)
        self._tool_runs = ToolRunRepository(session)
        self._max_attempts = max_attempts
        self._retry_base_seconds = retry_base_seconds
        self._sleep = sleep
        self._planner = planner or AgentPlanner()

    async def start_assessment(self, job_id: UUID) -> AssessmentJob:
        """Fetch environment data and submit an optional route exactly once."""
        job = await self._prepare_job_for_execution(job_id)
        request = AssessmentRequest.model_validate(job.request_payload)
        if job.plan_result is None:
            raise AssertionError("assessment execution requires a persisted plan")
        decision = PlannerDecision.model_validate(
            {key: job.plan_result[key] for key in ("tools", "requires_approval")}
        )
        validate_plan(decision, request)

        environment_request = EnvironmentRequest(
            location=request.location,
            scheduled_at=request.scheduled_at,
            duration_minutes=request.duration_minutes,
            reference_temperature_c=request.reference_temperature_c,
        )
        environment = await self._call_provider(
            job_id=job.id,
            tool_name="get_environment",
            operation_key=ENVIRONMENT_OPERATION_KEY,
            request_payload=environment_request.model_dump(mode="json"),
            operation=lambda: self._provider.get_environment(environment_request),
            completed_status=ToolRunStatus.COMPLETED,
        )
        if environment.error is not None:
            return await self._fail_job(job.id, environment.error)

        if not request.routing.enabled:
            return await self._transition_job(job.id, JobStatus.EXECUTING, JobStatus.EVALUATING)

        destination = request.routing.destination
        if destination is None:  # Protected by AssessmentRequest validation.
            raise AssertionError("enabled routing must include a destination")
        route_request = RouteRequest(
            origin=request.location,
            destination=destination,
            departure_at=request.scheduled_at,
        )
        submission = await self._call_provider(
            job_id=job.id,
            tool_name="temperature_routing_submit",
            operation_key=ROUTE_SUBMIT_OPERATION_KEY,
            request_payload=route_request.model_dump(mode="json"),
            operation=lambda: self._provider.create_route(route_request),
            completed_status=ToolRunStatus.PROCESSING,
        )
        if submission.error is not None:
            return await self._fail_job(job.id, submission.error)
        return await self._transition_job(
            job.id,
            JobStatus.EXECUTING,
            JobStatus.WAITING_EXTERNAL,
        )

    async def poll_route(self, job_id: UUID) -> RoutePollOutcome:
        """Read a stored route activity without ever submitting a new one."""
        job, submission = await self._get_pollable_job_and_submission(job_id)
        activity_id = submission.activity_id
        if activity_id is None:
            raise RouteSubmissionNotFoundError("route submission has no activity_id")

        poll = await self._call_provider(
            job_id=job.id,
            tool_name="temperature_routing_read",
            operation_key=None,
            request_payload={"activity_id": activity_id},
            operation=lambda: self._provider.read_route(activity_id),
            completed_status=ToolRunStatus.COMPLETED,
        )
        if poll.error is not None:
            if (
                isinstance(poll.error, ProviderActivityPendingError)
                and utc_now() - submission.created_at < ACTIVITY_VISIBILITY_GRACE
            ):
                poll.tool_run.status = ToolRunStatus.PROCESSING
                await self._session.commit()
                return RoutePollOutcome(
                    job=job,
                    tool_run=poll.tool_run,
                    activity_id=activity_id,
                    activity_status=RouteActivityStatus.PROCESSING,
                )
            await self._finish_submission(
                submission,
                ToolRunStatus.FAILED,
                {
                    "error": self._provider_error_payload(poll.error),
                },
            )
            failed_job = await self._fail_job(job.id, poll.error)
            return RoutePollOutcome(
                job=failed_job,
                tool_run=poll.tool_run,
                activity_id=activity_id,
                activity_status=RouteActivityStatus.FAILED,
                error_code=poll.error.code,
                error_message=redact_text(poll.error.message),
            )

        result = poll.result
        if result is None:
            raise AssertionError("successful route poll must contain a result")
        if result.status is RouteActivityStatus.PROCESSING:
            return RoutePollOutcome(
                job=job,
                tool_run=poll.tool_run,
                activity_id=activity_id,
                activity_status=result.status,
            )

        final_payload = result.model_dump(mode="json")
        if result.status is RouteActivityStatus.FAILED:
            await self._finish_submission(submission, ToolRunStatus.FAILED, final_payload)
            failed_job = await self._fail_job_from_result(job.id, result)
            return RoutePollOutcome(
                job=failed_job,
                tool_run=poll.tool_run,
                activity_id=activity_id,
                activity_status=result.status,
                error_code=result.error_code,
                error_message=(
                    redact_text(result.error_message) if result.error_message is not None else None
                ),
            )

        await self._finish_submission(submission, ToolRunStatus.COMPLETED, final_payload)
        completed_job = await self._transition_job(
            job.id,
            JobStatus.WAITING_EXTERNAL,
            JobStatus.EVALUATING,
        )
        return RoutePollOutcome(
            job=completed_job,
            tool_run=poll.tool_run,
            activity_id=activity_id,
            activity_status=result.status,
        )

    async def _prepare_job_for_execution(self, job_id: UUID) -> AssessmentJob:
        try:
            job = await self._get_required_job_for_update(job_id)
            if job.status is not JobStatus.QUEUED:
                raise InvalidAssessmentExecutionStateError(job.status, JobStatus.QUEUED)
            JobStateMachine.transition(job, JobStatus.PLANNING)
            await self._session.commit()
            request = AssessmentRequest.model_validate(job.request_payload)
            plan = await self._planner.plan(request)
            decision = PlannerDecision(tools=plan.tools, requires_approval=plan.requires_approval)
            validate_plan(decision, request)
            job.plan_result = self._redacted_mapping(plan.model_dump(mode="json"))
            JobStateMachine.transition(job, JobStatus.EXECUTING)
            await self._session.commit()
            return job
        except Exception:
            await self._session.rollback()
            raise

    async def _get_pollable_job_and_submission(
        self,
        job_id: UUID,
    ) -> tuple[AssessmentJob, ToolRun]:
        try:
            job = await self._get_required_job_for_update(job_id)
            if job.status is not JobStatus.WAITING_EXTERNAL:
                raise InvalidAssessmentExecutionStateError(
                    job.status,
                    JobStatus.WAITING_EXTERNAL,
                )
            submission = await self._tool_runs.get_by_operation_key(
                job_id,
                ROUTE_SUBMIT_OPERATION_KEY,
            )
            if submission is None or submission.activity_id is None:
                raise RouteSubmissionNotFoundError(
                    "waiting assessment has no persisted route submission"
                )
            await self._session.commit()
            return job, submission
        except Exception:
            await self._session.rollback()
            raise

    async def _call_provider[ResultT: BaseModel](
        self,
        *,
        job_id: UUID,
        tool_name: str,
        operation_key: str | None,
        request_payload: Mapping[str, Any],
        operation: Callable[[], Awaitable[ResultT]],
        completed_status: ToolRunStatus,
    ) -> ToolCallOutcome[ResultT]:
        try:
            if tool_name == "temperature_routing_read":
                await self._session.execute(
                    update(ToolRun)
                    .where(
                        ToolRun.job_id == job_id,
                        ToolRun.tool_name == tool_name,
                        ToolRun.status == ToolRunStatus.RUNNING,
                        ToolRun.updated_at < utc_now() - POLL_LEASE,
                    )
                    .values(
                        status=ToolRunStatus.FAILED,
                        response_payload={
                            "error": {
                                "code": "POLL_LEASE_EXPIRED",
                                "message": "Route read worker stopped before recording a result",
                            }
                        },
                    )
                )
            tool_run = await self._tool_runs.create(
                job_id=job_id,
                tool_name=tool_name,
                provider=self._provider.provider_name,
                operation_key=operation_key,
                request_payload=self._redacted_mapping(request_payload),
                status=ToolRunStatus.RUNNING,
            )
            await self._session.commit()
        except IntegrityError:
            await self._session.rollback()
            if tool_name == "temperature_routing_read":
                raise RoutePollInProgressError("route activity is already being polled") from None
            raise
        except Exception:
            await self._session.rollback()
            raise
        log_context = {
            "job_id": str(job_id),
            "tool_run_id": str(tool_run.id),
            "tool_name": tool_name,
            "provider": self._provider.provider_name,
        }

        for attempt in range(1, self._max_attempts + 1):
            tool_run.attempt_count = attempt
            await self._session.commit()
            started_at = perf_counter()
            try:
                result = await operation()
            except ProviderError as error:
                self._add_latency(tool_run, started_at)
                tool_run.response_payload = {
                    "error": self._provider_error_payload(error),
                }
                if error.retryable and attempt < self._max_attempts:
                    tool_run.status = ToolRunStatus.RUNNING
                    await self._session.commit()
                    delay = self._retry_delay(error, attempt)
                    logger.warning(
                        "provider_retry_scheduled",
                        extra={
                            **log_context,
                            "attempt": attempt,
                            "error_code": error.code,
                            "delay_seconds": delay,
                            "latency_ms": round(tool_run.latency_ms or 0, 2),
                        },
                    )
                    await self._sleep(delay)
                    continue
                tool_run.status = ToolRunStatus.FAILED
                await self._session.commit()
                logger.warning(
                    "provider_call_failed",
                    extra={
                        **log_context,
                        "attempt": attempt,
                        "error_code": error.code,
                        "latency_ms": round(tool_run.latency_ms or 0, 2),
                    },
                )
                return ToolCallOutcome(tool_run=tool_run, error=error)
            except Exception:
                self._add_latency(tool_run, started_at)
                tool_run.status = ToolRunStatus.FAILED
                tool_run.response_payload = {
                    "error": {
                        "code": "UNEXPECTED_PROVIDER_ERROR",
                        "message": "Provider operation failed unexpectedly",
                        "retryable": False,
                    }
                }
                await self._session.commit()
                logger.error(
                    "provider_call_unexpected_failure",
                    extra={
                        **log_context,
                        "attempt": attempt,
                        "latency_ms": round(tool_run.latency_ms or 0, 2),
                    },
                )
                raise

            self._add_latency(tool_run, started_at)
            tool_run.response_payload = self._redacted_mapping(result.model_dump(mode="json"))
            tool_run.activity_id = self._activity_id(result)
            if isinstance(result, RoutePollResult):
                tool_run.status = self._poll_tool_run_status(result)
            else:
                tool_run.status = completed_status
            await self._session.commit()
            logger.info(
                "provider_call_completed",
                extra={
                    **log_context,
                    "attempt": attempt,
                    "tool_status": tool_run.status.value,
                    "latency_ms": round(tool_run.latency_ms or 0, 2),
                },
            )
            return ToolCallOutcome(tool_run=tool_run, result=result)

        raise AssertionError("bounded retry loop must return an outcome")

    async def _finish_submission(
        self,
        submission: ToolRun,
        status: ToolRunStatus,
        final_payload: Mapping[str, Any],
    ) -> None:
        submission.status = status
        submission.response_payload = {
            "submission": submission.response_payload,
            "final": self._redacted_mapping(final_payload),
        }
        await self._session.commit()

    async def _transition_job(
        self,
        job_id: UUID,
        expected: JobStatus,
        target: JobStatus,
    ) -> AssessmentJob:
        try:
            job = await self._get_required_job_for_update(job_id)
            if job.status is not expected:
                raise InvalidAssessmentExecutionStateError(job.status, expected)
            JobStateMachine.transition(job, target)
            await self._session.commit()
            return job
        except Exception:
            await self._session.rollback()
            raise

    async def _fail_job(self, job_id: UUID, error: ProviderError) -> AssessmentJob:
        return await self._fail_job_with_details(
            job_id,
            error_code=f"provider_{error.category.value}",
            error_message=error.message,
        )

    async def _fail_job_from_result(
        self,
        job_id: UUID,
        result: RoutePollResult,
    ) -> AssessmentJob:
        return await self._fail_job_with_details(
            job_id,
            error_code=result.error_code or "route_failed",
            error_message=redact_text(result.error_message or "Route processing failed"),
        )

    async def _fail_job_with_details(
        self,
        job_id: UUID,
        *,
        error_code: str,
        error_message: str,
    ) -> AssessmentJob:
        try:
            job = await self._get_required_job_for_update(job_id)
            JobStateMachine.transition(job, JobStatus.FAILED)
            job.error_code = error_code[:100]
            job.error_message = redact_text(error_message)
            await self._session.commit()
            return job
        except Exception:
            await self._session.rollback()
            raise

    async def _get_required_job_for_update(self, job_id: UUID) -> AssessmentJob:
        job = await self._jobs.get_for_update(job_id)
        if job is None:
            raise AssessmentJobNotFoundError(job_id)
        return job

    def _retry_delay(self, error: ProviderError, attempt: int) -> float:
        if isinstance(error, ProviderRateLimitError) and error.retry_after_seconds is not None:
            return min(error.retry_after_seconds, 10)
        delay = self._retry_base_seconds * (2.0 ** (attempt - 1))
        return min(delay, 10.0)

    @staticmethod
    def _activity_id(result: BaseModel) -> str | None:
        if isinstance(result, (RouteSubmissionResult, RoutePollResult)):
            return result.activity_id
        return None

    @staticmethod
    def _poll_tool_run_status(result: RoutePollResult) -> ToolRunStatus:
        if result.status is RouteActivityStatus.PROCESSING:
            return ToolRunStatus.PROCESSING
        if result.status is RouteActivityStatus.COMPLETED:
            return ToolRunStatus.COMPLETED
        return ToolRunStatus.FAILED

    @staticmethod
    def _provider_error_payload(error: ProviderError) -> dict[str, object]:
        return {
            "category": error.category.value,
            "code": error.code,
            "message": redact_text(error.message),
            "retryable": error.retryable,
        }

    @staticmethod
    def _redacted_mapping(value: Mapping[str, Any]) -> dict[str, Any]:
        redacted = redact_data(value)
        if not isinstance(redacted, dict):
            raise TypeError("redacted provider payload must remain a mapping")
        return cast(dict[str, Any], redacted)

    @staticmethod
    def _add_latency(tool_run: ToolRun, started_at: float) -> None:
        elapsed_ms = max((perf_counter() - started_at) * 1000, 0)
        tool_run.latency_ms = (tool_run.latency_ms or 0) + elapsed_ms
