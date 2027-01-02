"""Who may change the gate and the archive of an agent."""

from typing import ClassVar

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from evenbeam.auth import Principal
from evenbeam.db.tables import AgentRow, AgentVersionRow, ProjectRow
from evenbeam.errors import ForbiddenError
from evenbeam.projects import ProjectScope

from .models import Stage


class AgentPreparation:
    """An engineer prepares an agent alone: its questions, its limits, its
    archive. When a version is live, only a lead changes them, because the
    gate protects the users of that version."""

    PREPARE: ClassVar[str] = "agent.prepare"
    CHANGE: ClassVar[str] = "agent.update"

    def __init__(self, scope: ProjectScope) -> None:
        self._scope = scope

    async def check(
        self,
        session: AsyncSession,
        principal: Principal,
        project: ProjectRow,
        agent: AgentRow,
    ) -> None:
        await self._scope.check(session, principal, project, self.PREPARE, write=True)
        team = await ProjectScope.team_of(session, project)
        if self._scope.allows(principal, project, team, self.CHANGE):
            return
        live = await session.scalar(
            select(AgentVersionRow.number).where(
                AgentVersionRow.agent_id == agent.id,
                AgentVersionRow.stage == Stage.PRODUCTION.value,
            )
        )
        if live is not None:
            raise ForbiddenError(
                f"v{live} of '{agent.slug}' is live, so only a lead changes this"
            )
