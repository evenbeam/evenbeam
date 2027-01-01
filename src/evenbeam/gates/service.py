"""Gate runs: a suite against one agent version, with an optional baseline."""

import logging
from dataclasses import replace
from datetime import UTC, datetime

from sqlalchemy import ColumnElement, Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from evenbeam.agents import RegistryService, Stage, VersionSpec
from evenbeam.assets.documents import FlowDocuments
from evenbeam.assets.own_data import OwnData
from evenbeam.audit import AuditLog
from evenbeam.auth import AccessPolicy, Principal
from evenbeam.db import Database
from evenbeam.db.tables import (
    AgentRow,
    AgentVersionRow,
    AssetRow,
    AssetVersionRow,
    GateRunRow,
    ProjectRow,
    RunRow,
    UserRow,
)
from evenbeam.engine import NodeRunStatus, RunResult, RunStatus, Workflow
from evenbeam.errors import (
    ConflictError,
    InvalidInputError,
    NotFoundError,
)
from evenbeam.projects import ProjectScope
from evenbeam.runs import AnswerStore, RunFinisher, RunRequest, RunRunner, RunService

from .changes import InputChanges
from .first_live import FirstLiveCheck
from .inputs import GateInputs
from .models import (
    GateComparison,
    GateFilter,
    GatePage,
    GateRequest,
    GateRunRecord,
    GateSummary,
    GateTrigger,
    InputChange,
    ResolvedInputs,
    SpecDiff,
    SuiteDetail,
)
from .resolver import InputResolver
from .settings import GateSettingsService
from .suites import SuiteStore
from .summary import GateSummarizer

logger = logging.getLogger(__name__)


