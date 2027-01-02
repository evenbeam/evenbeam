"""The tour of the menus: shown one time to each new user

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-29
"""

import sqlalchemy as sa
from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


# Alembic calls the module-level upgrade() and downgrade() of each revision.
def upgrade() -> None:
    with op.batch_alter_table("users") as table:
        table.add_column(
            sa.Column("tour_seen_at", sa.DateTime(timezone=True), nullable=True)
        )
    # Who has an account knows the menus already.
    op.execute("UPDATE users SET tour_seen_at = CURRENT_TIMESTAMP")


def downgrade() -> None:
    with op.batch_alter_table("users") as table:
        table.drop_column("tour_seen_at")
