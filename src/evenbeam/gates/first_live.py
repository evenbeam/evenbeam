"""Compares a version with the first one that was live, not only the last."""

from evenbeam_sdk.stats.gate_models import CheckResult
from evenbeam_sdk.stats.release_gate import ReleaseGate
from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from evenbeam.agents import RegistryService, Stage
from evenbeam.db.tables import (
    AgentRow,
    AgentVersionRow,
    AuditRow,
    GateRunRow,
    NodeRunRow,
    ProjectRow,
)
from evenbeam.nodes.payloads import Scores

from .models import Suite


class FirstLiveCheck:
    """Each version may be a little worse than the live one. Ten versions in
    a row can then lose ten times that, and each comparison passes. This is
    the "biocreep" of D'Agostino, R. B., Massaro, J. M., Sullivan, L. M.
    (2003). Non-inferiority trials: design concepts and issues. Statistics in
    Medicine 22, 169-186. The cure here is a reference that does not move:
    the first live version that answered the same questions in the same gate.

    It asks no model again: the scores of that version are in its gate.
    """

    NAME = "vs_first_live"
    SCORES_NODE = "candidate_match"

    async def check(
        self, session: AsyncSession, gate: GateRunRow, suite: Suite
    ) -> CheckResult | None:
        """None: there is no such version, or it is the baseline itself."""
        paired = suite.checks.vs_baseline
        first = await self._first(session, gate) if paired else None
        if paired is None or first is None:
            return None
        if first.agent_version_id == gate.baseline_version_id:
            return None
        before = await self._scores(session, first)
        now = await self._scores(session, gate)
        if before is None or now is None or before.passed.keys() != now.passed.keys():
            return None
        items = sorted(now.passed)
        [result] = ReleaseGate(
            alpha=paired.alpha, min_n_paired=suite.min_n.paired, margin=paired.margin
        ).non_inferiority(
            {now.name: [before.passed[item] for item in items]},
            {now.name: [now.passed[item] for item in items]},
        )
        return result.model_copy(update={"name": self.NAME})

    @staticmethod
    async def _first(session: AsyncSession, gate: GateRunRow) -> GateRunRow | None:
        """The PASS, on the same questions, of the oldest version that was live."""
        version = await session.get_one(AgentVersionRow, gate.agent_version_id)
        agent = await session.get_one(AgentRow, version.agent_id)
        project = await session.get_one(ProjectRow, agent.project_id)
        prefix = f"version:{RegistryService.ref(project.slug, agent.slug, 0)[:-1]}"
        was_live = exists().where(
            AuditRow.target
            == prefix + AgentVersionRow.number.cast(AuditRow.target.type),
            AuditRow.action.in_(RegistryService.STAGE_ACTIONS),
            AuditRow.detail["to"].as_string() == Stage.PRODUCTION.value,
        )
        return await session.scalar(
            select(GateRunRow)
            .join(AgentVersionRow, AgentVersionRow.id == GateRunRow.agent_version_id)
            .where(
                AgentVersionRow.agent_id == agent.id,
                AgentVersionRow.id != version.id,
                GateRunRow.suite_hash == gate.suite_hash,
                GateRunRow.verdict == "PASS",
                was_live,
            )
            .order_by(AgentVersionRow.number, GateRunRow.id)
            .limit(1)
        )

    async def _scores(self, session: AsyncSession, gate: GateRunRow) -> Scores | None:
        outputs = await session.scalar(
            select(NodeRunRow.outputs).where(
                NodeRunRow.run_id == gate.run_id,
                NodeRunRow.node_id == self.SCORES_NODE,
            )
        )
        found = (outputs or {}).get("scores")
        return Scores.model_validate(found) if found else None
