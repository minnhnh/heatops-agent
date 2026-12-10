from dataclasses import dataclass

from fastapi import Request
from fastapi.responses import JSONResponse

from heatops.core.context import get_correlation_id
from heatops.schemas.errors import ErrorDetail, ErrorResponse


@dataclass(slots=True)
class ApiError(Exception):
    """Expected API failure rendered with the stable error envelope."""

    status_code: int
    code: str
    message: str


async def api_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """Render an expected API failure without leaking internal details."""
    del request
    if not isinstance(exc, ApiError):
        raise exc

    response = ErrorResponse(
        error=ErrorDetail(code=exc.code, message=exc.message),
        correlation_id=get_correlation_id(),
    )
    return JSONResponse(status_code=exc.status_code, content=response.model_dump(mode="json"))
