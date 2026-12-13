"""add api_tokens mode and revoked_by

Revision ID: o8p9q0r1s2t3
Revises: n7o8p9q0r1s2
Create Date: 2026-12-13 08:00:00.000000

"""

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "o8p9q0r1s2t3"
down_revision = "n7o8p9q0r1s2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # batch_alter_table: a table rebuild on SQLite, plain ADD COLUMN on
    # PostgreSQL — same rule as the earlier SQLite-breaking migrations.
    with op.batch_alter_table("api_tokens") as batch_op:
        batch_op.add_column(
            sa.Column("mode", sa.String(length=20), server_default="admin", nullable=False)
        )
        batch_op.add_column(sa.Column("revoked_by", sa.String(length=100), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("api_tokens") as batch_op:
        batch_op.drop_column("revoked_by")
        batch_op.drop_column("mode")
