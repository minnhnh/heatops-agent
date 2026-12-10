from typing import Any

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic_core import PydanticUndefinedType

from heatops.core.context import get_correlation_id
from heatops.core.logging import redact_data
from heatops.schemas.errors import ErrorDetail, ErrorResponse, FieldError


def _safe_validation_input(value: Any, *, field_name: str | None = None) -> object | None:
    """Return a JSON-safe redacted representation of rejected input."""
    if isinstance(value, PydanticUndefinedType):
        return None
    redacted = redact_data(value, key=field_name)
    if isinstance(redacted, (str, int, float, bool, list, dict)) or redacted is None:
        return redacted
    return str(redacted)


async def request_validation_exception_handler(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Return validation failures using the stable HeatOps error envelope."""
    del request
    if not isinstance(exc, RequestValidationError):
        raise exc

    field_errors = [
        FieldError(
            location=list(error["loc"]),
            message=error["msg"],
            error_type=error["type"],
            input=_safe_validation_input(
                error.get("input"),
                field_name=str(error["loc"][-1]) if error["loc"] else None,
            ),
        )
        for error in exc.errors()
    ]
    response = ErrorResponse(
        error=ErrorDetail(
            code="validation_error",
            message="Request validation failed",
            field_errors=field_errors,
        ),
        correlation_id=get_correlation_id(),
    )
    return JSONResponse(status_code=422, content=response.model_dump(mode="json"))
