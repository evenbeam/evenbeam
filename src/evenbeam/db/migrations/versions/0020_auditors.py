"""People who read every team project of the company and change nothing

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-29
"""

import sqlalchemy as sa
from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


# Alembic calls the module-level upgrade() and downgrade() of each revision.
def upgrade() -> None:
    with op.batch_alter_table("users") as table:
        table.add_column(
            sa.Column(
                "is_auditor", sa.Boolean(), nullable=False, server_default=sa.false()
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("users") as table:
        table.drop_column("is_auditor")
