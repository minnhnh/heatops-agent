from enum import StrEnum
from typing import Self
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator


class StrictSchema(BaseModel):
    """Base schema that rejects unexpected fields and trims strings."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ActivityType(StrEnum):
    """Supported operational activity categories."""

    OUTDOOR_MAINTENANCE = "outdoor_maintenance"
    CONSTRUCTION = "construction"
    SITE_INSPECTION = "site_inspection"
    FIELD_DELIVERY = "field_delivery"
    EMERGENCY_RESPONSE = "emergency_response"
    OTHER = "other"


class NotificationChannel(StrEnum):
    """Notification channels supported by the MVP contract."""

    NONE = "none"
    SLACK = "slack"
    TELEGRAM = "telegram"
    EMAIL = "email"


class JobStatus(StrEnum):
    """Assessment job states exposed by the API."""

    QUEUED = "queued"
    PLANNING = "planning"
    EXECUTING = "executing"
    WAITING_EXTERNAL = "waiting_external"
    EVALUATING = "evaluating"
    SUMMARIZING = "summarizing"
    NOTIFYING = "notifying"
    COMPLETED = "completed"
    FAILED = "failed"


class RouteActivityStatus(StrEnum):
    """Normalized states returned while polling an asynchronous route."""

    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


class RiskLevel(StrEnum):
    """Risk levels produced by the deterministic risk engine."""

    LOW = "low"
    MODERATE = "moderate"
    HIGH = "high"
    EXTREME = "extreme"


class Coordinate(StrictSchema):
    """A latitude/longitude pair in decimal degrees."""

    latitude: float = Field(ge=-90, le=90, examples=[33.4484])
    longitude: float = Field(ge=-180, le=180, examples=[-112.074])


class RoutingRequest(StrictSchema):
    """Optional temperature-aware routing configuration."""

    enabled: bool = False
    destination: Coordinate | None = None

    @model_validator(mode="after")
    def validate_destination(self) -> Self:
        """Require a destination only when routing is enabled."""
        if self.enabled and self.destination is None:
            raise ValueError("destination is required when routing.enabled=true")
        if not self.enabled and self.destination is not None:
            raise ValueError("destination must be omitted when routing.enabled=false")
        return self


class NotificationRequest(StrictSchema):
    """Notification preference for an assessment."""

    channel: NotificationChannel = NotificationChannel.NONE

    @model_validator(mode="after")
    def validate_supported_channel(self) -> Self:
        if self.channel not in {NotificationChannel.NONE, NotificationChannel.SLACK}:
            raise ValueError("only none and slack notification channels are supported")
        return self


class AssessmentRequest(StrictSchema):
    """Validated request used to create a heat-risk assessment."""

    location: Coordinate
    scheduled_at: AwareDatetime
    activity_type: ActivityType
    duration_minutes: int = Field(ge=1, le=1440)
    reference_temperature_c: float | None = Field(default=None, ge=-100, le=100)
    routing: RoutingRequest = Field(default_factory=RoutingRequest)
    notification: NotificationRequest = Field(default_factory=NotificationRequest)

    @model_validator(mode="after")
    def validate_route_coordinates(self) -> Self:
        """Reject a route whose destination is the same as its origin."""
        destination = self.routing.destination
        if self.routing.enabled and destination == self.location:
            raise ValueError("routing destination must differ from location")
        return self


class AssessmentCreateResponse(StrictSchema):
    """Response returned after creating or reusing an assessment job."""

    job_id: UUID
    status: JobStatus
    created: bool


class AssessmentResponse(StrictSchema):
    """Current public representation of an assessment job."""

    job_id: UUID
    status: JobStatus
    risk_level: RiskLevel | None = None
    risk_result: dict[str, object] | None = None
    summary: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    created_at: AwareDatetime
    updated_at: AwareDatetime
    completed_at: AwareDatetime | None = None


class AssessmentListResponse(StrictSchema):
    """Paginated collection returned to trusted workflow pollers."""

    items: list[AssessmentResponse]
    limit: int
    offset: int


class AssessmentPollResponse(StrictSchema):
    """Result of reading one existing asynchronous route activity."""

    job_id: UUID
    status: JobStatus
    tool_run_id: UUID
    activity_id: str
    activity_status: RouteActivityStatus
    error_code: str | None = None
    error_message: str | None = None


class NotificationDeliveryResponse(StrictSchema):
    job_id: UUID
    job_status: JobStatus
    notification_id: UUID
    notification_status: str
    attempt_count: int
    provider_message_id: str | None = None
    message: str
