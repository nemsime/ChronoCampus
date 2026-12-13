"""Reserve exam date ranges within an academic term."""

import sqlalchemy as sa

from alembic import op

revision = "0014_academic_calendar"
down_revision = "0013_grouping_settings"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "ExamWeek",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("term_id", sa.Integer(), sa.ForeignKey("AcademicTerm.id"), nullable=False),
        sa.Column("starts_on", sa.Date(), nullable=False),
        sa.Column("ends_on", sa.Date(), nullable=False),
        sa.CheckConstraint("ends_on >= starts_on", name="ck_exam_week_dates"),
        sa.UniqueConstraint("term_id", "starts_on", name="uq_exam_week_start"),
    )


def downgrade():
    op.drop_table("ExamWeek")
