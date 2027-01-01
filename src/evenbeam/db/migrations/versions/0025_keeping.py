"""Old data is deleted, but not in the first 30 days after the update

Revision ID: 0025
Revises: 0024
Create Date: 2027-01-01
"""

from datetime import UTC, datetime, timedelta

import sqlalchemy as sa
from alembic import op

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None

SETTINGS = sa.table(
    "app_settings",
    sa.column("name", sa.String),
    sa.column("value", sa.JSON),
    sa.column("updated_at", sa.DateTime(timezone=True)),
)


def upgrade() -> None:
    now = datetime.now(UTC)
    starts = (now + timedelta(days=30)).isoformat()
    op.bulk_insert(
        SETTINGS,
        [{"name": "keeping", "value": {"starts_at": starts}, "updated_at": now}],
    )


def downgrade() -> None:
    op.execute(SETTINGS.delete().where(SETTINGS.c.name == "keeping"))
