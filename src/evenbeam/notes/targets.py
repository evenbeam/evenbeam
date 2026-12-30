"""Does the thing exist that a note is about?"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from evenbeam.db.tables import (
    AgentRow,
    AgentVersionRow,
    AssetRow,
    AssetVersionRow,
    GateRunRow,
    OwnSuiteRow,
)
from evenbeam.errors import NotFoundError

from .models import NoteTarget


class NoteTargets:
    """A note on a thing that is not in the project would never be read."""

    @classmethod
    async def check(
        cls, session: AsyncSession, project_id: int, kind: NoteTarget, target: str
    ) -> None:
        if not await cls._exists(session, project_id, kind, target):
            name = kind.value.replace("_", " ")
            raise NotFoundError(f"the project has no {name} '{target}'")

    @classmethod
    async def _exists(
        cls, session: AsyncSession, project_id: int, kind: NoteTarget, target: str
    ) -> bool:
        if kind is NoteTarget.AGENT:
            query = select(AgentRow.id).where(
                AgentRow.project_id == project_id, AgentRow.slug == target
            )
        elif kind is NoteTarget.SUITE:
            query = select(OwnSuiteRow.id).where(
                OwnSuiteRow.project_id == project_id, OwnSuiteRow.name == target
            )
        elif kind is NoteTarget.VERSION:
            agent, _, number = target.partition("@")
            if (version := cls._number(number.removeprefix("v"))) is None:
                return False
            query = (
                select(AgentVersionRow.id)
                .join(AgentRow, AgentRow.id == AgentVersionRow.agent_id)
                .where(
                    AgentRow.project_id == project_id,
                    AgentRow.slug == agent,
                    AgentVersionRow.number == version,
                )
            )
        else:
            if (row_id := cls._number(target)) is None:
                return False
            if kind is NoteTarget.GATE:
                query = (
                    select(GateRunRow.id)
                    .join(
                        AgentVersionRow,
                        AgentVersionRow.id == GateRunRow.agent_version_id,
                    )
                    .join(AgentRow, AgentRow.id == AgentVersionRow.agent_id)
                    .where(AgentRow.project_id == project_id, GateRunRow.id == row_id)
                )
            else:
                query = (
                    select(AssetVersionRow.id)
                    .join(AssetRow, AssetRow.id == AssetVersionRow.asset_id)
                    .where(
                        AssetRow.project_id == project_id, AssetVersionRow.id == row_id
                    )
                )
        return await session.scalar(query) is not None

    @staticmethod
    def _number(text: str) -> int | None:
        """A database id; None: not a number, or larger than any id."""
        if not (text.isascii() and text.isdecimal()) or len(text) > 9:
            return None
        return int(text)
