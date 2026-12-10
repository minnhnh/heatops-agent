"""Add idempotent operation keys to tool runs.

Revision ID: 0002_tool_run_operation_key
Revises: 0001_initial_schema
Create Date: 2026-12-07
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_tool_run_operation_key"
down_revision: str | None = "0001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add a nullable key whose non-null values are unique per job."""
    op.add_column(
        "tool_runs",
        sa.Column("operation_key", sa.String(length=100), nullable=True),
    )
    op.create_index(
        "uq_tool_runs_job_id_operation_key",
        "tool_runs",
        ["job_id", "operation_key"],
        unique=True,
    )


def downgrade() -> None:
    """Remove tool-run operation idempotency."""
    op.drop_index("uq_tool_runs_job_id_operation_key", table_name="tool_runs")
    op.drop_column("tool_runs", "operation_key")
