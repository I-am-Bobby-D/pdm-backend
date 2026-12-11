"""Baseline for the original PDM schema."""

from alembic import op
import sqlalchemy as sa

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "user",
        sa.Column("login", sa.String(), primary_key=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("role", sa.String(), nullable=False),
    )
    op.create_table(
        "counter",
        sa.Column("prefix", sa.String(), primary_key=True),
        sa.Column("next_value", sa.Integer(), nullable=False),
    )
    op.create_table(
        "part",
        sa.Column("number", sa.String(), primary_key=True),
        sa.Column("project", sa.String(), nullable=False),
        sa.Column("subassembly", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("description", sa.String(), nullable=False),
        sa.Column("created_by", sa.String(), sa.ForeignKey("user.login"), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "version",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("part_number", sa.String(), sa.ForeignKey("part.number"), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("native_sha256", sa.String(), nullable=False),
        sa.Column("step_sha256", sa.String(), nullable=True),
        sa.Column("comment", sa.String(), nullable=False),
        sa.Column("author", sa.String(), sa.ForeignKey("user.login"), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("part_number", "number"),
    )
    op.create_table(
        "lock",
        sa.Column("part_number", sa.String(), sa.ForeignKey("part.number"), primary_key=True),
        sa.Column("holder", sa.String(), sa.ForeignKey("user.login"), nullable=False),
        sa.Column("since", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "bomlink",
        sa.Column("parent", sa.String(), sa.ForeignKey("part.number"), primary_key=True),
        sa.Column("child", sa.String(), sa.ForeignKey("part.number"), primary_key=True),
        sa.Column("quantity", sa.Integer(), nullable=False),
    )


def downgrade():
    op.drop_table("bomlink")
    op.drop_table("lock")
    op.drop_table("version")
    op.drop_table("part")
    op.drop_table("counter")
    op.drop_table("user")
