"""Deletes one thing with everything that belongs only to it."""

from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from evenbeam.archive import RenameService
from evenbeam.assets import AssetKind
from evenbeam.db.tables import (
    AgentRow,
    AgentVersionRow,
    AssetRow,
    AssetVersionRow,
    CheckServiceRow,
    GateRunRow,
    NoteRow,
    OwnSuiteRow,
    ProjectRow,
    PromptRow,
    RunRow,
    TraceImportRow,
    WorkflowRow,
)

Thing = (
    AgentRow
    | AssetRow
    | PromptRow
    | WorkflowRow
    | OwnSuiteRow
    | CheckServiceRow
    | TraceImportRow
)


class Removal:
    """The caller commits. The database deletes the versions, the candidate
    rows and the gates with their owner; comments and runs name it by text
    or by a link that only empties, so they are deleted here."""

    CONTENT = (
        AgentRow,
        AssetRow,
        PromptRow,
        WorkflowRow,
        OwnSuiteRow,
        CheckServiceRow,
        TraceImportRow,
    )

    @classmethod
    async def thing(cls, session: AsyncSession, row: Thing) -> None:
        if isinstance(row, AgentRow):
            await cls._agent(session, row)
        if isinstance(row, AssetRow):
            await cls._asset(session, row)
        await session.delete(row)
        await session.flush()

    @classmethod
    async def project(cls, session: AsyncSession, project: ProjectRow) -> None:
        """A project with everything in it."""
        for table in cls.CONTENT:
            rows = await session.scalars(
                select(table).where(table.project_id == project.id)
            )
            for row in rows:
                await cls.thing(session, row)
        await session.execute(delete(RunRow).where(RunRow.project_id == project.id))
        await session.delete(project)
        await session.flush()

    @staticmethod
    async def users_of(session: AsyncSession, row: Thing) -> list[str]:
        """Who still reads a document by its name."""
        if isinstance(row, AssetRow) and row.kind == AssetKind.CORPUS.value:
            return await RenameService.readers(session, row, only_open=True)
        return []

    @staticmethod
    async def _agent(session: AsyncSession, agent: AgentRow) -> None:
        gates = (
            (
                await session.execute(
                    select(GateRunRow.id, GateRunRow.run_id)
                    .join(
                        AgentVersionRow,
                        AgentVersionRow.id == GateRunRow.agent_version_id,
                    )
                    .where(AgentVersionRow.agent_id == agent.id)
                )
            )
            .tuples()
            .all()
        )
        await session.execute(
            delete(NoteRow).where(
                NoteRow.project_id == agent.project_id,
                or_(
                    NoteRow.target.in_([agent.slug, *(str(one) for one, _ in gates)])
                    & NoteRow.target_kind.in_(["agent", "gate"]),
                    NoteRow.target.startswith(f"{agent.slug}@", autoescape=True)
                    & (NoteRow.target_kind == "version"),
                ),
            )
        )
        runs = [run for _, run in gates if run]
        await session.execute(delete(RunRow).where(RunRow.id.in_(runs)))

    @staticmethod
    async def _asset(session: AsyncSession, asset: AssetRow) -> None:
        versions = await session.scalars(
            select(AssetVersionRow.id).where(AssetVersionRow.asset_id == asset.id)
        )
        await session.execute(
            delete(NoteRow).where(
                NoteRow.target_kind == "dataset_version",
                NoteRow.target.in_([str(version) for version in versions]),
            )
        )
        # The version in use points at the asset and back: open the circle.
        asset.official_version_id = None
        await session.flush()
