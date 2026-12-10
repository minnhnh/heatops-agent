from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
    CheckConstraint,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from heatops.db.base import Base, TimestampMixin, UTCDateTime
from heatops.schemas.assessments import JobStatus, NotificationChannel, RiskLevel

JSON_TYPE = JSON().with_variant(JSONB(), "postgresql")


def enum_values(enum_class: type[StrEnum]) -> list[str]:
    """Persist string enum values rather than Python member names."""
    return [member.value for member in enum_class]


class ToolRunStatus(StrEnum):
    """Lifecycle states for an individual provider tool execution."""

    PENDING = "pending"
    RUNNING = "running"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


class NotificationStatus(StrEnum):
    """Lifecycle states for one notification delivery."""

    PENDING = "pending"
    SENDING = "sending"
    SENT = "sent"
    FAILED = "failed"


class AssessmentJob(TimestampMixin, Base):
    """A user-requested heat-risk assessment and its current state."""

    __tablename__ = "assessment_jobs"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_assessment_jobs_idempotency_key"),
        Index("ix_assessment_jobs_status", "status"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False)
    request_payload: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, nullable=False)
    status: Mapped[JobStatus] = mapped_column(
        Enum(
            JobStatus,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
            length=32,
            name="job_status",
        ),
        default=JobStatus.QUEUED,
        nullable=False,
    )
    risk_level: Mapped[RiskLevel | None] = mapped_column(
        Enum(
            RiskLevel,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
            length=16,
            name="risk_level",
        ),
        nullable=True,
    )
    risk_result: Mapped[dict[str, Any] | None] = mapped_column(JSON_TYPE, nullable=True)
    plan_result: Mapped[dict[str, Any] | None] = mapped_column(JSON_TYPE, nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(100), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)

    tool_runs: Mapped[list[ToolRun]] = relationship(
        back_populates="job",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    notifications: Mapped[list[Notification]] = relationship(
        back_populates="job",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class ToolRun(TimestampMixin, Base):
    """One provider tool call, including asynchronous activity state."""

    __tablename__ = "tool_runs"
    __table_args__ = (
        CheckConstraint("attempt_count >= 0", name="attempt_count_non_negative"),
        CheckConstraint("latency_ms IS NULL OR latency_ms >= 0", name="latency_ms_non_negative"),
        Index("ix_tool_runs_job_id", "job_id"),
        Index("ix_tool_runs_activity_id", "activity_id"),
        Index("ix_tool_runs_status", "status"),
        Index(
            "uq_tool_runs_active_route_poll",
            "job_id",
            unique=True,
            postgresql_where=text("tool_name = 'temperature_routing_read' AND status = 'running'"),
            sqlite_where=text("tool_name = 'temperature_routing_read' AND status = 'running'"),
        ),
        Index(
            "uq_tool_runs_job_id_operation_key",
            "job_id",
            "operation_key",
            unique=True,
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    job_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("assessment_jobs.id", ondelete="CASCADE"),
        nullable=False,
    )
    tool_name: Mapped[str] = mapped_column(String(100), nullable=False)
    provider: Mapped[str] = mapped_column(String(50), nullable=False)
    operation_key: Mapped[str | None] = mapped_column(String(100), nullable=True)
    request_payload: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, nullable=False)
    response_payload: Mapped[dict[str, Any] | None] = mapped_column(JSON_TYPE, nullable=True)
    activity_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[ToolRunStatus] = mapped_column(
        Enum(
            ToolRunStatus,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
            length=16,
            name="tool_run_status",
        ),
        default=ToolRunStatus.PENDING,
        nullable=False,
    )
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)

    job: Mapped[AssessmentJob] = relationship(back_populates="tool_runs")


class Notification(TimestampMixin, Base):
    """One attempt to deliver an assessment notification."""

    __tablename__ = "notifications"
    __table_args__ = (
        CheckConstraint("attempt_count >= 0", name="attempt_count_non_negative"),
        Index("ix_notifications_job_id", "job_id"),
        Index("ix_notifications_status", "status"),
        Index("uq_notifications_job_id", "job_id", unique=True),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    job_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("assessment_jobs.id", ondelete="CASCADE"),
        nullable=False,
    )
    channel: Mapped[NotificationChannel] = mapped_column(
        Enum(
            NotificationChannel,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
            length=16,
            name="notification_channel",
        ),
        nullable=False,
    )
    destination: Mapped[str | None] = mapped_column(String(512), nullable=True)
    status: Mapped[NotificationStatus] = mapped_column(
        Enum(
            NotificationStatus,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
            length=16,
            name="notification_status",
        ),
        default=NotificationStatus.PENDING,
        nullable=False,
    )
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    provider_message_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)

    job: Mapped[AssessmentJob] = relationship(back_populates="notifications")
