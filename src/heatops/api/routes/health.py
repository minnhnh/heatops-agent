from asyncio import timeout
from typing import Annotated, Literal, Protocol, runtime_checkable

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from heatops.api.dependencies import (
    get_db_session,
    get_temperature_provider,
    require_internal_token,
)
from heatops.api.errors import ApiError
from heatops.providers.base import TemperatureProvider
from heatops.providers.errors import ProviderError

router = APIRouter(prefix="/health", tags=["health"])


class LivenessResponse(BaseModel):
    """Response returned when the API process is alive."""

    status: Literal["ok"] = "ok"
    service: str


class ProviderHealthResponse(BaseModel):
    status: Literal["ok"] = "ok"
    provider: str


class ReadinessResponse(BaseModel):
    status: Literal["ready"] = "ready"
    database: Literal["ok"] = "ok"


@runtime_checkable
class ProviderConnectionCheck(Protocol):
    async def check_connection(self) -> None: ...


@router.get("/live", response_model=LivenessResponse)
async def liveness() -> LivenessResponse:
    """Report whether the API process is running."""
    return LivenessResponse(service="heatops-api")


@router.get("/ready", response_model=ReadinessResponse)
async def readiness(
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> ReadinessResponse:
    """Check that the API can reach its database without exposing connection details."""
    try:
        async with timeout(3):
            await session.execute(text("SELECT 1"))
    except (SQLAlchemyError, TimeoutError):
        raise ApiError(
            status_code=503,
            code="database_unavailable",
            message="Database is unavailable",
        ) from None
    return ReadinessResponse()


@router.get(
    "/provider",
    response_model=ProviderHealthResponse,
    dependencies=[Depends(require_internal_token)],
)
async def provider_health(
    provider: Annotated[TemperatureProvider, Depends(get_temperature_provider)],
) -> ProviderHealthResponse:
    """Check the selected remote provider without starting a billable analysis."""
    if provider.provider_name == "mock":
        return ProviderHealthResponse(provider="mock")
    if not isinstance(provider, ProviderConnectionCheck):
        raise ApiError(
            status_code=503,
            code="provider_health_unavailable",
            message="Provider connection check is unavailable",
        )
    try:
        await provider.check_connection()
    except ProviderError as error:
        raise ApiError(
            status_code=503,
            code="provider_unavailable",
            message=error.message,
        ) from None
    return ProviderHealthResponse(provider=provider.provider_name)
