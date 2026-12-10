import logging
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from heatops.api.dependencies import (
    get_db_session,
    get_summary_model,
    get_temperature_provider,
    require_internal_token,
)
from heatops.api.errors import ApiError
from heatops.core.config import Settings, get_settings
from heatops.db.models import AssessmentJob
from heatops.notifications.delivery import create_notification_transport
from heatops.providers.base import TemperatureProvider
from heatops.schemas.assessments import (
    AssessmentCreateResponse,
    AssessmentListResponse,
    AssessmentPollResponse,
    AssessmentRequest,
    AssessmentResponse,
    JobStatus,
    NotificationDeliveryResponse,
)
from heatops.services.assessment_jobs import (
    AssessmentJobNotFoundError,
    AssessmentJobService,
    IdempotencyConflictError,
)
from heatops.services.notification_delivery import (
    NotificationDeliveryService,
    NotificationNotReadyError,
)
from heatops.services.risk_evaluation import RiskEvaluationNotReadyError, RiskEvaluationService
from heatops.services.summary_generation import SummaryGenerationService, SummaryNotReadyError
from heatops.services.tool_execution import (
    InvalidAssessmentExecutionStateError,
    RoutePollInProgressError,
    RouteSubmissionNotFoundError,
    ToolExecutionService,
)
from heatops.summary.generator import StructuredSummaryModel

router = APIRouter(prefix="/api/v1/assessments", tags=["assessments"])
logger = logging.getLogger("heatops.assessments")
internal_router = APIRouter(
    prefix="/api/v1/internal/assessments",
    tags=["internal-assessments"],
    dependencies=[Depends(require_internal_token)],
)

DatabaseSession = Annotated[AsyncSession, Depends(get_db_session)]
Provider = Annotated[TemperatureProvider, Depends(get_temperature_provider)]
AppSettings = Annotated[Settings, Depends(get_settings)]
SummaryModel = Annotated[StructuredSummaryModel | None, Depends(get_summary_model)]
IdempotencyKey = Annotated[
    str,
    Header(
        alias="Idempotency-Key",
        min_length=1,
        max_length=255,
        pattern=r".*\S.*",
    ),
]


def to_assessment_response(job: AssessmentJob) -> AssessmentResponse:
    """Map the persistence model to the stable public response contract."""
    return AssessmentResponse(
        job_id=job.id,
        status=job.status,
        risk_level=job.risk_level,
        risk_result=job.risk_result,
        summary=job.summary,
        error_code=job.error_code,
        error_message=job.error_message,
        created_at=job.created_at,
        updated_at=job.updated_at,
        completed_at=job.completed_at,
    )


@router.post("", response_model=AssessmentCreateResponse, status_code=status.HTTP_201_CREATED)
async def create_assessment(
    payload: AssessmentRequest,
    response: Response,
    session: DatabaseSession,
    provider: Provider,
    settings: AppSettings,
    idempotency_key: IdempotencyKey,
) -> AssessmentCreateResponse:
    """Create one assessment per idempotency key and normalized request."""
    service = AssessmentJobService(session)
    try:
        result = await service.get_or_create_job(
            idempotency_key=idempotency_key,
            request=payload,
        )
    except IdempotencyConflictError as error:
        raise ApiError(
            status_code=status.HTTP_409_CONFLICT,
            code="idempotency_conflict",
            message=str(error),
        ) from error

    job = result.job
    if not result.created:
        response.status_code = status.HTTP_200_OK
    else:
        job = await ToolExecutionService(
            session,
            provider,
            max_attempts=settings.provider_max_attempts,
            retry_base_seconds=settings.provider_retry_base_seconds,
        ).start_assessment(result.job.id)
    logger.info(
        "assessment_submitted",
        extra={"job_id": str(job.id), "job_status": job.status.value, "new_job": result.created},
    )
    return AssessmentCreateResponse(
        job_id=job.id,
        status=job.status,
        created=result.created,
    )


@router.post(
    "/{job_id}/poll",
    response_model=AssessmentPollResponse,
    dependencies=[Depends(require_internal_token)],
)
async def poll_assessment(
    job_id: UUID,
    session: DatabaseSession,
    provider: Provider,
    settings: AppSettings,
) -> AssessmentPollResponse:
    """Read an existing provider activity without submitting a replacement."""
    service = ToolExecutionService(
        session,
        provider,
        max_attempts=settings.provider_max_attempts,
        retry_base_seconds=settings.provider_retry_base_seconds,
    )
    try:
        outcome = await service.poll_route(job_id)
    except AssessmentJobNotFoundError as error:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="assessment_not_found",
            message="Assessment job was not found",
        ) from error
    except (
        InvalidAssessmentExecutionStateError,
        RoutePollInProgressError,
        RouteSubmissionNotFoundError,
    ) as error:
        raise ApiError(
            status_code=status.HTTP_409_CONFLICT,
            code="assessment_not_pollable",
            message=str(error),
        ) from error

    return AssessmentPollResponse(
        job_id=outcome.job.id,
        status=outcome.job.status,
        tool_run_id=outcome.tool_run.id,
        activity_id=outcome.activity_id,
        activity_status=outcome.activity_status,
        error_code=outcome.error_code,
        error_message=outcome.error_message,
    )


