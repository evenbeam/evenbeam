"""One live version for each agent

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-29
"""

import sqlalchemy as sa
from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None

INDEX = "uq_agent_versions_live"
LIVE = sa.text("stage = 'production'")


# Alembic calls the module-level upgrade() and downgrade() of each revision.
def upgrade() -> None:
    # Two people could make two versions live at the same time: the newest
    # version of the agent stays live.
    op.execute(
        "UPDATE agent_versions SET stage = 'retired' WHERE stage = 'production'"
        " AND EXISTS (SELECT 1 FROM agent_versions AS newer"
        " WHERE newer.agent_id = agent_versions.agent_id"
        " AND newer.stage = 'production' AND newer.number > agent_versions.number)"
    )
    op.create_index(
        INDEX,
        "agent_versions",
        ["agent_id"],
        unique=True,
        postgresql_where=LIVE,
        sqlite_where=LIVE,
    )


def downgrade() -> None:
    op.drop_index(INDEX, table_name="agent_versions")
