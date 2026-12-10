"""Keep one notification delivery record per assessment.

Revision ID: 0004_notification_job_uniqueness
Revises: 0003_assessment_plan
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0004_notification_job_uniqueness"
down_revision: str | None = "0003_assessment_plan"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index("uq_notifications_job_id", "notifications", ["job_id"], unique=True)


def downgrade() -> None:
    op.drop_index("uq_notifications_job_id", table_name="notifications")
