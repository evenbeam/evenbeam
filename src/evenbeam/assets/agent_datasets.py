"""The datasets of one agent: which versions its gates read, with what
result."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from evenbeam.agents import RegistryService
from evenbeam.auth import AccessPolicy, Principal
from evenbeam.db import Database
from evenbeam.db.tables import (
    AgentRow,
    AgentVersionRow,
    AssetRow,
    AssetVersionRow,
    GateRunRow,
)
from evenbeam.gates.models import GateSettings
from evenbeam.gates.settings import GateSettingsService
from evenbeam.gates.suites import SuiteStore
from evenbeam.projects import ProjectScope

from .models import (
    AgentDatasets,
    AgentDatasetUse,
    AssetKind,
    DatasetSource,
)


class AgentDatasetService:
    """The source is the gate record (``resolved.dataset_sha256``): no
    table of its own."""

    def __init__(
        self,
        database: Database,
        policy: AccessPolicy,
        settings: GateSettingsService,
        suites: SuiteStore,
    ) -> None:
        self._database = database
        self._scope = ProjectScope(policy)
        self._settings = settings
        self._suites = suites

    async def of_agent(
        self, principal: Principal, project: str | None, agent_slug: str
    ) -> AgentDatasets:
        async with self._database.session() as session:
            row = await self._scope.require(
                session, principal, project, "agent.read", write=False
            )
            agent = await RegistryService.find_agent(session, row, agent_slug)
            suite_name = GateSettingsService.suite_name(agent)
            current = await self._settings.dataset(session, agent)
            uses = await self._uses(session, agent)
            shas = set(uses) | ({current} if current else set())
            used = GateSettings.model_validate(agent.gate_settings or {})
            uploaded = await self._uploaded(session, agent, shas, used)
            base = await self._settings.library.load(session, row.id, suite_name)
            default_sha = self._suites.dataset_sha256(base)
            versions = [
                self._use(
                    sha,
                    uses.get(sha, []),
                    uploaded.get(sha),
                    sha == current,
                    base.dataset.path if sha == default_sha else None,
                )
                for sha in shas
            ]
        versions.sort(key=self._order)
        return AgentDatasets(
            agent=agent_slug,
            project=row.slug,
            suite=suite_name,
            min_rows=SuiteStore.resolve(base, used, None).least_samples(),
            versions=versions,
        )

    @staticmethod
    async def _uses(
        session: AsyncSession, agent: AgentRow
    ) -> dict[str, list[GateRunRow]]:
        """sha256 -> the agent's gate runs that read it, newest first."""
        rows = await session.scalars(
            select(GateRunRow)
            .join(AgentVersionRow, AgentVersionRow.id == GateRunRow.agent_version_id)
            .where(AgentVersionRow.agent_id == agent.id)
            .order_by(GateRunRow.created_at.desc(), GateRunRow.id.desc())
        )
        uses: dict[str, list[GateRunRow]] = {}
        for gate in rows:
            sha = (gate.resolved or {}).get("dataset_sha256")
            if sha:
                uses.setdefault(sha, []).append(gate)
        return uses

    @staticmethod
    async def _uploaded(
        session: AsyncSession, agent: AgentRow, shas: set[str], used: GateSettings
    ) -> dict[str, tuple[AssetVersionRow, str]]:
        """sha256 -> a dataset version of the agent's project with that content,
        and the dataset name: the one that the settings name, else the first."""
        if not shas:
            return {}
        rows = await session.execute(
            select(AssetVersionRow, AssetRow.name)
            .join(AssetRow, AssetRow.id == AssetVersionRow.asset_id)
            .where(
                AssetRow.project_id == agent.project_id,
                AssetRow.kind == AssetKind.DATASET.value,
                AssetVersionRow.sha256.in_(shas),
            )
            .order_by(AssetVersionRow.id)
        )
        found: dict[str, tuple[AssetVersionRow, str]] = {}
        for version, name in rows.tuples():
            named = name == used.dataset or version.id == used.dataset_version_id
            if named or version.sha256 not in found:
                found[version.sha256] = (version, name)
        return found

    @staticmethod
    def _order(use: AgentDatasetUse) -> tuple[bool, float]:
        """The current dataset first, then the most recently gated."""
        return not use.current, -(use.last_at.timestamp() if use.last_at else 0.0)

    @staticmethod
    def _use(
        sha: str,
        gates: list[GateRunRow],
        uploaded: tuple[AssetVersionRow, str] | None,
        current: bool,
        suite_path: str | None,
    ) -> AgentDatasetUse:
        last = gates[0] if gates else None
        if uploaded is not None:
            version, name = uploaded
            source, label = DatasetSource.UPLOADED, f"{name}@{version.number}"
            asset_id, number, rows = version.asset_id, version.number, version.rows
        else:
            source = DatasetSource.SUITE if suite_path else DatasetSource.UPLOADED
            label = suite_path or f"sha256:{sha[:12]}"
            asset_id = number = rows = None
        return AgentDatasetUse(
            sha256=sha,
            source=source,
            label=label,
            asset_id=asset_id,
            number=number,
            rows=rows,
            current=current,
            gates=len(gates),
            last_gate_id=last.id if last else None,
            last_verdict=last.verdict if last else None,
            last_at=last.created_at if last else None,
        )
