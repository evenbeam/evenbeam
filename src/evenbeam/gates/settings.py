"""Gate settings of an agent: its dataset and stricter thresholds."""

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from evenbeam.agents import AgentPreparation, RegistryService, VersionSpec
from evenbeam.assets import (
    AssetRefs,
    FieldCheck,
    FieldRule,
    MediaType,
    UploadRules,
    UploadStorage,
)
from evenbeam.audit import AuditLog
from evenbeam.auth import AccessPolicy, Principal
from evenbeam.db import Database
from evenbeam.db.tables import (
    AgentRow,
    AgentVersionRow,
    AssetRow,
    AssetVersionRow,
    CheckServiceRow,
)
from evenbeam.errors import InvalidInputError
from evenbeam.projects import ProjectScope

from .library import SuiteLibrary
from .models import GateSettings, GateSettingsView, Suite
from .questions import QuestionCheck
from .suites import SuiteStore


class GateSettingsService:
    """The settings name the agent's suite and change only that suite.

    A lead sets them, and an engineer does before a version is live. They can only tighten the suite: a lower rate
    threshold, a higher latency limit or a dataset without the suite's
    fields is refused, so a team cannot make its own gate easier.
    """

    def __init__(
        self,
        database: Database,
        policy: AccessPolicy,
        suites: SuiteStore,
        files: UploadStorage,
    ) -> None:
        self.library = SuiteLibrary(suites)
        self._database = database
        self._scope = ProjectScope(policy)
        self._preparation = AgentPreparation(self._scope)
        self._suites = suites
        self._files = files

    async def get(
        self, principal: Principal, project: str | None, agent_slug: str
    ) -> GateSettingsView:
        async with self._database.session() as session:
            row = await self._scope.require(
                session, principal, project, "agent.read", write=False
            )
            agent = await RegistryService.find_agent(session, row, agent_slug)
            return await self._view(session, agent)

    async def put(
        self,
        principal: Principal,
        project: str | None,
        agent_slug: str,
        settings: GateSettings,
    ) -> GateSettingsView:
        async with self._database.session() as session, session.begin():
            row = await self._scope.find(session, principal, project)
            agent = await RegistryService.find_agent(session, row, agent_slug)
            await self._preparation.check(session, principal, row, agent)
            self._scope.check_open(f"agent '{agent_slug}'", agent.archived_at)
            suite = await self._suite(session, agent, settings.suite or agent.type)
            self.check_stricter(suite, settings)
            if settings.dataset_version_id is not None and settings.dataset:
                raise InvalidInputError(
                    "give a dataset version or a dataset name, not both"
                )
            chosen = await self._chosen(session, settings, agent)
            if chosen is not None:
                wrong = (
                    self._lacks(suite, chosen)
                    or QuestionCheck(suite, self._rows(chosen[0])).wrong()
                )
                if wrong:
                    raise InvalidInputError(wrong)
            self._check_judge(agent, settings)
            await self._check_service(session, agent, settings)
            agent.gate_settings = settings.model_dump(mode="json")
            AuditLog.add(
                session,
                principal.user_id,
                "agent.gate_settings",
                f"agent:{row.slug}/{agent_slug}",
                detail=agent.gate_settings,
                project_id=row.id,
            )
            return await self._view(session, agent)

    @staticmethod
    def suite_name(agent: AgentRow) -> str:
        """The agent's suite: from its settings, else named like its type."""
        return (agent.gate_settings or {}).get("suite") or agent.type

    async def for_gate(
        self,
        session: AsyncSession,
        agent: AgentRow,
        suite_name: str = "",
        spec: VersionSpec | None = None,
    ) -> Suite:
        """The suite of a gate, always with the agent's own questions. The
        other settings change the agent's own suite only. ``spec``: the
        version of the gate, else the newest."""
        own = self.suite_name(agent)
        suite = await self._suite(session, agent, suite_name or own, spec)
        settings = GateSettings.model_validate(agent.gate_settings or {})
        chosen = await self._chosen(session, settings, agent)
        if chosen is None:
            raise InvalidInputError(
                f"agent '{agent.slug}' has no questions of its own, so a gate"
                " would say nothing about it. Upload a dataset to the project and"
                " choose it on the Datasets tab of the agent."
            )
        if lacks := self._lacks(suite, chosen):
            raise InvalidInputError(lacks)
        if suite_name not in ("", own):
            settings = GateSettings()
        return self._suites.resolve(suite, settings, chosen[0].sha256)

    async def dataset(self, session: AsyncSession, agent: AgentRow) -> str | None:
        """sha256 of the agent's own questions now; None: it has none."""
        settings = GateSettings.model_validate(agent.gate_settings or {})
        chosen = await self._chosen(session, settings, agent)
        return chosen[0].sha256 if chosen else None

    async def _suite(
        self,
        session: AsyncSession,
        agent: AgentRow,
        name: str,
        spec: VersionSpec | None = None,
    ) -> Suite:
        """The suite, with the fields that the agent reads from a question."""
        suite = await self.library.load(session, agent.project_id, name)
        if spec is None:
            newest = await session.scalar(
                select(AgentVersionRow.spec)
                .where(AgentVersionRow.agent_id == agent.id)
                .order_by(AgentVersionRow.number.desc())
                .limit(1)
            )
            spec = VersionSpec.model_validate(newest) if newest else None
        asks = self._inputs(suite, spec) if spec else []
        dataset = suite.dataset.model_copy(update={"asks": asks or None})
        return suite.model_copy(update={"dataset": dataset})

    async def _chosen(
        self,
        session: AsyncSession,
        settings: GateSettings,
        agent: AgentRow,
    ) -> tuple[AssetVersionRow, AssetRow] | None:
        """The dataset version of the settings: a fixed one, or the current
        version of a named dataset; None: the agent has no questions."""
        version_id = settings.dataset_version_id
        if settings.dataset:
            current = await AssetRefs.current(
                session, agent.project_id, "dataset", settings.dataset
            )
            if current is None:
                raise InvalidInputError(
                    f"the project has no dataset '{settings.dataset}'"
                )
            version_id = current.id
        if version_id is None:
            return None
        return await self._dataset(session, version_id, agent)

    @staticmethod
    def check_stricter(suite: Suite, settings: GateSettings) -> None:
        for name, value in settings.rates.items():
            if name not in suite.checks.RATES:
                raise InvalidInputError(f"'{name}' is not a rate check")
            threshold = getattr(suite.checks, name)
            if threshold is None:
                raise InvalidInputError(
                    f"suite {suite.ref} has no {name} check to tighten"
                )
            if not threshold.min_ci_lower <= value <= 1.0:
                raise InvalidInputError(
                    f"{name} must be from {threshold.min_ci_lower} (the suite) to 1."
                    " A lower value would loosen the gate"
                )
        if settings.p95_max_s is not None:
            latency = suite.checks.latency
            if latency is None:
                raise InvalidInputError(f"suite {suite.ref} has no latency check")
            if settings.p95_max_s > latency.p95_max_s:
                raise InvalidInputError(
                    f"p95 must be at most {latency.p95_max_s} s (the suite)."
                    " A higher value would loosen the gate"
                )
        if settings.margin is not None:
            paired = suite.checks.vs_baseline
            if paired is None:
                raise InvalidInputError(f"suite {suite.ref} has no baseline check")
            if settings.margin > paired.margin:
                raise InvalidInputError(
                    f"margin must be at most {paired.margin} (the suite)."
                    " A higher value would loosen the gate"
                )

        for name in Suite.OPTIONAL:
            own, added = getattr(suite, name), getattr(settings, name)
            if own and added and added.min_ci_lower < own.min_ci_lower:
                raise InvalidInputError(
                    f"{name} must be at least {own.min_ci_lower} (the suite)."
                    " A lower value would loosen the gate"
                )

    @staticmethod
    def _check_judge(agent: AgentRow, settings: GateSettings) -> None:
        """A new judge needs a test against a person. One that is in the
        settings already stays, so an old agent keeps its gate."""
        if settings.judge is None:
            return
        before = GateSettings.model_validate(agent.gate_settings or {}).judge
        if before is not None and (before.model, before.question) == (
            settings.judge.model,
            settings.judge.question,
        ):
            return
        agreement = settings.judge_agreement
        problem = (
            agreement.problem(settings.judge)
            if agreement
            else "compare the judge with your own opinion first"
        )
        if problem:
            raise InvalidInputError(problem)

    @staticmethod
    async def _check_service(
        session: AsyncSession, agent: AgentRow, settings: GateSettings
    ) -> None:
        if settings.service is None:
            return
        found = await session.scalar(
            select(CheckServiceRow.id).where(
                CheckServiceRow.project_id == agent.project_id,
                CheckServiceRow.name == settings.service.name,
                CheckServiceRow.archived_at.is_(None),
            )
        )
        if found is None:
            raise InvalidInputError(
                f"the project has no check service '{settings.service.name}'"
            )

    async def _dataset(
        self, session: AsyncSession, version_id: int, agent: AgentRow
    ) -> tuple[AssetVersionRow, AssetRow]:
        """A dataset version of the agent's own project."""
        version = await session.get(AssetVersionRow, version_id)
        asset = await session.get(AssetRow, version.asset_id) if version else None
        if (
            version is None
            or asset is None
            or asset.kind != "dataset"
            or asset.project_id != agent.project_id
        ):
            raise InvalidInputError(f"dataset version {version_id} does not exist")
        return version, asset

    @staticmethod
    def _lacks(suite: Suite, chosen: tuple[AssetVersionRow, AssetRow]) -> str | None:
        """The fields that the gate reads and the dataset does not have. A
        new version of the agent can read other fields than the last one."""
        version, asset = chosen
        missing = [
            name
            for name in SuiteStore.required_fields(suite)
            if name not in version.fields
        ]
        if not missing:
            return None
        return (
            f"{asset.name}@{version.number} has no field {', '.join(missing)},"
            f" which suite {suite.ref} needs. Rename the column, or choose"
            " another gate on the Settings tab"
        )

    def _rows(self, version: AssetVersionRow) -> list[dict[str, Any]]:
        content = self._files.read(version.sha256, MediaType.JSONL)
        return UploadRules().parse_jsonl(content)

    async def check_questions(
        self,
        session: AsyncSession,
        agent: AgentRow,
        suite: Suite,
        *versions: VersionSpec | None,
    ) -> None:
        """Before a gate: its calls would be for nothing with too few
        questions, with questions that contradict each other, or without a
        field that a prompt of the ``versions`` uses."""
        settings = GateSettings.model_validate(agent.gate_settings or {})
        chosen = await self._chosen(session, settings, agent)
        if chosen is None:
            return
        version, asset = chosen
        rows = self._rows(version)
        rules = [FieldRule.model_validate(rule) for rule in asset.field_rules or []]
        if misfit := FieldCheck(rules).problem(rows):
            raise InvalidInputError(
                f"{asset.name}@{version.number} does not fit its fields: {misfit}",
                details=misfit.details,
            )
        check = QuestionCheck(suite, rows)
        fields = {
            name for spec in versions if spec for name in self._inputs(suite, spec)
        }
        if problem := check.wrong() or check.too_few() or check.lacks(fields):
            raise InvalidInputError(problem)

    @staticmethod
    def _inputs(suite: Suite, spec: VersionSpec) -> list[str]:
        """The prompt of a code reviewer is a set of rules, not a question."""
        return [] if suite.review else spec.flow().inputs()

    async def _view(self, session: AsyncSession, agent: AgentRow) -> GateSettingsView:
        suite = await self._suite(session, agent, self.suite_name(agent))
        settings = GateSettings.model_validate(agent.gate_settings or {})
        used = SuiteStore.resolve(suite, settings, None)
        dataset, rows, samples = None, None, None
        warnings: list[str] = []
        chosen = await self._chosen(session, settings, agent)
        if chosen is not None:
            version, asset = chosen
            dataset, rows = f"{asset.name}@{version.number}", version.rows
            check = QuestionCheck(used, self._rows(version))
            samples = check.samples()
            warnings = check.uneven()
            if wrong := self._lacks(suite, chosen) or check.wrong():
                warnings.insert(0, wrong)
            if used.review and (few := check.too_few()):
                # The page compares the lines only, not the pieces of code.
                warnings.append(few)
            if settings.dataset:
                dataset += " (the official version, else the latest)"
        latency = suite.checks.latency
        return GateSettingsView(
            suite=suite.ref,
            settings=settings,
            suite_rates={
                name: getattr(suite.checks, name).min_ci_lower
                for name in suite.checks.RATES
                if getattr(suite.checks, name) is not None
            },
            suite_p95_max_s=latency.p95_max_s if latency else None,
            suite_margin=(
                suite.checks.vs_baseline.margin if suite.checks.vs_baseline else None
            ),
            suite_judge=suite.judge,
            suite_service=suite.service,
            required_fields=SuiteStore.required_fields(suite),
            dataset=dataset,
            dataset_rows=rows,
            dataset_samples=samples,
            dataset_warnings=warnings,
            counts_lines=suite.review,
            min_rows=used.least_samples(),
            strictest=max(used.rate_limits().values(), default=0.0),
        )
