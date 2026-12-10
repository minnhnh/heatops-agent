import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from heatops.agent.planner import AgentPlanner
from heatops.core.context import bind_correlation_id, reset_correlation_id
from heatops.core.logging import CorrelationIdFilter
from heatops.db.base import utc_now
from heatops.db.models import ToolRunStatus
from heatops.db.repositories import ToolRunRepository
from heatops.providers.errors import (
    ProviderActivityPendingError,
    ProviderAuthenticationError,
    ProviderValidationError,
)
from heatops.providers.mock import MockProviderScenario, MockTemperatureProvider
from heatops.providers.schemas import (
    EnvironmentRequest,
    EnvironmentResult,
    RouteActivityStatus,
    RoutePollResult,
    RouteRequest,
    RouteSubmissionResult,
)
from heatops.schemas.assessments import AssessmentRequest, JobStatus
from heatops.services.assessment_jobs import AssessmentJobService
from heatops.services.risk_evaluation import RiskEvaluationService
from heatops.services.summary_generation import SummaryGenerationService
from heatops.services.tool_execution import (
    POLL_LEASE,
    InvalidAssessmentExecutionStateError,
    ToolExecutionService,
)


def request_payload(*, routing: bool = False) -> AssessmentRequest:
    payload: dict[str, object] = {
        "location": {"latitude": 33.4484, "longitude": -112.074},
        "scheduled_at": datetime(2027, 1, 15, 14, 0, tzinfo=UTC),
        "activity_type": "outdoor_maintenance",
        "duration_minutes": 120,
    }
    if routing:
        payload["routing"] = {
            "enabled": True,
            "destination": {"latitude": 33.502, "longitude": -112.03},
        }
    return AssessmentRequest.model_validate(payload)


async def create_job(
    db_session: AsyncSession,
    *,
    key: str,
    routing: bool = False,
) -> UUID:
    job = await AssessmentJobService(db_session).create_job(
        idempotency_key=key,
        request=request_payload(routing=routing),
    )
    return job.id


class FailedReadProvider:
    """Provider whose submitted activity ends in a terminal failed state."""

    provider_name = "failed-read"

    def __init__(self) -> None:
        self._delegate = MockTemperatureProvider()

    async def get_environment(self, request: EnvironmentRequest) -> EnvironmentResult:
        return await self._delegate.get_environment(request)

    async def create_route(self, request: RouteRequest) -> RouteSubmissionResult:
        return await self._delegate.create_route(request)

    async def read_route(self, activity_id: str) -> RoutePollResult:
        return RoutePollResult(
            activity_id=activity_id,
            status=RouteActivityStatus.FAILED,
            error_code="ROUTE_UNAVAILABLE",
            error_message="Route coverage is unavailable",
        )


class NotReadyReadProvider(FailedReadProvider):
    provider_name = "not-ready-read"

    async def read_route(self, activity_id: str) -> RoutePollResult:
        del activity_id
        raise ProviderActivityPendingError(
            "FortyGuard activity is not available", code="FG_NOT_FOUND"
        )


class LeakyAuthenticationProvider:
    """Misbehaving adapter used to verify defense-in-depth redaction."""

    provider_name = "leaky-auth"

    async def get_environment(self, request: EnvironmentRequest) -> EnvironmentResult:
        del request
        raise ProviderAuthenticationError(
            "Bearer secret-provider-token",
            code="INVALID_CREDENTIALS",
        )

    async def create_route(self, request: RouteRequest) -> RouteSubmissionResult:
        raise AssertionError(request)

    async def read_route(self, activity_id: str) -> RoutePollResult:
        raise AssertionError(activity_id)


class ValidationFailureProvider(LeakyAuthenticationProvider):
    """Provider that rejects normalized input without a retry."""

    provider_name = "validation-failure"

    async def get_environment(self, request: EnvironmentRequest) -> EnvironmentResult:
        del request
        raise ProviderValidationError("Unsupported coverage area", code="OUT_OF_COVERAGE")