class GateService(RunFinisher):
    """Starts gate runs and writes their verdict when the run ends.

    Change detection: a gate result belongs to (version content, baseline,
    suite and its data, resolved inputs). When all of them are unchanged, the
    earlier result is returned and no model is called again. The resolved
    inputs include the Ollama digest: after ``ollama pull`` changes the
    weights behind a name, the gate runs again.
    """

    WORST_FIRST = ("ERROR", "FAIL", "NOT_ENOUGH_DATA")
    # Verdict of a gate run whose workflow failed before the gate node.
    ERROR = "ERROR"
    # A person stopped the run: no result, so an earlier verdict stays.
    STOPPED = "STOPPED"

    def __init__(
        self,
        database: Database,
        policy: AccessPolicy,
        suites: SuiteStore,
        runs: RunService,
        runner: RunRunner,
        settings: GateSettingsService,
        resolver: InputResolver | None = None,
    ) -> None:
        self._database = database
        self._scope = ProjectScope(policy)
        self._suites = suites
        self._settings = settings
        self._runs = runs
        self.resolver = resolver or InputResolver(None, suites)
        self._summarizer = GateSummarizer()
        runner.add_finisher(self)

    async def start(
        self,
        principal: Principal,
        project: str | None,
        agent_slug: str,
        number: int,
        request: GateRequest,
        trigger: GateTrigger | None = None,
        earlier: GateRunRow | None = None,
    ) -> GateRunRecord:
        """``trigger``: None means a person, or CI when the request came
        with an API key. ``earlier``: a gate that stopped; this one uses its
        answers, so its inputs must be the same."""
        if trigger is None:
            trigger = (
                GateTrigger.CI if principal.via == "api_key" else GateTrigger.MANUAL
            )
        inputs = await self._inputs(
            principal, project, agent_slug, number, request, "gate.run"
        )
        project_id, project_slug = inputs.project_id, inputs.project_slug
        agent, version, baseline = inputs.agent, inputs.version, inputs.baseline
        suite = inputs.suite

        suite_hash = self._suites.suite_hash(suite)
        resolved = await self.resolver.resolve(
            inputs.candidate_spec, inputs.baseline_spec, suite, inputs.searched
        )
        resolved_hash = resolved.content_hash()
        if earlier is not None and (earlier.suite_hash, earlier.resolved_hash) != (
            suite_hash,
            resolved_hash,
        ):
            raise ConflictError(
                "the dataset, the gate or a model changed since: old and new"
                " answers do not mix. Start the gate again."
            )
        same = self._same_inputs(version, baseline, suite_hash, resolved_hash)
        reused = await self._running(same)
        if reused is None and not request.force:
            reused = await self._reusable(same)
        if reused is not None:
            return reused
        changes = await self._changes(version.id, suite.ref, suite_hash, resolved)

        candidate_ref = RegistryService.ref(project_slug, agent_slug, number)
        workflow = inputs.workflow(candidate_ref)
        run_id = await self._runs.prepare(
            RunRequest(workflow=workflow),
            project_id,
            principal,
            earlier.run_id if earlier else None,
        )
        async with self._database.session() as session, session.begin():
            # Of two starts at the same time, the second joins the first.
            await session.execute(
                select(AgentRow.id).where(AgentRow.id == agent.id).with_for_update()
            )
            twin = await session.scalar(self._running_query(same))
            if twin is None:
                row = GateRunRow(
                    agent_version_id=version.id,
                    baseline_version_id=baseline.id if baseline else None,
                    suite=suite.ref,
                    suite_hash=suite_hash,
                    run_id=run_id,
                    verdict=None,
                    resolved=resolved.model_dump(mode="json"),
                    resolved_hash=resolved_hash,
                    created_by=principal.user_id,
                    created_at=datetime.now(UTC),
                    trigger=trigger.value,
                    changes=(
                        [change.model_dump() for change in changes]
                        if changes is not None
                        else None
                    ),
                )
                session.add(row)
                await session.flush()
                AuditLog.add(
                    session,
                    principal.user_id,
                    "gate.run",
                    f"version:{candidate_ref}",
                    detail={
                        "suite": suite.ref,
                        "run_id": run_id,
                        "trigger": trigger.value,
                        **({"continues": earlier.id} if earlier else {}),
                    },
                    project_id=project_id,
                )
                record = await self._record(session, row)
        if twin is not None:
            await self._runs.runner.stop(run_id, "the same gate runs already")
            return await self.get(principal, twin.id)
        await self._runs.launch(run_id)
        return record

    async def _inputs(
        self,
        principal: Principal,
        project: str | None,
        agent_slug: str,
        number: int,
        request: GateRequest,
        permission: str,
    ) -> GateInputs:
        async with self._database.session() as session:
            row = await self._scope.require(session, principal, project, permission)
            agent = await RegistryService.find_agent(session, row, agent_slug)
            self._scope.check_open(f"agent '{agent_slug}'", agent.archived_at)
            version = await RegistryService.find_version(session, agent, number)
            baseline = await self._baseline(session, agent, version, request.baseline)
            candidate_spec = VersionSpec.model_validate(version.spec)
            suite = await self._settings.for_gate(
                session, agent, request.suite, candidate_spec
            )
            baseline_spec = (
                VersionSpec.model_validate(baseline.spec) if baseline else None
            )
            await self._settings.check_questions(
                session, agent, suite, candidate_spec, baseline_spec
            )
            documents = await FlowDocuments.now(session, row.id, candidate_spec.flow())
            searched = dict(documents)
            if baseline_spec is not None:
                documents |= await FlowDocuments.now(
                    session, row.id, baseline_spec.flow()
                )
        return GateInputs(
            project_id=row.id,
            project_slug=row.slug,
            agent=agent,
            version=version,
            baseline=baseline,
            candidate_spec=candidate_spec,
            baseline_spec=baseline_spec,
            suite=suite,
            documents=documents,
            searched=searched,
        )

    async def workflow_of(
        self,
        principal: Principal,
        project: str | None,
        agent_slug: str,
        number: int,
        request: GateRequest,
        model: str = "",
    ) -> Workflow:
        """The workflow that a gate would run, here with another ``model`` for
        the candidate. It does not start."""
        inputs = await self._inputs(
            principal,
            project,
            agent_slug,
            number,
            request,
            "agent.read",
        )
        if model:
            spec = inputs.candidate_spec.model_copy(update={"model": model})
            inputs = replace(inputs, candidate_spec=spec)
        return inputs.workflow(
            RegistryService.ref(inputs.project_slug, agent_slug, number)
        )

    async def resume(self, principal: Principal, gate_id: int) -> GateRunRecord:
        """A new gate that uses the answers of one that stopped or broke, and
        asks only for the missing ones."""
        async with self._database.session() as session:
            row = await session.get(GateRunRow, gate_id)
            if row is None:
                raise NotFoundError(f"gate run {gate_id} does not exist")
            await self._require(session, principal, row, "gate.run")
            if not await self._can_continue(session, row):
                raise ConflictError(
                    "only a gate that stopped, with kept answers, can continue"
                )
            version = await session.get(AgentVersionRow, row.agent_version_id)
            agent = await session.get(AgentRow, version.agent_id)
            project = await session.get(ProjectRow, agent.project_id)
            baseline = (
                await session.get(AgentVersionRow, row.baseline_version_id)
                if row.baseline_version_id
                else None
            )
            slug, agent_slug, number = project.slug, agent.slug, version.number
            before = baseline.number if baseline else None
        return await self.start(
            principal,
            slug,
            agent_slug,
            number,
            GateRequest(suite=row.suite.split("@")[0], baseline=before, force=True),
            earlier=row,
        )

    async def _can_continue(self, session: AsyncSession, row: GateRunRow) -> bool:
        return row.verdict in (self.ERROR, self.STOPPED) and await AnswerStore.kept(
            session, row.run_id
        )

    async def pending_changes(
        self, principal: Principal, project: str, agent_slug: str, number: int
    ) -> tuple[str, list[InputChange] | None]:
        """What a gate of the version with its own suite would see now: the
        suite ref and the inputs that differ from its last gate (None: the
        version has no gate yet). No gate starts."""
        async with self._database.session() as session:
            row = await self._scope.require(
                session, principal, project, "gate.read", write=False
            )
            agent = await RegistryService.find_agent(session, row, agent_slug)
            version = await RegistryService.find_version(session, agent, number)
            spec = VersionSpec.model_validate(version.spec)
            suite = await self._settings.for_gate(session, agent, spec=spec)
            documents = await FlowDocuments.now(session, row.id, spec.flow())
        resolved = await self.resolver.resolve(spec, None, suite, documents)
        suite_hash = self._suites.suite_hash(suite)
        changes = await self._changes(version.id, suite.ref, suite_hash, resolved)
        return suite.ref, changes

    async def finished(self, run_id: str, result: RunResult | None) -> None:
        async with self._database.session() as session, session.begin():
            row = await session.scalar(
                select(GateRunRow).where(GateRunRow.run_id == run_id)
            )
            if row is None:
                return  # an ordinary workflow run, not a gate
            run = await session.get(RunRow, run_id)
            stopped = run is not None and run.status == RunStatus.STOPPED.value
            row.verdict = self.STOPPED if stopped else self.verdict_of(result)
            summary = self._summarizer.summarize(result)
            if summary is not None and not stopped:
                await self._add_first_live(session, row, summary)
            row.summary = summary.model_dump(mode="json") if summary else None
            logger.info("gate run %s: %s", row.id, row.verdict)

    async def _add_first_live(
        self, session: AsyncSession, row: GateRunRow, summary: GateSummary
    ) -> None:
        """One more check, on the answers that the gate has already."""
        version = await session.get_one(AgentVersionRow, row.agent_version_id)
        agent = await session.get_one(AgentRow, version.agent_id)
        try:
            suite = await self._settings.for_gate(
                session, agent, row.suite.split("@")[0]
            )
        except (InvalidInputError, NotFoundError):
            return
        if self._suites.suite_hash(suite) != row.suite_hash:
            return  # the gate changed while it ran: its PASS opens no door
        check = await FirstLiveCheck().check(session, row, suite)
        if check is None:
            return
        summary.checks.append(GateSummarizer.check(check))
        verdicts = {row.verdict, check.verdict.value}
        row.verdict = next(
            (name for name in self.WORST_FIRST if name in verdicts), row.verdict
        )

    @classmethod
    def verdict_of(cls, result: RunResult | None) -> str:
        gate = result.nodes.get("gate") if result else None
        if gate is None or gate.status is not NodeRunStatus.SUCCEEDED:
            return cls.ERROR
        verdict = gate.outputs["verdict"]
        value = verdict["verdict"] if isinstance(verdict, dict) else verdict.verdict
        return getattr(value, "value", value)

    async def history(
        self, principal: Principal, project: str | None, agent_slug: str, number: int
    ) -> list[GateRunRecord]:
        async with self._database.session() as session:
            row = await self._scope.require(
                session, principal, project, "gate.read", write=False
            )
            agent = await RegistryService.find_agent(session, row, agent_slug)
            version = await RegistryService.find_version(session, agent, number)
            rows = await session.scalars(
                select(GateRunRow)
                .where(GateRunRow.agent_version_id == version.id)
                .order_by(GateRunRow.created_at.desc(), GateRunRow.id.desc())
            )
            return await self._records(session, list(rows))

    async def page(
        self,
        principal: Principal,
        project: str | None,
        wanted: GateFilter,
        offset: int = 0,
        limit: int = 50,
    ) -> GatePage:
        """The newest gate runs of one project, or of every project that
        the user can read."""
        async with self._database.session() as session:
            ids = await self._scope.ids(session, principal, project)
            query = (
                select(GateRunRow)
                .join(
                    AgentVersionRow, AgentVersionRow.id == GateRunRow.agent_version_id
                )
                .join(AgentRow, AgentRow.id == AgentVersionRow.agent_id)
                .where(
                    AgentRow.project_id.in_(
                        await self._readable(session, principal, ids)
                    ),
                    *self._conditions(wanted),
                )
            )
            total = await session.scalar(
                select(func.count()).select_from(query.subquery())
            )
            rows = await session.scalars(
                query.order_by(GateRunRow.created_at.desc(), GateRunRow.id.desc())
                .offset(offset)
                .limit(limit)
            )
            gates = await self._records(session, list(rows))
        return GatePage(gates=gates, total=total or 0)

    @staticmethod
    def _conditions(wanted: GateFilter) -> list[ColumnElement[bool]]:
        conditions: list[ColumnElement[bool]] = []
        if wanted.trigger is not None:
            conditions.append(GateRunRow.trigger == wanted.trigger.value)
        if wanted.verdict == "running":
            conditions.append(GateRunRow.verdict.is_(None))
        elif wanted.verdict is not None:
            conditions.append(GateRunRow.verdict == wanted.verdict)
        if wanted.agent:
            conditions.append(AgentRow.slug.icontains(wanted.agent, autoescape=True))
        return conditions

    async def _readable(
        self, session: AsyncSession, principal: Principal, ids: list[int]
    ) -> list[int]:
        """The projects of ``ids`` whose gates the user may read."""
        projects = await session.scalars(
            select(ProjectRow).where(ProjectRow.id.in_(ids))
        )
        return [
            project.id
            for project in projects.all()
            if self._scope.allows(
                principal,
                project,
                await ProjectScope.team_of(session, project),
                "gate.read",
            )
        ]

    async def _require_read(
        self, session: AsyncSession, principal: Principal, row: GateRunRow
    ) -> None:
        await self._require(session, principal, row, "gate.read")

    async def _require(
        self,
        session: AsyncSession,
        principal: Principal,
        row: GateRunRow,
        permission: str,
    ) -> None:
        project = await self._project_of(session, row.agent_version_id)
        await self._scope.check(session, principal, project, permission)

    async def get(self, principal: Principal, gate_id: int) -> GateRunRecord:
        async with self._database.session() as session:
            row = await session.get(GateRunRow, gate_id)
            if row is None:
                raise NotFoundError(f"gate run {gate_id} does not exist")
            await self._require_read(session, principal, row)
            record = await self._record(session, row)
            record.tries = await self._tries(session, row)
        if record.run_id is not None:
            record.usage = (await self._runs.get(record.run_id)).usage
        return record

    @staticmethod
    async def _tries(session: AsyncSession, row: GateRunRow) -> int:
        version = await session.get_one(AgentVersionRow, row.agent_version_id)
        questions = GateRunRow.resolved["dataset_sha256"].as_string()
        mine = (row.resolved or {}).get("dataset_sha256")
        if mine is None:
            return 1
        count = await session.scalar(
            select(func.count(func.distinct(GateRunRow.agent_version_id)))
            .join(AgentVersionRow, AgentVersionRow.id == GateRunRow.agent_version_id)
            .where(
                AgentVersionRow.agent_id == version.agent_id,
                questions == mine,
                GateRunRow.id <= row.id,
                GateRunRow.verdict.in_(["PASS", "FAIL", "NOT_ENOUGH_DATA"]),
            )
        )
        return max(1, count or 0)

    async def compare(
        self, principal: Principal, a_id: int, b_id: int
    ) -> GateComparison:
        """Two gate runs: the spec fields that differ and their results."""
        specs: list[dict] = []
        records: list[GateRunRecord] = []
        async with self._database.session() as session:
            for gate_id in (a_id, b_id):
                row = await session.get(GateRunRow, gate_id)
                if row is None:
                    raise NotFoundError(f"gate run {gate_id} does not exist")
                await self._require_read(session, principal, row)
                version = await session.get(AgentVersionRow, row.agent_version_id)
                specs.append(
                    VersionSpec.model_validate(version.spec).model_dump(mode="json")
                )
                records.append(await self._record(session, row))
        a, b = records
        metrics = []
        if a.run_id and b.run_id:
            metrics = (await self._runs.compare(a.run_id, b.run_id)).metrics
        warning = None
        if a.suite != b.suite:
            warning = (
                f"The gates ran different suites ({a.suite}, {b.suite}): "
                "their numbers are not comparable."
            )
        elif self._questions_of(a) != self._questions_of(b):
            warning = (
                "The gates asked different questions: their numbers are not comparable."
            )
        resolved = [
            (
                {"resolved": record.resolved.model_dump(mode="json")}
                if record.resolved
                else {}
            )
            for record in records
        ]
        return GateComparison(
            a=a,
            b=b,
            spec=self._spec_diff(specs[0], specs[1])
            + self._spec_diff(resolved[0], resolved[1]),
            metrics=metrics,
            warning=warning,
        )

    @staticmethod
    def _questions_of(record: GateRunRecord) -> str | None:
        return record.resolved.dataset_sha256 if record.resolved else None

    @classmethod
    def _spec_diff(cls, a: dict, b: dict, prefix: str = "") -> list[SpecDiff]:
        diffs: list[SpecDiff] = []
        for key in sorted(set(a) | set(b)):
            left, right = a.get(key), b.get(key)
            name = f"{prefix}{key}"
            if isinstance(left, dict) and isinstance(right, dict):
                diffs.extend(cls._spec_diff(left, right, f"{name}."))
            elif left != right:
                diffs.append(SpecDiff(field=name, a=left, b=right))
        return diffs

    async def suite_names(self, principal: Principal, project: str | None) -> list[str]:
        """The built-in gates; with ``project`` its published ones too."""
        if project is None:
            return self._suites.names()
        async with self._database.session() as session:
            row = await self._scope.require(
                session, principal, project, "agent.read", write=False
            )
            return await self._settings.library.names(session, row.id)

    async def suite(
        self, principal: Principal, name: str, project: str | None
    ) -> SuiteDetail:
        if project is None:
            suite = self._suites.load(name)
        else:
            async with self._database.session() as session:
                row = await self._scope.require(
                    session, principal, project, "agent.read", write=False
                )
                suite = await self._settings.library.load(session, row.id, name)
        return SuiteDetail(
            name=name, suite_hash=self._suites.suite_hash(suite), suite=suite
        )

    async def _baseline(
        self,
        session: AsyncSession,
        agent: AgentRow,
        version: AgentVersionRow,
        baseline: str | int | None,
    ) -> AgentVersionRow | None:
        if baseline is None:
            return None
        if baseline == "production":
            row = await session.scalar(
                select(AgentVersionRow).where(
                    AgentVersionRow.agent_id == agent.id,
                    AgentVersionRow.stage == Stage.PRODUCTION.value,
                )
            )
            # No production yet, or the candidate is production: no baseline.
            return row if row is not None and row.id != version.id else None
        if isinstance(baseline, str) and not baseline.isdigit():
            raise ConflictError(
                f"baseline must be 'production', a version number or null, "
                f"not '{baseline}'"
            )
        row = await RegistryService.find_version(session, agent, int(baseline))
        if row.id == version.id:
            raise ConflictError("a version cannot be its own baseline")
        return row

    @staticmethod
    def _same_inputs(
        version: AgentVersionRow,
        baseline: AgentVersionRow | None,
        suite_hash: str,
        resolved_hash: str,
    ) -> list[ColumnElement[bool]]:
        """The gates that ask the same thing."""
        return [
            GateRunRow.agent_version_id == version.id,
            GateRunRow.baseline_version_id.is_not_distinct_from(
                baseline.id if baseline is not None else None
            ),
            GateRunRow.suite_hash == suite_hash,
            GateRunRow.resolved_hash == resolved_hash,
        ]

    @staticmethod
    def _running_query(same: list[ColumnElement[bool]]) -> Select:
        return (
            select(GateRunRow)
            .where(*same, GateRunRow.verdict.is_(None))
            .order_by(GateRunRow.id)
            .limit(1)
        )

    async def _running(self, same: list[ColumnElement[bool]]) -> GateRunRecord | None:
        async with self._database.session() as session:
            row = await session.scalar(self._running_query(same))
            if row is None:
                return None
            record = await self._record(session, row)
            return record.model_copy(update={"reused": True})

    async def _reusable(self, same: list[ColumnElement[bool]]) -> GateRunRecord | None:
        async with self._database.session() as session:
            row = await session.scalar(
                select(GateRunRow)
                .where(
                    *same,
                    GateRunRow.verdict.is_not(None),
                    GateRunRow.verdict.not_in([self.ERROR, self.STOPPED]),
                )
                .order_by(GateRunRow.created_at.desc(), GateRunRow.id.desc())
                .limit(1)
            )
            if row is None:
                return None
            record = await self._record(session, row)
            return record.model_copy(update={"reused": True})

    @staticmethod
    async def _project_of(session: AsyncSession, version_id: int) -> ProjectRow:
        return await session.scalar(
            select(ProjectRow)
            .join(AgentRow, AgentRow.project_id == ProjectRow.id)
            .join(AgentVersionRow, AgentVersionRow.agent_id == AgentRow.id)
            .where(AgentVersionRow.id == version_id)
        )

    @staticmethod
    async def _refs(session: AsyncSession, version_ids: set[int]) -> dict[int, str]:
        rows = await session.execute(
            select(
                AgentVersionRow.id,
                ProjectRow.slug,
                AgentRow.slug,
                AgentVersionRow.number,
            )
            .join(AgentRow, AgentRow.id == AgentVersionRow.agent_id)
            .join(ProjectRow, ProjectRow.id == AgentRow.project_id)
            .where(AgentVersionRow.id.in_(version_ids))
        )
        return {
            version_id: RegistryService.ref(project, agent, number)
            for version_id, project, agent, number in rows.tuples()
        }

    async def latest(
        self, session: AsyncSession, version_id: int
    ) -> GateRunRecord | None:
        """The newest gate run of a version on the agent's own questions,
        finished or running."""
        row = await session.scalar(
            select(GateRunRow)
            .where(GateRunRow.agent_version_id == version_id, OwnData.of_gate())
            .order_by(GateRunRow.created_at.desc(), GateRunRow.id.desc())
            .limit(1)
        )
        return await self._record(session, row) if row else None

    async def latest_of(
        self, session: AsyncSession, version_ids: list[int]
    ) -> dict[int, GateRunRecord]:
        """``latest`` for many versions with a fixed number of queries."""
        newest = (
            select(func.max(GateRunRow.id))
            .where(GateRunRow.agent_version_id.in_(version_ids), OwnData.of_gate())
            .group_by(GateRunRow.agent_version_id)
        )
        rows = list(
            await session.scalars(select(GateRunRow).where(GateRunRow.id.in_(newest)))
        )
        records = await self._records(session, rows)
        return {
            row.agent_version_id: record
            for row, record in zip(rows, records, strict=True)
        }

    async def _record(self, session: AsyncSession, row: GateRunRow) -> GateRunRecord:
        [record] = await self._records(session, [row])
        return record

    async def _records(
        self, session: AsyncSession, rows: list[GateRunRow]
    ) -> list[GateRunRecord]:
        """The records of many gates; the number of queries does not grow
        with the number of gates."""
        if not rows:
            return []
        versions = {row.agent_version_id for row in rows}
        versions |= {row.baseline_version_id for row in rows if row.baseline_version_id}
        refs = await self._refs(session, versions)
        people = {row.created_by for row in rows if row.created_by}
        names = dict(
            (
                await session.execute(
                    select(UserRow.id, UserRow.username).where(UserRow.id.in_(people))
                )
            )
            .tuples()
            .all()
        )
        own = set(
            await session.scalars(
                select(GateRunRow.id).where(
                    GateRunRow.id.in_([row.id for row in rows]), OwnData.of_gate()
                )
            )
        )
        broken = [
            row.run_id
            for row in rows
            if row.run_id and row.verdict in (self.ERROR, self.STOPPED)
        ]
        kept = await AnswerStore.counts(session, broken)
        questions = await self._questions(session, rows)
        records = [self._as_record(row, refs, names, own, kept) for row in rows]
        for row, record in zip(rows, records, strict=True):
            if record.own_data:
                record.dataset = questions.get(row.id)
        return records

    @staticmethod
    async def _questions(
        session: AsyncSession, rows: list[GateRunRow]
    ) -> dict[int, str]:
        """Gate id -> the dataset of the agent's project that it asked."""
        found = await session.execute(
            select(GateRunRow.id, AssetRow.name, AssetVersionRow.number)
            .join(AgentVersionRow, AgentVersionRow.id == GateRunRow.agent_version_id)
            .join(AgentRow, AgentRow.id == AgentVersionRow.agent_id)
            .join(AssetRow, AssetRow.project_id == AgentRow.project_id)
            .join(AssetVersionRow, AssetVersionRow.asset_id == AssetRow.id)
            .where(
                GateRunRow.id.in_([row.id for row in rows]),
                AssetRow.kind == "dataset",
                AssetVersionRow.sha256
                == GateRunRow.resolved["dataset_sha256"].as_string(),
            )
            .order_by(AssetVersionRow.id)
        )
        return {gate: f"{name}@{number}" for gate, name, number in found.tuples()}

    @staticmethod
    def _as_record(
        row: GateRunRow,
        refs: dict[int, str],
        names: dict[int, str],
        own: set[int],
        kept: dict[str, int],
    ) -> GateRunRecord:
        return GateRunRecord(
            id=row.id,
            version=refs[row.agent_version_id],
            baseline=refs.get(row.baseline_version_id or 0),
            suite=row.suite,
            suite_hash=row.suite_hash,
            run_id=row.run_id,
            verdict=row.verdict,
            created_by=names.get(row.created_by or 0),
            created_at=row.created_at,
            summary=GateSummary.model_validate(row.summary) if row.summary else None,
            resolved=(
                ResolvedInputs.model_validate(row.resolved) if row.resolved else None
            ),
            can_continue=row.id in own and row.run_id in kept,
            own_data=row.id in own,
            trigger=GateTrigger(row.trigger or GateTrigger.MANUAL.value),
            changes=(
                [InputChange.model_validate(item) for item in row.changes]
                if row.changes is not None
                else None
            ),
        )

    async def last_gate(self, version_id: int, suite_ref: str) -> GateRunRow | None:
        """The last gate of the version with a suite of the same name (any
        version of the suite file), on the agent's own questions."""
        name = suite_ref.split("@")[0]
        async with self._database.session() as session:
            return await session.scalar(
                select(GateRunRow)
                .where(
                    GateRunRow.agent_version_id == version_id,
                    GateRunRow.suite.startswith(f"{name}@"),
                    OwnData.of_gate(),
                    # A stopped gate did not check these inputs.
                    func.coalesce(GateRunRow.verdict, "") != self.STOPPED,
                )
                .order_by(GateRunRow.created_at.desc(), GateRunRow.id.desc())
                .limit(1)
            )

    async def _changes(
        self,
        version_id: int,
        suite_ref: str,
        suite_hash: str,
        resolved: ResolvedInputs,
    ) -> list[InputChange] | None:
        """The inputs that differ from the last gate of the version with the
        same suite; None when there is no such gate."""
        last = await self.last_gate(version_id, suite_ref)
        if last is None:
            return None
        return InputChanges.between(
            ResolvedInputs.model_validate(last.resolved),
            resolved,
            last.suite_hash,
            suite_hash,
        )
