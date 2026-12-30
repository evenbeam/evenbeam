"""What a version must show before it goes live."""

from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from evenbeam.db.tables import AgentRow, AgentVersionRow


class ReleaseEvidence(Protocol):
    async def missing(
        self, session: AsyncSession, agent: AgentRow, version: AgentVersionRow
    ) -> str | None:
        """Why the version may not go live now. None: it has a valid PASS."""