async def test_direct_execution_persists_environment_and_moves_to_evaluation(
    db_session: AsyncSession,
) -> None:
    job_id = await create_job(db_session, key="direct-execution")
    service = ToolExecutionService(db_session, MockTemperatureProvider(), retry_base_seconds=0)

    job = await service.start_assessment(job_id)
    runs = await ToolRunRepository(db_session).list_for_job(job_id)

    assert job.status is JobStatus.EVALUATING
    assert len(runs) == 1
    assert runs[0].tool_name == "get_environment"
    assert runs[0].operation_key == "environment_fetch"
    assert runs[0].status is ToolRunStatus.COMPLETED
    assert runs[0].attempt_count == 1
    assert runs[0].latency_ms is not None
    assert runs[0].latency_ms >= 0
    assert runs[0].response_payload is not None
    assert runs[0].response_payload["provider"] == "mock"


async def test_model_outage_keeps_mock_execution_working(db_session: AsyncSession) -> None:
    class OfflineModel:
        async def generate_json(self, *, prompt: str, json_schema: dict[str, object]) -> str:
            del prompt, json_schema
            raise RuntimeError("model unavailable")

    job_id = await create_job(db_session, key="planner-model-outage")
    service = ToolExecutionService(
        db_session,
        MockTemperatureProvider(),
        planner=AgentPlanner(OfflineModel()),
        retry_base_seconds=0,
    )

    job = await service.start_assessment(job_id)

    assert job.status is JobStatus.EVALUATING
    assert job.plan_result is not None
    assert job.plan_result["source"] == "fallback"
    assert job.plan_result["fallback_reason"] == "model_unavailable"
    assert len(await ToolRunRepository(db_session).list_for_job(job_id)) == 1


async def test_summary_model_timeout_still_completes_job(db_session: AsyncSession) -> None:
    class TimeoutModel:
        async def generate_json(self, *, prompt: str, json_schema: dict[str, object]) -> str:
            del prompt, json_schema
            raise TimeoutError("model timeout")

    job_id = await create_job(db_session, key="summary-model-timeout")
    await ToolExecutionService(
        db_session, MockTemperatureProvider(), retry_base_seconds=0
    ).start_assessment(job_id)
    evaluated = await RiskEvaluationService(db_session).evaluate(job_id)
    risk_result = evaluated.risk_result
    summarized = await SummaryGenerationService(db_session, TimeoutModel()).summarize(job_id)

    assert summarized.status is JobStatus.COMPLETED
    assert summarized.risk_result == risk_result
    assert summarized.summary is not None
    assert "Heat risk: EXTREME." in summarized.summary


async def test_async_route_has_one_submit_and_read_only_polls(
    db_session: AsyncSession,
) -> None:
    job_id = await create_job(db_session, key="async-route", routing=True)
    provider = MockTemperatureProvider(
        scenario=MockProviderScenario.ASYNC_SUCCESS,
        processing_polls=1,
    )
    service = ToolExecutionService(db_session, provider, retry_base_seconds=0)

    started = await service.start_assessment(job_id)
    assert started.status is JobStatus.WAITING_EXTERNAL
    processing = await service.poll_route(job_id)
    assert processing.activity_status is RouteActivityStatus.PROCESSING
    assert processing.job.status is JobStatus.WAITING_EXTERNAL
    completed = await service.poll_route(job_id)

    assert completed.activity_status is RouteActivityStatus.COMPLETED
    assert completed.job.status is JobStatus.EVALUATING
    assert processing.activity_id == completed.activity_id

    runs = await ToolRunRepository(db_session).list_for_job(job_id)
    submissions = [run for run in runs if run.tool_name == "temperature_routing_submit"]
    reads = [run for run in runs if run.tool_name == "temperature_routing_read"]
    assert len(submissions) == 1
    assert len(reads) == 2
    assert submissions[0].status is ToolRunStatus.COMPLETED
    assert {run.activity_id for run in [*submissions, *reads]} == {completed.activity_id}

    with pytest.raises(InvalidAssessmentExecutionStateError):
        await service.poll_route(job_id)
    assert len(await ToolRunRepository(db_session).list_for_job(job_id)) == 4


