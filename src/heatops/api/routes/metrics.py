"""Authenticated, aggregate operational metrics from durable database records."""

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from heatops.api.dependencies import get_db_session, require_internal_token
from heatops.db.models import AssessmentJob, ToolRun, ToolRunStatus
from heatops.schemas.assessments import JobStatus

router = APIRouter(
    prefix="/api/v1/internal",
    tags=["internal-metrics"],
    dependencies=[Depends(require_internal_token)],
)


class OperationalMetrics(BaseModel):
    job_counts: dict[str, int]
    tool_run_counts: dict[str, int]
    provider_retry_count: int
    average_tool_latency_ms: float | None


@router.get("/metrics", response_model=OperationalMetrics)
async def operational_metrics(
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> OperationalMetrics:
    """Return counts and latency without exposing requests, responses, or secrets."""
    job_counts = {status.value: 0 for status in JobStatus}
    for job_status, count in (
        await session.execute(
            select(AssessmentJob.status, func.count(AssessmentJob.id)).group_by(
                AssessmentJob.status
            )
        )
    ).all():
        job_counts[job_status.value] = count

    tool_run_counts = {status.value: 0 for status in ToolRunStatus}
    for tool_status, count in (
        await session.execute(
            select(ToolRun.status, func.count(ToolRun.id)).group_by(ToolRun.status)
        )
    ).all():
        tool_run_counts[tool_status.value] = count

    retry_count, average_latency = (
        await session.execute(
            select(
                func.coalesce(
                    func.sum(case((ToolRun.attempt_count > 1, ToolRun.attempt_count - 1), else_=0)),
                    0,
                ),
                func.avg(ToolRun.latency_ms),
            )
        )
    ).one()
    return OperationalMetrics(
        job_counts=job_counts,
        tool_run_counts=tool_run_counts,
        provider_retry_count=int(retry_count) if isinstance(retry_count, (int, float)) else 0,
        average_tool_latency_ms=(
            float(average_latency) if isinstance(average_latency, (int, float)) else None
        ),
    )
