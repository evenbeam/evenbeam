"""Answers to notes and people that a note names

Revision ID: 0030
Revises: 0029
Create Date: 2027-01-01
"""

import sqlalchemy as sa
from alembic import op

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("notes") as batch:
        batch.add_column(sa.Column("answers_id", sa.Integer))
        batch.create_foreign_key(
            "fk_notes_answers_id_notes",
            "notes",
            ["answers_id"],
            ["id"],
            ondelete="CASCADE",
        )
        batch.create_index("ix_notes_answers_id", ["answers_id"])
    op.create_table(
        "note_mentions",
        sa.Column(
            "note_id",
            sa.Integer,
            sa.ForeignKey("notes.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "user_id",
            sa.Integer,
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("seen_at", sa.DateTime(timezone=True)),
    )


def downgrade() -> None:
    op.drop_table("note_mentions")
    with op.batch_alter_table("notes") as batch:
        batch.drop_index("ix_notes_answers_id")
        batch.drop_constraint("fk_notes_answers_id_notes", type_="foreignkey")
        batch.drop_column("answers_id")
