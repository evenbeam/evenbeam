"""Counts of the live address: time and result, no text

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-29
"""

import sqlalchemy as sa
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


# Alembic calls the module-level upgrade() and downgrade() of each revision.
def upgrade() -> None:
    op.create_table(
        "live_calls",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "agent_version_id",
            sa.Integer(),
            sa.ForeignKey("agent_versions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("latency_s", sa.Float(), nullable=False),
        sa.Column("answered", sa.Boolean(), nullable=False),
    )
    op.create_index("ix_live_calls_at", "live_calls", ["at"])
    op.create_index(
        "ix_live_calls_agent_version_id", "live_calls", ["agent_version_id"]
    )


def downgrade() -> None:
    op.drop_table("live_calls")
