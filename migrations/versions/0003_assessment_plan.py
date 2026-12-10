"""Persist validated planner decisions.

Revision ID: 0003_assessment_plan
Revises: 0002_tool_run_operation_key
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003_assessment_plan"
down_revision: str | None = "0002_tool_run_operation_key"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    json_type = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
    op.add_column("assessment_jobs", sa.Column("plan_result", json_type, nullable=True))


def downgrade() -> None:
    op.drop_column("assessment_jobs", "plan_result")
