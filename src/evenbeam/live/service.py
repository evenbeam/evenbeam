"""The live address: the version in production answers."""

import time
from datetime import UTC, datetime, timedelta
from typing import ClassVar

from evenbeam_sdk.stats.percentiles import Percentiles
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from evenbeam.agents import AgentType, RegistryService, Stage, VersionSpec
from evenbeam.auth import AccessPolicy, Principal
from evenbeam.client.errors import NotAskedError
from evenbeam.db import Database
from evenbeam.db.tables import AgentRow, AgentVersionRow, GateRunRow, LiveCallRow
from evenbeam.errors import ConflictError
from evenbeam.flow import AgentFlow
from evenbeam.projects import ProjectScope
from evenbeam.quotas import QuotaService

from .desk import QuestionDesk
from .errors import AgentBusyError, AgentFailedError
from .models import LiveAnswer, LiveQuestion, LiveUse


class LiveService:
    """The address of an agent stays the same when another version goes live.
    The documents are those of the last PASS: a new version of a corpus
    reaches users after a gate has tested it."""

    ASK = "agent.ask"
    READ = "agent.read"
    KEEP: ClassVar[timedelta] = timedelta(days=30)

    def __init__(
        self,
        database: Database,
        policy: AccessPolicy,
        desk: QuestionDesk,
        quotas: QuotaService,
    ) -> None:
        self._database = database
        self._scope = ProjectScope(policy)
        self._desk = desk
        self._quotas = quotas

    async def ask(
        self, principal: Principal, project: str, agent_slug: str, body: LiveQuestion
    ) -> LiveAnswer:
        async with self._database.session() as session:
            row = await self._scope.require(session, principal, project, self.ASK)
            agent = await RegistryService.find_agent(session, row, agent_slug)
            self._scope.check_open(f"agent '{agent_slug}'", agent.archived_at)
            version = await self._live(session, agent)
            flow = await self._flow(session, agent, version)
            project_id, version_id = row.id, version.id
            ref = RegistryService.ref(row.slug, agent.slug, version.number)
        start = time.perf_counter()
        try:
            answer = await self._desk.ask(
                principal, project_id, flow, body.fields(), for_person=False
            )
        except NotAskedError as error:
            await self._count(version_id, time.perf_counter() - start, False)
            raise AgentBusyError(str(error)) from error
        # A caller waits for a cold model as well, so the live times have it.
        seconds = answer.latency_s + answer.load_s
        await self._count(version_id, seconds, answer.output is not None)
        if answer.output is None:
            raise AgentFailedError(answer.error or "the agent did not answer")
        return LiveAnswer(answer=answer.output, version=ref)

    async def use(self, principal: Principal, project: str, agent_slug: str) -> LiveUse:
        """The use of today, all versions that were live today together."""
        today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        async with self._database.session() as session:
            row = await self._scope.require(
                session, principal, project, self.READ, write=False
            )
            agent = await RegistryService.find_agent(session, row, agent_slug)
            calls = (
                await session.execute(
                    select(LiveCallRow.latency_s, LiveCallRow.answered)
                    .join(
                        AgentVersionRow,
                        AgentVersionRow.id == LiveCallRow.agent_version_id,
                    )
                    .where(
                        AgentVersionRow.agent_id == agent.id, LiveCallRow.at >= today
                    )
                )
            ).tuples()
            found = list(calls)
        times = [seconds for seconds, answered in found if answered]
        quota = await self._quotas.get(principal, project)
        return LiveUse(
            day=today.date(),
            answers=len(times),
            errors=len(found) - len(times),
            p95_s=Percentiles.of(times, 95) if times else None,
            project_requests=quota.requests_today,
            project_limit=quota.requests_per_day,
        )

    async def prune(self) -> None:
        async with self._database.session() as session, session.begin():
            await session.execute(
                delete(LiveCallRow).where(
                    LiveCallRow.at < datetime.now(UTC) - self.KEEP
                )
            )

    @staticmethod
    async def _live(session: AsyncSession, agent: AgentRow) -> AgentVersionRow:
        if agent.type == AgentType.CODE.value:
            raise ConflictError(
                "a code agent reviews code in the review lab and has no live address"
            )
        version = await session.scalar(
            select(AgentVersionRow).where(
                AgentVersionRow.agent_id == agent.id,
                AgentVersionRow.stage == Stage.PRODUCTION.value,
            )
        )
        if version is None:
            raise ConflictError(f"agent '{agent.slug}' has no live version")
        return version

    async def _flow(
        self, session: AsyncSession, agent: AgentRow, version: AgentVersionRow
    ) -> AgentFlow:
        flow = VersionSpec.model_validate(version.spec).flow()
        if not flow.searches():
            return flow
        passed = await session.scalar(
            select(GateRunRow)
            .where(
                GateRunRow.agent_version_id == version.id, GateRunRow.verdict == "PASS"
            )
            .order_by(GateRunRow.id.desc())
            .limit(1)
        )
        tested = ((passed.resolved or {}) if passed else {}).get("documents") or {}
        if all(step.corpus_ref in tested for step in flow.searches()):
            return flow.pinned(tested)
        # An admin made it live without a gate.
        return flow.pinned(await self._desk.documents(session, agent.project_id, flow))

    async def _count(self, version_id: int, seconds: float, answered: bool) -> None:
        async with self._database.session() as session, session.begin():
            session.add(
                LiveCallRow(
                    agent_version_id=version_id,
                    at=datetime.now(UTC),
                    latency_s=seconds,
                    answered=answered,
                )
            )
