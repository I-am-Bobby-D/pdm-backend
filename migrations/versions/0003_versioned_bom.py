"""Store assembly children against specific assembly and child versions."""

from alembic import context, op
import sqlalchemy as sa


revision = "0003_versioned_bom"
down_revision = "0002_organization"
branch_labels = None
depends_on = None


def require_empty_bom():
    if context.is_offline_mode():
        raise RuntimeError("The versioned BOM migration requires an online database.")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM bomlink)")):
        raise RuntimeError("The versioned BOM migration requires an empty bomlink table.")


def upgrade():
    require_empty_bom()
    op.drop_table("bomlink")
    op.create_table(
        "bomlink",
        sa.Column("parent", sa.String(), primary_key=True),
        sa.Column("parent_version", sa.Integer(), primary_key=True),
        sa.Column("child", sa.String(), primary_key=True),
        sa.Column("child_version", sa.Integer(), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["parent", "parent_version"], ["version.part_number", "version.number"],
            name="fk_bomlink_parent_version",
        ),
        sa.ForeignKeyConstraint(
            ["child", "child_version"], ["version.part_number", "version.number"],
            name="fk_bomlink_child_version",
        ),
        sa.CheckConstraint("quantity > 0", name="ck_bomlink_positive_quantity"),
        sa.CheckConstraint("parent <> child", name="ck_bomlink_distinct_parts"),
    )
    op.create_index("ix_bomlink_child", "bomlink", ["child"])


def downgrade():
    require_empty_bom()
    op.drop_table("bomlink")
    op.create_table(
        "bomlink",
        sa.Column("parent", sa.String(), sa.ForeignKey("part.number"), primary_key=True),
        sa.Column("child", sa.String(), sa.ForeignKey("part.number"), primary_key=True),
        sa.Column("quantity", sa.Integer(), nullable=False),
    )
