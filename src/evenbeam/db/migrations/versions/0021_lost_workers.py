"""How many times a run lost its worker

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-29
"""

import sqlalchemy as sa
from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


# Alembic calls the module-level upgrade() and downgrade() of each revision.
def upgrade() -> None:
    with op.batch_alter_table("runs") as table:
        table.add_column(
            sa.Column("lost", sa.Integer(), nullable=False, server_default="0")
        )


def downgrade() -> None:
    with op.batch_alter_table("runs") as table:
        table.drop_column("lost")