@router.post(
    "/{job_id}/evaluate",
    response_model=AssessmentResponse,
    dependencies=[Depends(require_internal_token)],
)
async def evaluate_assessment(job_id: UUID, session: DatabaseSession) -> AssessmentResponse:
    """Persist one deterministic risk assessment from completed provider results."""
    try:
        job = await RiskEvaluationService(session).evaluate(job_id)
    except AssessmentJobNotFoundError as error:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="assessment_not_found",
            message="Assessment job was not found",
        ) from error
    except RiskEvaluationNotReadyError as error:
        raise ApiError(
            status_code=status.HTTP_409_CONFLICT,
            code="assessment_not_ready_for_evaluation",
            message=str(error),
        ) from error
    return to_assessment_response(job)


@router.post(
    "/{job_id}/summarize",
    response_model=AssessmentResponse,
    dependencies=[Depends(require_internal_token)],
)
async def summarize_assessment(
    job_id: UUID,
    session: DatabaseSession,
    model: SummaryModel,
) -> AssessmentResponse:
    """Write a validated summary and advance the job toward completion."""
    try:
        job = await SummaryGenerationService(session, model).summarize(job_id)
    except AssessmentJobNotFoundError as error:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="assessment_not_found",
            message="Assessment job was not found",
        ) from error
    except SummaryNotReadyError as error:
        raise ApiError(
            status_code=status.HTTP_409_CONFLICT,
            code="assessment_not_ready_for_summary",
            message=str(error),
        ) from error
    return to_assessment_response(job)


@router.post(
    "/{job_id}/notify",
    response_model=NotificationDeliveryResponse,
    dependencies=[Depends(require_internal_token)],
)
async def notify_assessment(
    job_id: UUID,
    session: DatabaseSession,
    settings: AppSettings,
) -> NotificationDeliveryResponse:
    """Attempt one mock or Slack delivery without rerunning assessment tools."""
    try:
        outcome = await NotificationDeliveryService(
            session,
            create_notification_transport(settings),
        ).deliver(job_id)
    except AssessmentJobNotFoundError as error:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="assessment_not_found",
            message="Assessment job was not found",
        ) from error
    except NotificationNotReadyError as error:
        raise ApiError(
            status_code=status.HTTP_409_CONFLICT,
            code="notification_not_ready",
            message=str(error),
        ) from error
    return NotificationDeliveryResponse(
        job_id=outcome.job.id,
        job_status=outcome.job.status,
        notification_id=outcome.notification.id,
        notification_status=outcome.notification.status.value,
        attempt_count=outcome.notification.attempt_count,
        provider_message_id=outcome.notification.provider_message_id,
        message=outcome.message,
    )


@router.get("/{job_id}", response_model=AssessmentResponse)
async def get_assessment(job_id: UUID, session: DatabaseSession) -> AssessmentResponse:
    """Return the current state and available output for one assessment."""
    job = await AssessmentJobService(session).get_job(job_id)
    if job is None:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="assessment_not_found",
            message="Assessment job was not found",
        )
    return to_assessment_response(job)


@internal_router.get("", response_model=AssessmentListResponse)
async def list_assessments(
    session: DatabaseSession,
    job_status: Annotated[JobStatus, Query(alias="status")],
    limit: Annotated[int, Query(ge=1, le=100)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AssessmentListResponse:
    """List jobs by state for authenticated internal workflow polling."""
    jobs = await AssessmentJobService(session).list_jobs(
        job_status,
        limit=limit,
        offset=offset,
    )
    return AssessmentListResponse(
        items=[to_assessment_response(job) for job in jobs],
        limit=limit,
        offset=offset,
    )


@internal_router.get("/failed-notifications", response_model=AssessmentListResponse)
async def list_failed_notification_candidates(
    session: DatabaseSession,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
) -> AssessmentListResponse:
    """List failed Slack jobs still eligible for an error alert."""
    jobs = await AssessmentJobService(session).list_failed_notification_candidates(limit=limit)
    return AssessmentListResponse(
        items=[to_assessment_response(job) for job in jobs],
        limit=limit,
        offset=0,
    )
