"""Add admin-editable settings and allow roster rows awaiting manual grouping."""

import sqlalchemy as sa

from alembic import op

revision = "0013_grouping_settings"
down_revision = "0012_student_roster"
branch_labels = None
depends_on = None


def _set_nullable(nullable: bool) -> None:
    # SQL Server refuses ALTER COLUMN on a column referenced by a foreign key.
    inspector = sa.inspect(op.get_bind())
    for foreign in inspector.get_foreign_keys("StudentRoster"):
        if foreign["constrained_columns"] == ["small_group_id"] and foreign["name"]:
            op.drop_constraint(foreign["name"], "StudentRoster", type_="foreignkey")
    op.alter_column(
        "StudentRoster",
        "small_group_id",
        existing_type=sa.Integer(),
        nullable=nullable,
    )
    op.create_foreign_key(
        "fk_student_roster_small_group",
        "StudentRoster",
        "SmallGroup",
        ["small_group_id"],
        ["id"],
    )


def upgrade():
    op.create_table(
        "SystemSetting",
        sa.Column("key", sa.String(100), primary_key=True),
        sa.Column("value", sa.Unicode(4000), nullable=False),
        sa.Column("updated_by", sa.Integer(), sa.ForeignKey("User.id")),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    _set_nullable(True)


def downgrade():
    # Rows still awaiting a manual subgroup cannot satisfy NOT NULL again.
    op.execute("DELETE FROM StudentRoster WHERE small_group_id IS NULL")
    _set_nullable(False)
    op.drop_table("SystemSetting")
