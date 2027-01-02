"""The rules of the fields of a dataset

Revision ID: 0028
Revises: 0027
Create Date: 2027-01-01
"""

import sqlalchemy as sa
from alembic import op

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("assets", sa.Column("field_rules", sa.JSON))


def downgrade() -> None:
    op.drop_column("assets", "field_rules")
