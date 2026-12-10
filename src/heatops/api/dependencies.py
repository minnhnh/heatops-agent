from collections.abc import AsyncIterator
from secrets import compare_digest
from typing import Annotated, cast

from fastapi import Depends, Header, Request
from sqlalchemy.ext.asyncio import AsyncSession

from heatops.api.errors import ApiError
from heatops.core.config import Settings, get_settings
from heatops.db.session import Database
from heatops.providers.base import TemperatureProvider
from heatops.summary.generator import StructuredSummaryModel


async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    """Yield one async database session for an HTTP request."""
    database = cast(Database, request.app.state.database)
    async with database.sessions() as session:
        yield session


def get_temperature_provider(request: Request) -> TemperatureProvider:
    """Return the application-scoped provider used across submit and poll requests."""
    return cast(TemperatureProvider, request.app.state.temperature_provider)


def get_summary_model() -> StructuredSummaryModel | None:
    """Use deterministic summaries until a live LLM adapter is configured."""
    return None


async def require_internal_token(
    settings: Annotated[Settings, Depends(get_settings)],
    supplied_token: Annotated[str | None, Header(alias="X-Internal-Token")] = None,
) -> None:
    """Require the shared token used by trusted internal workflow callers."""
    configured_secret = settings.internal_api_token
    if configured_secret is None:
        raise ApiError(
            status_code=503,
            code="internal_auth_not_configured",
            message="Internal API authentication is not configured",
        )

    configured_token = configured_secret.get_secret_value()
    if (
        supplied_token is None
        or not configured_token
        or not compare_digest(supplied_token.encode(), configured_token.encode())
    ):
        raise ApiError(
            status_code=401,
            code="invalid_internal_token",
            message="Internal API authentication failed",
        )
