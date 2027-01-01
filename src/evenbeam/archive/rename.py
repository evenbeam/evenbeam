"""Give a dataset or a corpus a new name. Its versions stay as they are."""

from typing import Any

import yaml
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from evenbeam.assets import AssetKind
from evenbeam.audit import AuditLog
from evenbeam.auth import AccessPolicy, Principal
from evenbeam.db import Database
from evenbeam.db.tables import (
    AgentRow,
    AgentVersionRow,
    AssetRow,
    WorkflowRow,
    WorkflowVersionRow,
)
from evenbeam.errors import ConflictError

from .models import DescribedKind, DescriptionChange, NameChange, Named
from .service import ArchiveService


class RenameService:
    """An agent can read a dataset by its name: its gate settings follow the
    new name. A version of an agent never changes, so a corpus that a version
    names keeps its name."""

    def __init__(
        self, database: Database, policy: AccessPolicy, archive: ArchiveService
    ) -> None:
        self._database = database
        self._policy = policy
        self._archive = archive

    async def change(self, principal: Principal, body: NameChange) -> Named:
        """Audit: asset.rename, with the name before and after."""
        target = DescriptionChange(
            kind=DescribedKind.ASSET, key=body.key, description=""
        )
        try:
            async with self._database.session() as session, session.begin():
                asset, project = await self._archive.open(session, principal, target)
                before = asset.name
                if before != body.name:
                    await self._follow(session, asset, body.name)
                    asset.name = body.name
                    AuditLog.add(
                        session,
                        principal.user_id,
                        "asset.rename",
                        f"asset:{project.slug}/{body.name}",
                        detail={"before": before, "after": body.name},
                        project_id=project.id,
                    )
        except IntegrityError:
            raise ConflictError(f"the name '{body.name}' is in use") from None
        return Named(key=body.key, name=body.name)

    async def _follow(self, session: AsyncSession, asset: AssetRow, name: str) -> None:
        if asset.kind == AssetKind.CORPUS.value:
            users = await self.readers(session, asset)
            if users:
                raise ConflictError(
                    f"{', '.join(users)} reads '{asset.name}' by its name"
                )
            return
        agents = await session.scalars(
            select(AgentRow).where(AgentRow.project_id == asset.project_id)
        )
        for agent in agents:
            if (agent.gate_settings or {}).get("dataset") == asset.name:
                agent.gate_settings = {**agent.gate_settings, "dataset": name}

    @classmethod
    async def readers(
        cls, session: AsyncSession, asset: AssetRow, only_open: bool = False
    ) -> list[str]:
        """The agents and the saved workflows that name the corpus;
        ``only_open``: without the archived ones."""
        open_agent = [AgentRow.archived_at.is_(None)] if only_open else []
        open_flow = [WorkflowRow.archived_at.is_(None)] if only_open else []
        versions = await session.execute(
            select(AgentRow.slug, AgentVersionRow.spec)
            .join(AgentRow, AgentRow.id == AgentVersionRow.agent_id)
            .where(AgentRow.project_id == asset.project_id, *open_agent)
        )
        workflows = await session.execute(
            select(WorkflowRow.name, WorkflowVersionRow.yaml)
            .join(WorkflowRow, WorkflowRow.id == WorkflowVersionRow.workflow_id)
            .where(WorkflowRow.project_id == asset.project_id, *open_flow)
        )
        found = [
            *versions.tuples(),
            *((flow, yaml.safe_load(text)) for flow, text in workflows.tuples()),
        ]
        return sorted({user for user, spec in found if cls._names(spec, asset.name)})

    @classmethod
    def _names(cls, value: Any, corpus: str) -> bool:
        if isinstance(value, dict):
            return value.get("corpus_ref") == corpus or any(
                cls._names(item, corpus) for item in value.values()
            )
        return isinstance(value, list) and any(
            cls._names(item, corpus) for item in value
        )
