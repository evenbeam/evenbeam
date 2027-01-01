"""The second step of the sign-in, and when a session gave its password

Revision ID: 0026
Revises: 0025
Create Date: 2027-01-01
"""

import sqlalchemy as sa
from alembic import op

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("two_step", sa.JSON))
    op.add_column("sessions", sa.Column("confirmed_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("sessions", "confirmed_at")
    op.drop_column("users", "two_step")
