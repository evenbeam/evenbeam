"""Which agent versions have a prompt, and how they did at their gate."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from evenbeam.agents import RegistryService, Stage
from evenbeam.assets.own_data import OwnData
from evenbeam.db.tables import (
    AgentRow,
    AgentVersionRow,
    GateRunRow,
    ProjectRow,
    PromptRow,
    PromptVersionRow,
)
from evenbeam.prompt_library import PromptLibrary

from .models import PromptUse


class PromptUses:
    """The uses by project, prompt name and text. Two queries for any number
    of prompts."""

    def __init__(self) -> None:
        self._found: dict[tuple[int, str], list[tuple[str, PromptUse]]] = {}

    @classmethod
    async def load(cls, session: AsyncSession, project_ids: list[int]) -> "PromptUses":
        uses = cls()
        rows = (
            (
                await session.execute(
                    select(ProjectRow, AgentRow.slug, AgentVersionRow)
                    .join(AgentRow, AgentRow.project_id == ProjectRow.id)
                    .join(AgentVersionRow, AgentVersionRow.agent_id == AgentRow.id)
                    .where(ProjectRow.id.in_(project_ids))
                    .order_by(
                        AgentVersionRow.created_at.desc(), AgentVersionRow.id.desc()
                    )
                )
            )
            .tuples()
            .all()
        )
        verdicts = await cls._verdicts(session, project_ids)
        for project, agent, version in rows:
            use = PromptUse(
                ref=RegistryService.ref(project.slug, agent, version.number),
                stage=Stage(version.stage),
                verdict=verdicts.get(version.id),
            )
            prompt = version.spec.get("prompt") or {}
            uses._add(project.id, prompt.get("name", ""), prompt, use)
            for step in version.spec.get("steps") or []:
                if step.get("kind") == "model":
                    uses._add(project.id, f"{agent}.{step['name']}", step, use)
        return uses

    def _add(self, project_id: int, name: str, text: dict, use: PromptUse) -> None:
        content_hash = PromptLibrary.content_hash(
            text.get("system") or "", text.get("template") or ""
        )
        key = (project_id, name.strip()[: PromptLibrary.NAME_LENGTH].lower())
        self._found.setdefault(key, []).append((content_hash, use))

    @staticmethod
    async def _verdicts(
        session: AsyncSession, project_ids: list[int]
    ) -> dict[int, str]:
        """Agent version id -> the verdict of its last gate that ended."""
        rows = await session.execute(
            select(GateRunRow.agent_version_id, GateRunRow.verdict)
            .join(AgentVersionRow, AgentVersionRow.id == GateRunRow.agent_version_id)
            .join(AgentRow, AgentRow.id == AgentVersionRow.agent_id)
            .where(
                AgentRow.project_id.in_(project_ids),
                GateRunRow.verdict.is_not(None),
                GateRunRow.verdict != "STOPPED",
                OwnData.of_gate(),
            )
            .order_by(GateRunRow.created_at, GateRunRow.id)
        )
        return dict(rows.tuples().all())

    def of(
        self, prompt: PromptRow, version: PromptVersionRow | None = None
    ) -> list[PromptUse]:
        """The uses of one text; without a version, of every text."""
        found = self._found.get((prompt.project_id, prompt.name.lower()), [])
        return [
            use
            for content_hash, use in found
            if version is None or content_hash == version.content_hash
        ]
