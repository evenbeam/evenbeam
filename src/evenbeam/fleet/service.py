"""The fleet: production and candidate versions with their latest gate."""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import ClassVar

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from evenbeam.agents import AgentType, RegistryService, Stage
from evenbeam.assets.own_data import OwnData
from evenbeam.auth import AccessPolicy, Principal
from evenbeam.db import Database
from evenbeam.db.tables import (
    AgentRow,
    AgentVersionRow,
    GateRunRow,
    ProjectRow,
    RevalidationNightRow,
    RevalidationRow,
)
from evenbeam.gates import GateRunRecord, GateService
from evenbeam.projects import ProjectScope

from .models import FailedVersion, FleetEntry, FleetFilter, FleetPage


class FleetService:
    """Per visible agent: its production version and its candidates. An
    agent with neither shows its latest version, so new agents appear."""

    SHOWN: ClassVar[frozenset[Stage]] = frozenset({Stage.PRODUCTION, Stage.CANDIDATE})
    # A gate that ended like this says nothing about the version.
    NO_RESULT: ClassVar[tuple[str, ...]] = ("ERROR", "STOPPED")
    ORDER: ClassVar[dict[Stage, int]] = {
        Stage.PRODUCTION: 0,
        Stage.CANDIDATE: 1,
        Stage.DEV: 2,
        Stage.RETIRED: 3,
    }

    def __init__(
        self, database: Database, policy: AccessPolicy, gates: GateService
    ) -> None:
        self._database = database
        self._scope = ProjectScope(policy)
        self._gates = gates
        # How long a proof of a live version is good.
        self.proof_for: Callable[[], Awaitable[timedelta]] = self._usual_proof

    async def fleet(
        self, principal: Principal, project: str | None = None
    ) -> list[FleetEntry]:
        """The agents of ``project``; None or ``*``: of every project that
        the user sees."""
        async with self._database.session() as session:
            ids = await self._scope.ids(session, principal, project)
            rows = await session.execute(
                select(ProjectRow, AgentRow)
                .join(AgentRow, AgentRow.project_id == ProjectRow.id)
                .where(ProjectRow.id.in_(ids), AgentRow.archived_at.is_(None))
                .order_by(ProjectRow.slug, AgentRow.slug)
            )
            found = rows.tuples().all()
            teams = await ProjectScope.teams_of(session, [row for row, _ in found])
            readable = [
                (row, agent)
                for row, agent in found
                if self._scope.allows(principal, row, teams[row.id], "agent.read")
            ]
            versions = await self._versions(
                session, [agent.id for _, agent in readable]
            )
            shown = [v.id for group in versions.values() for v in self._shown(group)]
            shown += [group[0].id for group in versions.values()]
            gates = await self._gates.latest_of(session, shown)
            entries: list[FleetEntry] = []
            for row, agent in readable:
                if agent.id in versions:
                    entries += await self._agent_entries(
                        session, row, teams[row.id], agent, versions[agent.id], gates
                    )
            return entries

    @staticmethod
    async def _versions(
        session: AsyncSession, agent_ids: list[int]
    ) -> dict[int, list[AgentVersionRow]]:
        """The versions of each agent that has one, newest first."""
        rows = await session.scalars(
            select(AgentVersionRow)
            .where(AgentVersionRow.agent_id.in_(agent_ids))
            .order_by(AgentVersionRow.number.desc())
        )
        found: dict[int, list[AgentVersionRow]] = {}
        for row in rows:
            found.setdefault(row.agent_id, []).append(row)
        return found

    @classmethod
    def _shown(cls, versions: list[AgentVersionRow]) -> list[AgentVersionRow]:
        """A candidate that is older than the live version waits for nobody."""
        live = max(
            (v.number for v in versions if v.stage == Stage.PRODUCTION.value), default=0
        )
        return [
            v for v in versions if Stage(v.stage) in cls.SHOWN and v.number >= live
        ] or versions[:1]

    async def page(
        self,
        principal: Principal,
        project: str | None,
        query: FleetFilter,
        offset: int = 0,
        limit: int = 50,
    ) -> FleetPage:
        """The entries that match ``query``, from ``offset``; ``total``
        counts all of them."""
        entries = [e for e in await self.fleet(principal, project) if query.keeps(e)]
        return FleetPage(entries=entries[offset : offset + limit], total=len(entries))

    async def _agent_entries(
        self,
        session: AsyncSession,
        project: ProjectRow,
        team: str | None,
        agent: AgentRow,
        versions: list[AgentVersionRow],
        gates: dict[int, GateRunRecord],
    ) -> list[FleetEntry]:
        shown = self._shown(versions)
        shown.sort(key=lambda v: (self.ORDER[Stage(v.stage)], -v.number))
        entries = [
            await self._entry(session, project, team, agent, v, gates.get(v.id))
            for v in shown
        ]
        entries[0].failed_newest = self._failed(
            project, agent, versions[0], gates.get(versions[0].id)
        )
        return entries

    @staticmethod
    def _failed(
        project: ProjectRow,
        agent: AgentRow,
        newest: AgentVersionRow,
        gate: GateRunRecord | None,
    ) -> FailedVersion | None:
        if Stage(newest.stage) not in (Stage.DEV, Stage.CANDIDATE):
            return None
        if gate is None or gate.verdict != "FAIL":
            return None
        return FailedVersion(
            ref=RegistryService.ref(project.slug, agent.slug, newest.number),
            number=newest.number,
            model=str(newest.spec.get("model", "")),
            stage=Stage(newest.stage),
            gate=gate,
        )

    async def _entry(
        self,
        session: AsyncSession,
        project: ProjectRow,
        team: str | None,
        agent: AgentRow,
        version: AgentVersionRow,
        gate: GateRunRecord | None,
    ) -> FleetEntry:
        entry = FleetEntry(
            ref=RegistryService.ref(project.slug, agent.slug, version.number),
            project=project.slug,
            team=team,
            agent=agent.slug,
            agent_type=AgentType(agent.type),
            number=version.number,
            stage=Stage(version.stage),
            model=str(version.spec.get("model", "")),
            gate=gate,
        )
        if entry.stage is Stage.PRODUCTION:
            await self._proof(session, version.id, entry)
        return entry

    async def _proof(
        self, session: AsyncSession, version_id: int, entry: FleetEntry
    ) -> None:
        """How fresh the result of a live version is."""
        gates = list(
            await session.scalars(
                select(GateRunRow)
                .where(
                    GateRunRow.agent_version_id == version_id,
                    GateRunRow.verdict.is_not(None),
                    OwnData.of_gate(),
                )
                .order_by(GateRunRow.created_at.desc(), GateRunRow.id.desc())
                .limit(50)
            )
        )
        result = next((g for g in gates if g.verdict not in self.NO_RESULT), None)
        passed = next((g for g in gates if g.verdict == "PASS"), None)
        entry.last_passed_at = passed.created_at if passed else None
        entry.failing = result is not None and result.verdict != "PASS"
        if result is not None:
            same = await session.scalar(
                select(func.max(RevalidationNightRow.started_at))
                .join(
                    RevalidationRow, RevalidationRow.night_id == RevalidationNightRow.id
                )
                .where(
                    RevalidationRow.agent_version_id == version_id,
                    RevalidationRow.outcome == "skipped",
                )
            )
            entry.checked_at = max(result.created_at, same or result.created_at)
        broken = bool(gates) and gates[0].verdict == "ERROR"
        late = (
            entry.checked_at is None
            or datetime.now(UTC) - entry.checked_at > await self.proof_for()
        )
        entry.not_checked = not entry.failing and (late or broken)

    @staticmethod
    async def _usual_proof() -> timedelta:
        return timedelta(hours=26)
