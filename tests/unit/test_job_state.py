from dataclasses import dataclass
from datetime import UTC, datetime

import pytest

from heatops.domain.job_state import (
    LEGAL_JOB_TRANSITIONS,
    TERMINAL_JOB_STATUSES,
    InvalidJobTransitionError,
    JobStateMachine,
)
from heatops.schemas.assessments import JobStatus


@dataclass
class JobStub:
    """Minimal state machine target used without database infrastructure."""

    status: JobStatus
    completed_at: datetime | None = None


LEGAL_TRANSITION_CASES = [
    (current, target) for current, targets in LEGAL_JOB_TRANSITIONS.items() for target in targets
]


def test_transition_graph_covers_every_job_status() -> None:
    assert set(LEGAL_JOB_TRANSITIONS) == set(JobStatus)


@pytest.mark.parametrize(("current", "target"), LEGAL_TRANSITION_CASES)
def test_every_declared_legal_transition_succeeds(
    current: JobStatus,
    target: JobStatus,
) -> None:
    occurred_at = datetime(2027, 1, 15, 12, 0, tzinfo=UTC)
    job = JobStub(status=current)

    result = JobStateMachine.transition(job, target, occurred_at=occurred_at)

    assert result is job
    assert job.status is target
    if target in TERMINAL_JOB_STATUSES:
        assert job.completed_at == occurred_at
    else:
        assert job.completed_at is None


@pytest.mark.parametrize("terminal_status", TERMINAL_JOB_STATUSES)
@pytest.mark.parametrize("target", list(JobStatus))
def test_terminal_states_reject_every_transition(
    terminal_status: JobStatus,
    target: JobStatus,
) -> None:
    job = JobStub(status=terminal_status)

    with pytest.raises(InvalidJobTransitionError) as error:
        JobStateMachine.transition(job, target)

    assert error.value.current is terminal_status
    assert error.value.target is target
    assert job.status is terminal_status
    assert job.completed_at is None


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (JobStatus.QUEUED, JobStatus.COMPLETED),
        (JobStatus.PLANNING, JobStatus.EVALUATING),
        (JobStatus.WAITING_EXTERNAL, JobStatus.EXECUTING),
        (JobStatus.EVALUATING, JobStatus.WAITING_EXTERNAL),
        (JobStatus.NOTIFYING, JobStatus.SUMMARIZING),
        (JobStatus.QUEUED, JobStatus.QUEUED),
    ],
)
def test_important_illegal_transitions_are_rejected_without_mutation(
    current: JobStatus,
    target: JobStatus,
) -> None:
    job = JobStub(status=current)

    with pytest.raises(InvalidJobTransitionError):
        JobStateMachine.transition(job, target)

    assert job.status is current
    assert job.completed_at is None
