from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ErrorSchema(BaseModel):
    """Base schema for stable API error contracts."""

    model_config = ConfigDict(extra="forbid")


class FieldError(ErrorSchema):
    """One validation error associated with an input location."""

    location: list[str | int]
    message: str
    error_type: str
    input: Any | None = None


class ErrorDetail(ErrorSchema):
    """Machine-readable and human-readable API error information."""

    code: str
    message: str
    field_errors: list[FieldError] = Field(default_factory=list)


class ErrorResponse(ErrorSchema):
    """Top-level error envelope returned by HeatOps endpoints."""

    error: ErrorDetail
    correlation_id: str
