"""Gives the prompt of a new agent version its number."""

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from evenbeam.db.tables import AgentRow, AgentVersionRow, PromptRow, PromptVersionRow

from .models import PromptSpec


class PromptNumbers:
    """The same text keeps its number, a new text gets the next free one.

    A number belongs to the name of the prompt: the agent's versions and the
    saved prompts of the project count together, so one number never names two
    texts.
    """

    def __init__(self, session: AsyncSession, agent: AgentRow) -> None:
        self._session = session
        self._agent = agent

    async def next(self, prompt: PromptSpec) -> int:
        texts = await self._of_agent(prompt.name) + await self._saved(prompt.name)
        same = [
            number
            for number, system, template in texts
            if (system, template) == (prompt.system, prompt.template)
        ]
        if same:
            return min(same)
        return max((number for number, _, _ in texts), default=0) + 1

    async def _of_agent(self, name: str) -> list[tuple[int, str, str]]:
        specs = await self._session.scalars(
            select(AgentVersionRow.spec).where(
                AgentVersionRow.agent_id == self._agent.id
            )
        )
        prompts = [PromptSpec.model_validate(spec["prompt"]) for spec in specs]
        # A version from a client may have a name instead of a number.
        return [
            (int(prompt.version), prompt.system, prompt.template)
            for prompt in prompts
            if prompt.name == name and prompt.version.isdecimal()
        ]

    async def _saved(self, name: str) -> list[tuple[int, str, str]]:
        rows = await self._session.execute(
            select(
                PromptVersionRow.number,
                PromptVersionRow.system,
                PromptVersionRow.template,
            )
            .join(PromptRow, PromptRow.id == PromptVersionRow.prompt_id)
            .where(
                PromptRow.project_id == self._agent.project_id,
                func.lower(PromptRow.name) == name.lower(),
            )
        )
        return [(row.number, row.system, row.template) for row in rows]
