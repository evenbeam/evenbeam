"""Tokens and limits of each model

Revision ID: 0029
Revises: 0028
Create Date: 2027-01-01
"""

import sqlalchemy as sa
from alembic import op

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "token_holds",
        sa.Column("model", sa.String(200), nullable=False, server_default=""),
    )
    op.create_table(
        "model_usage",
        sa.Column("day", sa.Date, primary_key=True),
        sa.Column("hour", sa.Integer, primary_key=True, autoincrement=False),
        sa.Column("model", sa.String(200), primary_key=True),
        sa.Column(
            "project_id",
            sa.Integer,
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("user_id", sa.Integer, primary_key=True, autoincrement=False),
        sa.Column("requests", sa.Integer, nullable=False),
        sa.Column("tokens", sa.Integer, nullable=False),
    )
    op.create_table(
        "model_limits",
        sa.Column("model", sa.String(200), primary_key=True),
        sa.Column("tokens_per_person", sa.Integer),
        sa.Column("tokens_for_all", sa.Integer),
        sa.Column("instead", sa.String(200)),
        sa.Column("people", sa.JSON, nullable=False),
        sa.Column("projects", sa.JSON, nullable=False),
        sa.Column(
            "updated_by", sa.Integer, sa.ForeignKey("users.id", ondelete="SET NULL")
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("model_limits")
    op.drop_table("model_usage")
    op.drop_column("token_holds", "model")
