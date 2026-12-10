from typing import Self

from pydantic import AwareDatetime, Field, model_validator

from heatops.schemas.assessments import Coordinate, StrictSchema
from heatops.schemas.assessments import RouteActivityStatus as RouteActivityStatus


class EnvironmentRequest(StrictSchema):
    """Provider-independent input for environmental conditions."""

    location: Coordinate
    scheduled_at: AwareDatetime
    duration_minutes: int = Field(ge=1, le=1440)
    reference_temperature_c: float | None = Field(default=None, ge=-100, le=100)


class EnvironmentResult(StrictSchema):
    """Normalized environmental facts consumed by the risk engine."""

    provider: str = Field(min_length=1, max_length=50)
    location: Coordinate
    valid_at: AwareDatetime
    air_temperature_c: float | None = Field(default=None, ge=-100, le=100)
    reference_temperature_c: float | None = Field(default=None, ge=-100, le=100)
    feels_like_temperature_c: float = Field(ge=-100, le=100)
    relative_humidity_percent: float = Field(ge=0, le=100)
    wind_speed_mps: float | None = Field(default=None, ge=0, le=150)
    wet_bulb_globe_temperature_c: float | None = Field(default=None, ge=-100, le=100)


class RouteRequest(StrictSchema):
    """Provider-independent temperature-aware route request."""

    origin: Coordinate
    destination: Coordinate
    departure_at: AwareDatetime

    @model_validator(mode="after")
    def validate_distinct_endpoints(self) -> Self:
        """Reject routes that cannot travel anywhere."""
        if self.origin == self.destination:
            raise ValueError("route destination must differ from origin")
        return self


class RouteSubmissionResult(StrictSchema):
    """Acknowledgement returned exactly once after route submission."""

    activity_id: str = Field(min_length=1, max_length=255)
    status: RouteActivityStatus = RouteActivityStatus.PROCESSING

    @model_validator(mode="after")
    def validate_processing_status(self) -> Self:
        """A submitted async route must begin in processing state."""
        if self.status is not RouteActivityStatus.PROCESSING:
            raise ValueError("a route submission must have processing status")
        return self


class RouteResult(StrictSchema):
    """Normalized completed temperature-aware route."""

    provider: str = Field(min_length=1, max_length=50)
    origin: Coordinate | None = None
    destination: Coordinate | None = None
    distance_meters: float = Field(gt=0)
    duration_seconds: int = Field(gt=0)
    average_temperature_c: float = Field(ge=-100, le=100)
    maximum_temperature_c: float = Field(ge=-100, le=100)
    encoded_polyline: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def validate_temperature_range(self) -> Self:
        """Ensure the route maximum is not below its average."""
        if self.maximum_temperature_c < self.average_temperature_c:
            raise ValueError("maximum_temperature_c must be at least average_temperature_c")
        if self.origin is not None and self.origin == self.destination:
            raise ValueError("route result destination must differ from origin")
        return self


class RoutePollResult(StrictSchema):
    """One normalized read of an existing route activity."""

    activity_id: str = Field(min_length=1, max_length=255)
    status: RouteActivityStatus
    result: RouteResult | None = None
    error_code: str | None = Field(default=None, min_length=1, max_length=100)
    error_message: str | None = Field(default=None, min_length=1, max_length=1000)

    @model_validator(mode="after")
    def validate_status_payload(self) -> Self:
        """Keep processing, completed, and failed payloads unambiguous."""
        if self.status is RouteActivityStatus.PROCESSING:
            if (
                self.result is not None
                or self.error_code is not None
                or self.error_message is not None
            ):
                raise ValueError("processing route must not contain a result or error")
        elif self.status is RouteActivityStatus.COMPLETED:
            if self.result is None:
                raise ValueError("completed route must contain a result")
            if self.error_code is not None or self.error_message is not None:
                raise ValueError("completed route must not contain an error")
        elif self.result is not None or self.error_code is None or self.error_message is None:
            raise ValueError("failed route must contain error_code and error_message only")
        return self