async def test_retryable_timeouts_use_backoff_and_record_attempts(
    db_session: AsyncSession,
) -> None:
    job_id = await create_job(db_session, key="retry-route", routing=True)
    delays: list[float] = []

    async def record_sleep(delay: float) -> None:
        delays.append(delay)

    provider = MockTemperatureProvider(
        scenario=MockProviderScenario.TIMEOUT_ONCE_THEN_SUCCESS,
        processing_polls=1,
    )
    service = ToolExecutionService(
        db_session,
        provider,
        max_attempts=3,
        retry_base_seconds=0.25,
        sleep=record_sleep,
    )

    class RecordingHandler(logging.Handler):
        def __init__(self) -> None:
            super().__init__()
            self.records: list[logging.LogRecord] = []

        def emit(self, record: logging.LogRecord) -> None:
            self.records.append(record)

    handler = RecordingHandler()
    handler.addFilter(CorrelationIdFilter())
    tool_logger = logging.getLogger("heatops.tool_execution")
    tool_logger.addHandler(handler)
    token = bind_correlation_id("retry-correlation")
    try:
        await service.start_assessment(job_id)
        await service.poll_route(job_id)
        await service.poll_route(job_id)
    finally:
        reset_correlation_id(token)
        tool_logger.removeHandler(handler)

    runs = await ToolRunRepository(db_session).list_for_job(job_id)

    environment = next(run for run in runs if run.tool_name == "get_environment")
    submission = next(run for run in runs if run.tool_name == "temperature_routing_submit")
    reads = [run for run in runs if run.tool_name == "temperature_routing_read"]
    assert environment.attempt_count == 2
    assert submission.attempt_count == 2
    assert len(reads) == 2
    assert next(run for run in reads if run.status == ToolRunStatus.PROCESSING).attempt_count == 2
    assert next(run for run in reads if run.status == ToolRunStatus.COMPLETED).attempt_count == 1
    assert delays == [0.25, 0.25, 0.25]
    retry_records = [
        record for record in handler.records if record.msg == "provider_retry_scheduled"
    ]
    assert len(retry_records) == 3
    assert all(record.__dict__.get("job_id") == str(job_id) for record in retry_records)
    assert all(record.__dict__.get("tool_run_id") for record in retry_records)
    assert all(
        record.__dict__.get("correlation_id") == "retry-correlation" for record in retry_records
    )
    assert all(record.__dict__.get("delay_seconds") == 0.25 for record in retry_records)


async def test_stale_route_read_lease_is_released_before_next_poll(
    db_session: AsyncSession,
) -> None:
    job_id = await create_job(db_session, key="stale-poll-lease", routing=True)
    service = ToolExecutionService(db_session, MockTemperatureProvider(), retry_base_seconds=0)
    await service.start_assessment(job_id)
    stale = await ToolRunRepository(db_session).create(
        job_id=job_id,
        tool_name="temperature_routing_read",
        provider="mock",
        request_payload={"activity_id": "prior"},
        status=ToolRunStatus.RUNNING,
    )
    stale.updated_at = utc_now() - POLL_LEASE - timedelta(seconds=1)
    await db_session.commit()

    outcome = await service.poll_route(job_id)

    assert outcome.activity_status is RouteActivityStatus.COMPLETED
    await db_session.refresh(stale)
    assert stale.status is ToolRunStatus.FAILED
    assert stale.response_payload is not None
    assert stale.response_payload["error"]["code"] == "POLL_LEASE_EXPIRED"


