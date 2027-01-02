"""A name for people on an agent version

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-29
"""

import sqlalchemy as sa
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


# Alembic calls the module-level upgrade() and downgrade() of each revision.
def upgrade() -> None:
    with op.batch_alter_table("agent_versions") as table:
        table.add_column(
            sa.Column("label", sa.String(100), nullable=False, server_default="")
        )


def downgrade() -> None:
    with op.batch_alter_table("agent_versions") as table:
        table.drop_column("label")
