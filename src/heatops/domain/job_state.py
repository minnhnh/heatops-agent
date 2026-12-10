from collections.abc import Mapping
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Final, Protocol, TypeVar

from heatops.schemas.assessments import JobStatus

TERMINAL_JOB_STATUSES: Final[frozenset[JobStatus]] = frozenset(
    {JobStatus.COMPLETED, JobStatus.FAILED}
)

_LEGAL_TRANSITIONS: dict[JobStatus, frozenset[JobStatus]] = {
    JobStatus.QUEUED: frozenset({JobStatus.PLANNING, JobStatus.FAILED}),
    JobStatus.PLANNING: frozenset({JobStatus.EXECUTING, JobStatus.FAILED}),
    JobStatus.EXECUTING: frozenset(
        {JobStatus.WAITING_EXTERNAL, JobStatus.EVALUATING, JobStatus.FAILED}
    ),
    JobStatus.WAITING_EXTERNAL: frozenset({JobStatus.EVALUATING, JobStatus.FAILED}),
    JobStatus.EVALUATING: frozenset({JobStatus.SUMMARIZING, JobStatus.FAILED}),
    JobStatus.SUMMARIZING: frozenset({JobStatus.NOTIFYING, JobStatus.COMPLETED, JobStatus.FAILED}),
    JobStatus.NOTIFYING: frozenset({JobStatus.COMPLETED, JobStatus.FAILED}),
    JobStatus.COMPLETED: frozenset(),
    JobStatus.FAILED: frozenset(),
}

LEGAL_JOB_TRANSITIONS: Final[Mapping[JobStatus, frozenset[JobStatus]]] = MappingProxyType(
    _LEGAL_TRANSITIONS
)


class TransitionableJob(Protocol):
    """Minimum mutable job state required by the state machine."""

    status: JobStatus
    completed_at: datetime | None


JobType = TypeVar("JobType", bound=TransitionableJob)


class InvalidJobTransitionError(ValueError):
    """Raised when a job cannot move between the requested states."""

    def __init__(self, current: JobStatus, target: JobStatus) -> None:
        self.current = current
        self.target = target
        super().__init__(f"job cannot transition from {current.value} to {target.value}")


class JobStateMachine:
    """Single authority for mutating an existing job's lifecycle state."""

    @staticmethod
    def can_transition(current: JobStatus, target: JobStatus) -> bool:
        """Return whether the state graph permits a transition."""
        return target in LEGAL_JOB_TRANSITIONS[current]

    @classmethod
    def transition(
        cls,
        job: JobType,
        target: JobStatus,
        *,
        occurred_at: datetime | None = None,
    ) -> JobType:
        """Validate and apply a state transition to a mutable job object."""
        current = job.status
        if not cls.can_transition(current, target):
            raise InvalidJobTransitionError(current, target)

        job.status = target
        if target in TERMINAL_JOB_STATUSES:
            job.completed_at = occurred_at or datetime.now(UTC)
        return job
