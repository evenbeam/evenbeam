"""Is there a PASS that is still true for a version?"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from evenbeam.agents import Stage, VersionSpec
from evenbeam.assets.documents import FlowDocuments
from evenbeam.assets.own_data import OwnData
from evenbeam.db.tables import AgentRow, AgentVersionRow, GateRunRow
from evenbeam.errors import InvalidInputError, NotFoundError

from .models import Suite
from .settings import GateSettingsService
from .suites import SuiteStore


class GateEvidence:
    """A PASS lets a version go live only when it answers today's question:
    the agent's own gate, its questions of now, its documents of now and a
    comparison with the version that is live now. A gate with other checks,
    or without the comparison, stays in the history but opens no door."""

    STOPPED = "STOPPED"

    def __init__(self, settings: GateSettingsService, suites: SuiteStore) -> None:
        self._settings = settings
        self._suites = suites

    async def missing(
        self, session: AsyncSession, agent: AgentRow, version: AgentVersionRow
    ) -> str | None:
        try:
            suite = await self._settings.for_gate(session, agent)
        except (InvalidInputError, NotFoundError) as error:
            return error.message
        live = await self._live(session, agent)
        gates = await self._gates(session, version)
        if not gates:
            return "the version has no gate result"
        suite_hash = self._suites.suite_hash(suite)
        own = [gate for gate in gates if gate.suite_hash == suite_hash]
        if not own:
            return (
                "the questions or the gate of the agent changed after the last"
                " result, or that result is from another gate"
            )
        if self._compares(suite) and live is not None and live.id != version.id:
            own = [gate for gate in own if gate.baseline_version_id == live.id]
            if not own:
                return f"no gate compares it with the live version v{live.number}"
        newest = own[0]
        if newest.verdict is None:
            return "a gate of this version is still running"
        if newest.verdict != "PASS":
            return f"the latest gate result is {newest.verdict}"
        if await self._documents_changed(session, agent, version, newest):
            return "the documents of the agent changed after the last result"
        return None

    @staticmethod
    def _compares(suite: Suite) -> bool:
        return suite.checks.vs_baseline is not None

    @staticmethod
    async def _live(session: AsyncSession, agent: AgentRow) -> AgentVersionRow | None:
        return await session.scalar(
            select(AgentVersionRow)
            .where(
                AgentVersionRow.agent_id == agent.id,
                AgentVersionRow.stage == Stage.PRODUCTION.value,
            )
            .order_by(AgentVersionRow.number.desc())
            .limit(1)
        )

    async def _gates(
        self, session: AsyncSession, version: AgentVersionRow
    ) -> list[GateRunRow]:
        """Newest first. A stopped gate says nothing about the version."""
        rows = await session.scalars(
            select(GateRunRow)
            .where(
                GateRunRow.agent_version_id == version.id,
                OwnData.of_gate(),
                GateRunRow.verdict.is_distinct_from(self.STOPPED),
            )
            .order_by(GateRunRow.created_at.desc(), GateRunRow.id.desc())
        )
        return list(rows)

    @staticmethod
    async def _documents_changed(
        session: AsyncSession,
        agent: AgentRow,
        version: AgentVersionRow,
        gate: GateRunRow,
    ) -> bool:
        spec = VersionSpec.model_validate(version.spec)
        flow = spec.flow()
        if not flow.searches():
            return False
        try:
            documents = await FlowDocuments.now(session, agent.project_id, flow)
        except InvalidInputError:
            return True  # a corpus is gone
        now = FlowDocuments.fingerprint(documents)
        resolved = gate.resolved or {}
        # Without ``documents`` it is an older gate, which did not search.
        return not resolved.get("documents") or now != resolved.get("corpus_sha256")