async def test_authentication_error_is_not_retried_and_fails_job(
    db_session: AsyncSession,
) -> None:
    job_id = await create_job(db_session, key="auth-failure")
    service = ToolExecutionService(
        db_session,
        LeakyAuthenticationProvider(),
        max_attempts=3,
        retry_base_seconds=0,
    )

    job = await service.start_assessment(job_id)
    runs = await ToolRunRepository(db_session).list_for_job(job_id)

    assert job.status is JobStatus.FAILED
    assert job.error_code == "provider_authentication"
    assert job.error_message == "Bearer [REDACTED]"
    assert len(runs) == 1
    assert runs[0].status is ToolRunStatus.FAILED
    assert runs[0].attempt_count == 1
    assert runs[0].response_payload is not None
    assert runs[0].response_payload["error"]["message"] == "Bearer [REDACTED]"


async def test_terminal_route_result_fails_submission_and_job(
    db_session: AsyncSession,
) -> None:
    job_id = await create_job(db_session, key="terminal-route", routing=True)
    service = ToolExecutionService(db_session, FailedReadProvider(), retry_base_seconds=0)
    await service.start_assessment(job_id)

    outcome = await service.poll_route(job_id)
    runs = await ToolRunRepository(db_session).list_for_job(job_id)
    submission = next(run for run in runs if run.tool_name == "temperature_routing_submit")
    read = next(run for run in runs if run.tool_name == "temperature_routing_read")

    assert outcome.activity_status is RouteActivityStatus.FAILED
    assert outcome.job.status is JobStatus.FAILED
    assert outcome.job.error_code == "ROUTE_UNAVAILABLE"
    assert submission.status is ToolRunStatus.FAILED
    assert read.status is ToolRunStatus.FAILED


async def test_new_route_activity_404_waits_for_next_poller_tick(db_session: AsyncSession) -> None:
    job_id = await create_job(db_session, key="pending-route-visibility", routing=True)
    service = ToolExecutionService(db_session, NotReadyReadProvider(), retry_base_seconds=0)
    await service.start_assessment(job_id)

    outcome = await service.poll_route(job_id)
    runs = await ToolRunRepository(db_session).list_for_job(job_id)

    assert outcome.activity_status is RouteActivityStatus.PROCESSING
    assert outcome.job.status is JobStatus.WAITING_EXTERNAL
    assert len([run for run in runs if run.tool_name == "temperature_routing_submit"]) == 1
    assert runs[-1].status is ToolRunStatus.PROCESSING
    assert runs[-1].attempt_count == 1


async def test_stale_route_activity_404_fails_job(db_session: AsyncSession) -> None:
    job_id = await create_job(db_session, key="stale-route-visibility", routing=True)
    service = ToolExecutionService(db_session, NotReadyReadProvider(), retry_base_seconds=0)
    await service.start_assessment(job_id)
    runs = await ToolRunRepository(db_session).list_for_job(job_id)
    submission = next(run for run in runs if run.tool_name == "temperature_routing_submit")
    submission.created_at = utc_now() - timedelta(minutes=6)
    await db_session.commit()

    outcome = await service.poll_route(job_id)

    assert outcome.activity_status is RouteActivityStatus.FAILED
    assert outcome.job.status is JobStatus.FAILED
    assert outcome.job.error_code == "provider_temporary"


async def test_validation_error_is_not_retried(db_session: AsyncSession) -> None:
    job_id = await create_job(db_session, key="validation-failure")
    service = ToolExecutionService(
        db_session,
        ValidationFailureProvider(),
        max_attempts=3,
        retry_base_seconds=0,
    )

    job = await service.start_assessment(job_id)
    runs = await ToolRunRepository(db_session).list_for_job(job_id)

    assert job.status is JobStatus.FAILED
    assert job.error_code == "provider_validation"
    assert len(runs) == 1
    assert runs[0].attempt_count == 1
