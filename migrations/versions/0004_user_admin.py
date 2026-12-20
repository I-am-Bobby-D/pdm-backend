"""Add a separate organization administrator flag to registered users."""

from alembic import op
import sqlalchemy as sa


revision = "0004_user_admin"
down_revision = "0003_versioned_bom"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("user", sa.Column("is_admin", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    op.drop_column("user", "is_admin")
