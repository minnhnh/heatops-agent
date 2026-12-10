"""Allow only one active route read per assessment.

Revision ID: 0005_active_route_poll
Revises: 0004_notification_job_uniqueness
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_active_route_poll"
down_revision: str | None = "0004_notification_job_uniqueness"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ACTIVE_POLL = sa.text("tool_name = 'temperature_routing_read' AND status = 'running'")


def upgrade() -> None:
    op.create_index(
        "uq_tool_runs_active_route_poll",
        "tool_runs",
        ["job_id"],
        unique=True,
        postgresql_where=ACTIVE_POLL,
        sqlite_where=ACTIVE_POLL,
    )


def downgrade() -> None:
    op.drop_index("uq_tool_runs_active_route_poll", table_name="tool_runs")
