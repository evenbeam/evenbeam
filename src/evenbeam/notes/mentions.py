"""People that a note names with ``@username``."""

import re
from datetime import UTC, datetime
from typing import ClassVar

from sqlalchemy import and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from evenbeam.auth import Role
from evenbeam.db.tables import (
    MembershipRow,
    NoteMentionRow,
    NoteRow,
    ProjectMemberRow,
    ProjectRow,
    UserRow,
)


class NoteMentions:
    # Not the part of an email address after its @.
    NAME: ClassVar[re.Pattern[str]] = re.compile(r"(?<![\w.@-])@([\w][\w.-]{0,63})")

    @classmethod
    def names(cls, body: str) -> set[str]:
        """A dot or a hyphen at the end belongs to the sentence."""
        return {name.rstrip(".-") for name in cls.NAME.findall(body)}

    @classmethod
    async def write(
        cls, session: AsyncSession, note: NoteRow, project: ProjectRow
    ) -> None:
        """Name only people who read the project. Another name stays plain
        text, so nobody learns from it which users exist."""
        known = set(
            await session.scalars(
                select(NoteMentionRow.user_id).where(NoteMentionRow.note_id == note.id)
            )
        )
        names = cls.names(note.body)
        if not names:
            return
        readers = await session.scalars(
            select(UserRow.id)
            .outerjoin(
                MembershipRow,
                and_(
                    MembershipRow.user_id == UserRow.id,
                    MembershipRow.team_id == project.team_id,
                ),
            )
            .outerjoin(
                ProjectMemberRow,
                and_(
                    ProjectMemberRow.user_id == UserRow.id,
                    ProjectMemberRow.project_id == project.id,
                ),
            )
            .where(
                UserRow.username.in_(names),
                UserRow.is_active.is_(True),
                or_(
                    UserRow.id == project.owner_user_id,
                    MembershipRow.role == Role.LEAD.value,
                    ProjectMemberRow.id.is_not(None),
                ),
            )
        )
        for user_id in set(readers) - known - {note.author_id}:
            session.add(NoteMentionRow(note_id=note.id, user_id=user_id))
        await session.flush()

    @staticmethod
    async def of(session: AsyncSession, note_id: int) -> list[str]:
        return list(
            await session.scalars(
                select(UserRow.username)
                .join(NoteMentionRow, NoteMentionRow.user_id == UserRow.id)
                .where(NoteMentionRow.note_id == note_id)
                .order_by(UserRow.username)
            )
        )

    @staticmethod
    async def seen(session: AsyncSession, first_id: int, user_id: int | None) -> None:
        """The person read the whole talk, or answered in it."""
        talk = select(NoteRow.id).where(
            or_(NoteRow.id == first_id, NoteRow.answers_id == first_id)
        )
        await session.execute(
            update(NoteMentionRow)
            .where(
                NoteMentionRow.note_id.in_(talk),
                NoteMentionRow.user_id == user_id,
                NoteMentionRow.seen_at.is_(None),
            )
            .values(seen_at=datetime.now(UTC))
        )
