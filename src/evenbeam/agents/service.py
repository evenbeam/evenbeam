"""The agent registry: teams, members, agents, versions and their stages."""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import ClassVar

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from evenbeam.assets.own_data import OwnData
from evenbeam.assets.refs import AssetRefs
from evenbeam.audit import AuditLog
from evenbeam.auth import AccessPolicy, Confirmation, Principal, Role
from evenbeam.db import Database
from evenbeam.db.personal import PersonalProject
from evenbeam.db.tables import (
    AgentRow,
    AgentVersionRow,
    AssetRow,
    AssetVersionRow,
    AuditRow,
    GateRunRow,
    MembershipRow,
    ProjectMemberRow,
    ProjectRow,
    PromptRow,
    PromptVersionRow,
    TeamRow,
    UserRow,
)
from evenbeam.errors import (
    ConflictError,
    ForbiddenError,
    InvalidInputError,
    NotFoundError,
)
from evenbeam.flow import ModelStep, SearchStep
from evenbeam.projects import ProjectScope
from evenbeam.prompt_library import PromptLibrary
from evenbeam.save_order import SaveOrder

from .evidence import ReleaseEvidence
from .models import (
    AgentCreate,
    AgentRecord,
    AgentType,
    AgentUpdate,
    Decision,
    Stage,
    StageChange,
    TeamCreate,
    TeamRecord,
    TeamUpdate,
    VersionCreated,
    VersionRecord,
    VersionSpec,
)
from .prompt_numbers import PromptNumbers
from .spec_rules import SpecRules
from .watcher import StageWatcher


class RegistryService:
    # Allowed stage changes. Any stage except retired may go to retired. A
    # retired version goes back to production only when it was there before
    # (a rollback).
    TRANSITIONS: ClassVar[dict[Stage, frozenset[Stage]]] = {
        Stage.DEV: frozenset({Stage.CANDIDATE, Stage.RETIRED}),
        Stage.CANDIDATE: frozenset({Stage.PRODUCTION, Stage.DEV, Stage.RETIRED}),
        Stage.PRODUCTION: frozenset({Stage.RETIRED}),
        Stage.RETIRED: frozenset({Stage.PRODUCTION}),
    }
    PERMISSION: ClassVar[dict[Stage, str]] = {
        Stage.DEV: "version.stage_candidate",
        Stage.CANDIDATE: "version.stage_candidate",
        Stage.PRODUCTION: "version.promote",
        Stage.RETIRED: "version.retire",
    }

    # The types with a test suite. Old agents of the others stay readable.
    WITH_GATE: ClassVar[frozenset[AgentType]] = frozenset(
        {AgentType.CHAT, AgentType.CODE, AgentType.EXTRACTION, AgentType.RAG}
    )
    # Audit actions of a stage change; the latest one is the decision.
    STAGE_ACTIONS: ClassVar[tuple[str, ...]] = (
        "version.stage",
        "version.gate_override",
        "version.rollback",
    )

    def __init__(
        self, database: Database, policy: AccessPolicy, evidence: ReleaseEvidence
    ) -> None:
        self._database = database
        self._policy = policy
        self._evidence = evidence
        self.scope = ProjectScope(policy)
        # Told after a stage change is saved.
        self.watcher: StageWatcher | None = None
        # The model names that the gateway serves; None: it does not answer.
        self.models: Callable[[], Awaitable[set[str] | None]] | None = None

    # ------------------------------------------------------------- teams

    async def create_team(self, principal: Principal, body: TeamCreate) -> TeamRecord:
        self._policy.require(principal, "team.create")
        async with self._database.session() as session, session.begin():
            team = TeamRow(slug=body.slug, name=body.name, created_at=self._now())
            session.add(team)
            try:
                await session.flush()
            except IntegrityError:
                raise ConflictError(f"team '{body.slug}' exists") from None
            # Each team starts with one project, named like the team.
            session.add(
                ProjectRow(
                    slug=await PersonalProject.free_slug(session, body.slug),
                    name=body.name,
                    description="",
                    team_id=team.id,
                    created_at=self._now(),
                )
            )
            if body.lead is not None:
                user = await self.find_user(session, body.lead)
                session.add(
                    MembershipRow(
                        team_id=team.id, user_id=user.id, role=Role.LEAD.value
                    )
                )
            AuditLog.add(
                session,
                principal.user_id,
                "team.create",
                f"team:{body.slug}",
                detail={"lead": body.lead} if body.lead else {},
            )
            await session.flush()
            return await self._team_record(session, team)

    async def update_team(
        self, principal: Principal, team_slug: str, body: TeamUpdate
    ) -> TeamRecord:
        self._policy.require(principal, "team.update", team_slug)
        async with self._database.session() as session, session.begin():
            team = await self.find_team(session, team_slug)
            change = {
                name: value
                for name, value in body.model_dump(exclude_none=True).items()
                if getattr(team, name) != value
            }
            for name, value in change.items():
                setattr(team, name, value)
            if change:
                AuditLog.add(
                    session,
                    principal.user_id,
                    "team.update",
                    f"team:{team_slug}",
                    detail=change,
                )
            return await self._team_record(session, team)

    async def list_teams(self, principal: Principal) -> list[TeamRecord]:
        async with self._database.session() as session:
            teams = await session.scalars(
                select(TeamRow)
                .where(TeamRow.archived_at.is_(None))
                .order_by(TeamRow.slug)
            )
            visible = [
                team
                for team in teams
                if self._policy.allows(principal, "team.read", team.slug)
            ]
            return [await self._team_record(session, team) for team in visible]

    async def set_member(
        self, principal: Principal, team_slug: str, username: str, role: str
    ) -> TeamRecord:
        self._policy.require(principal, "team.members", team_slug)
        async with self._database.session() as session, session.begin():
            team = await self.find_team(session, team_slug)
            user = await self.find_user(session, username)
            membership = await session.scalar(
                select(MembershipRow).where(
                    MembershipRow.team_id == team.id, MembershipRow.user_id == user.id
                )
            )
            if membership is None:
                session.add(MembershipRow(team_id=team.id, user_id=user.id, role=role))
            else:
                if role != Role.LEAD.value:
                    await self._keep_a_lead(session, team, membership)
                membership.role = role
            AuditLog.add(
                session,
                principal.user_id,
                "team.member_set",
                f"team:{team_slug}",
                detail={"user": username, "role": role},
            )
            await session.flush()
            return await self._team_record(session, team)

    async def remove_member(
        self, principal: Principal, team_slug: str, username: str
    ) -> None:
        self._policy.require(principal, "team.members", team_slug)
        async with self._database.session() as session, session.begin():
            team = await self.find_team(session, team_slug)
            user = await self.find_user(session, username)
            membership = await session.scalar(
                select(MembershipRow).where(
                    MembershipRow.team_id == team.id, MembershipRow.user_id == user.id
                )
            )
            if membership is None:
                raise NotFoundError(f"'{username}' is not in team '{team_slug}'")
            await self._keep_a_lead(session, team, membership)
            await session.delete(membership)
            projects = select(ProjectRow.id).where(ProjectRow.team_id == team.id)
            await session.execute(
                update(AgentRow)
                .where(AgentRow.project_id.in_(projects), AgentRow.owner_id == user.id)
                .values(owner_id=principal.user_id)
            )
            # Out of the team: out of every project of the team at once.
            await session.execute(
                delete(ProjectMemberRow).where(
                    ProjectMemberRow.user_id == user.id,
                    ProjectMemberRow.project_id.in_(
                        select(ProjectRow.id).where(ProjectRow.team_id == team.id)
                    ),
                )
            )
            AuditLog.add(
                session,
                principal.user_id,
                "team.member_remove",
                f"team:{team_slug}",
                detail={"user": username},
            )

    @staticmethod
    async def _keep_a_lead(
        session: AsyncSession, team: TeamRow, membership: MembershipRow
    ) -> None:
        """A team with a lead keeps one: without a lead nobody can manage the
        members, and when everyone leaves, nobody sees the team's projects."""
        if membership.role != Role.LEAD.value:
            return
        # Two leads who leave at the same moment: the second one waits here.
        await session.execute(
            select(TeamRow.id).where(TeamRow.id == team.id).with_for_update()
        )
        leads = await session.scalar(
            select(func.count())
            .select_from(MembershipRow)
            .join(UserRow, UserRow.id == MembershipRow.user_id)
            .where(
                MembershipRow.team_id == team.id,
                MembershipRow.role == Role.LEAD.value,
                UserRow.is_active.is_(True),
            )
        )
        if leads <= 1:
            raise ConflictError(
                f"team '{team.slug}' needs a lead. Make another member lead first"
            )

    # ------------------------------------------------------------ agents
    # ``project``: a project slug; None is the user's personal project.

    async def project_of_team(
        self, principal: Principal, team_slug: str, project: str | None
    ) -> str:
        """The project slug behind the old ``/teams/{team}/agents`` address."""
        async with self._database.session() as session:
            row = await self.scope.for_team(session, principal, team_slug, project)
            return row.slug

    async def create_agent(
        self, principal: Principal, project: str | None, body: AgentCreate
    ) -> AgentRecord:
        async with self._database.session() as session, session.begin():
            row = await self.scope.require(session, principal, project, "agent.create")
            # Read before the flush: a failed flush expires the row.
            project_slug = row.slug
            owner = await self.find_user(session, body.owner) if body.owner else None
            if body.type not in self.WITH_GATE:
                raise InvalidInputError(
                    f"an agent of type '{body.type.value}' has no gate yet, so it"
                    " could never go live. Choose another type"
                )
            agent = AgentRow(
                project_id=row.id,
                slug=body.slug,
                type=body.type.value,
                description=body.description,
                owner_id=owner.id if owner else principal.user_id,
                on_call=body.on_call,
                created_at=self._now(),
            )
            session.add(agent)
            try:
                await session.flush()
            except IntegrityError:
                raise ConflictError(
                    f"agent '{project_slug}/{body.slug}' exists"
                ) from None
            AuditLog.add(
                session,
                principal.user_id,
                "agent.create",
                f"agent:{row.slug}/{body.slug}",
                detail={"type": body.type.value},
                project_id=row.id,
            )
            return await self._agent_record(session, row, agent)

    async def update_agent(
        self,
        principal: Principal,
        project: str | None,
        agent_slug: str,
        body: AgentUpdate,
    ) -> AgentRecord:
        """The owner, the on-call contact and the description."""
        async with self._database.session() as session, session.begin():
            row = await self.scope.require(session, principal, project, "agent.update")
            agent = await self.find_agent(session, row, agent_slug)
            self.scope.check_open(f"agent '{agent_slug}'", agent.archived_at)
            change = body.model_dump(exclude_none=True, exclude={"owner"})
            for name, value in change.items():
                setattr(agent, name, value)
            if body.owner is not None:
                owner = await self.find_user(session, body.owner)
                if not owner.is_active:
                    raise InvalidInputError(f"the account '{body.owner}' is closed")
                agent.owner_id = owner.id
                change["owner"] = body.owner
            if change:
                AuditLog.add(
                    session,
                    principal.user_id,
                    "agent.update",
                    f"agent:{row.slug}/{agent_slug}",
                    detail=change,
                    project_id=row.id,
                )
            return await self._agent_record(session, row, agent)

    async def list_agents(
        self, principal: Principal, project: str | None
    ) -> list[AgentRecord]:
        """The agents of one project; ``*`` or None: of every project the
        user may read."""
        async with self._database.session() as session:
            ids = await self.scope.ids(session, principal, project)
            rows = await session.execute(
                select(ProjectRow, AgentRow)
                .join(AgentRow, AgentRow.project_id == ProjectRow.id)
                .where(ProjectRow.id.in_(ids), AgentRow.archived_at.is_(None))
                .order_by(ProjectRow.slug, AgentRow.slug)
            )
            found = rows.tuples().all()
            teams = await ProjectScope.teams_of(session, [row for row, _ in found])
            return await self._agent_records(
                session,
                [
                    (row, agent, teams[row.id])
                    for row, agent in found
                    if self.scope.allows(principal, row, teams[row.id], "agent.read")
                ],
            )

    async def get_agent(
        self, principal: Principal, project: str | None, agent_slug: str
    ) -> AgentRecord:
        async with self._database.session() as session:
            row, agent = await self.agent_in(
                session, principal, project, agent_slug, "agent.read"
            )
            return await self._agent_record(session, row, agent)

    async def agent_in(
        self,
        session: AsyncSession,
        principal: Principal,
        project: str | None,
        agent_slug: str,
        permission: str,
        write: bool = False,
    ) -> tuple[ProjectRow, AgentRow]:
        """The project and the agent, when the principal has ``permission``."""
        row = await self.scope.require(session, principal, project, permission, write)
        agent = await self.find_agent(session, row, agent_slug)
        if write:
            self.scope.check_open(f"agent '{agent_slug}'", agent.archived_at)
        return row, agent

    # ---------------------------------------------------------- versions

    async def create_version(
        self,
        principal: Principal,
        project: str | None,
        agent_slug: str,
        spec: VersionSpec,
        label: str = "",
        known_version: int | None = None,
    ) -> VersionCreated:
        """A new dev version, or the existing one with the same content hash."""
        models = await self.models() if self.models is not None else None
        async with self._database.session() as session, session.begin():
            row, agent = await self.agent_in(
                session, principal, project, agent_slug, "version.create", write=True
            )
            await self._lock(session, agent)
            SpecRules.check(spec, models, agent.type)
            await self._check_refs(session, agent, spec)
            if "version" not in spec.prompt.model_fields_set:
                number = await PromptNumbers(session, agent).next(spec.prompt)
                spec.prompt.version = str(number)
            content_hash = spec.content_hash()
            existing = await session.scalar(
                select(AgentVersionRow).where(
                    AgentVersionRow.agent_id == agent.id,
                    AgentVersionRow.content_hash == content_hash,
                )
            )
            if existing is not None:
                record = await self._version_record(session, row, agent, existing)
                return VersionCreated(created=False, **record.model_dump())
            number = (
                await session.scalar(
                    select(func.max(AgentVersionRow.number)).where(
                        AgentVersionRow.agent_id == agent.id
                    )
                )
                or 0
            ) + 1
            SaveOrder.check(number - 1, known_version)
            version = AgentVersionRow(
                agent_id=agent.id,
                number=number,
                content_hash=content_hash,
                spec=spec.model_dump(mode="json"),
                stage=Stage.DEV.value,
                label=label.strip(),
                created_by=principal.user_id,
                created_at=self._now(),
            )
            session.add(version)
            await session.flush()
            await self._keep_prompts(session, principal, agent, spec)
            ref = self.ref(row.slug, agent_slug, number)
            AuditLog.add(
                session,
                principal.user_id,
                "version.create",
                f"version:{ref}",
                detail={"content_hash": content_hash},
                project_id=row.id,
            )
            record = await self._version_record(session, row, agent, version)
            return VersionCreated(created=True, **record.model_dump())

    @staticmethod
    async def _keep_prompts(
        session: AsyncSession, principal: Principal, agent: AgentRow, spec: VersionSpec
    ) -> None:
        """The prompts of a version are in the prompts of the project."""
        library = PromptLibrary(session, agent.project_id, principal.user_id)
        prompt = spec.prompt
        await library.keep(prompt.name, prompt.system, prompt.template, prompt.version)
        for step in spec.steps or []:
            if isinstance(step, ModelStep):
                name = f"{agent.slug}.{step.name}"
                await library.keep(name, step.system, step.template)

    async def list_versions(
        self, principal: Principal, project: str | None, agent_slug: str
    ) -> list[VersionRecord]:
        async with self._database.session() as session:
            row, agent = await self.agent_in(
                session, principal, project, agent_slug, "version.read"
            )
            versions = await session.scalars(
                select(AgentVersionRow)
                .where(AgentVersionRow.agent_id == agent.id)
                .order_by(AgentVersionRow.number.desc())
            )
            return await self._version_records(session, row, agent, list(versions))

    async def get_version(
        self, principal: Principal, project: str | None, agent_slug: str, number: int
    ) -> VersionRecord:
        async with self._database.session() as session:
            row, agent = await self.agent_in(
                session, principal, project, agent_slug, "version.read"
            )
            version = await self.find_version(session, agent, number)
            return await self._version_record(session, row, agent, version)

    async def change_stage(
        self,
        principal: Principal,
        project: str | None,
        agent_slug: str,
        number: int,
        change: StageChange,
    ) -> VersionRecord:
        record = await self._change_stage(
            principal, project, agent_slug, number, change
        )
        if self.watcher is not None:
            await self.watcher.stage_changed(record.ref, principal.username)
        return record

    async def _change_stage(
        self,
        principal: Principal,
        project: str | None,
        agent_slug: str,
        number: int,
        change: StageChange,
    ) -> VersionRecord:
        async with self._database.session() as session, session.begin():
            row, agent = await self.agent_in(
                session,
                principal,
                project,
                agent_slug,
                self.PERMISSION[change.stage],
                write=True,
            )
            await self._lock(session, agent)
            version = await self.find_version(session, agent, number)
            current = Stage(version.stage)
            ref = self.ref(row.slug, agent_slug, number)
            if change.stage not in self.TRANSITIONS[current]:
                raise ConflictError(
                    f"{ref}: {current.value} cannot change to {change.stage.value}"
                )
            action = "version.stage"
            if change.stage is Stage.PRODUCTION:
                rollback = current is Stage.RETIRED
                if rollback:
                    action = "version.rollback"
                    await self._check_rollback(session, ref, change)
                needs_gate = not rollback or await self._rollback_needs_gate(
                    session, row
                )
                if needs_gate and await self._check_gate(
                    session, principal, agent, version, ref, change
                ):
                    action = "version.gate_override"
                await self._retire_production(
                    session,
                    principal,
                    agent,
                    row.slug,
                    (
                        f"rolled back to v{number}"
                        if rollback
                        else "replaced by a new production version"
                    ),
                )
            version.stage = change.stage.value
            AuditLog.add(
                session,
                principal.user_id,
                action,
                f"version:{ref}",
                reason=change.reason,
                detail={"from": current.value, "to": change.stage.value},
                project_id=row.id,
            )
            await session.flush()
            return await self._version_record(session, row, agent, version)

    # ----------------------------------------------------------- helpers

    @classmethod
    async def _check_refs(
        cls, session: AsyncSession, agent: AgentRow, spec: VersionSpec
    ) -> None:
        """The saved prompt and the corpus of a spec are in the agent's project."""
        if spec.prompt_ref is not None:
            found = await session.scalar(
                select(PromptVersionRow.id)
                .join(PromptRow, PromptRow.id == PromptVersionRow.prompt_id)
                .where(
                    PromptVersionRow.id == spec.prompt_ref,
                    PromptRow.project_id == agent.project_id,
                )
            )
            if found is None:
                raise InvalidInputError(
                    f"prompt_ref {spec.prompt_ref}: no such saved prompt version"
                )
        for ref in cls._corpora(spec):
            if AssetRefs.is_sha256(ref):
                found = await session.scalar(
                    select(AssetVersionRow.id)
                    .join(AssetRow, AssetRow.id == AssetVersionRow.asset_id)
                    .where(
                        AssetVersionRow.sha256 == ref,
                        AssetRow.kind == "corpus",
                        AssetRow.project_id == agent.project_id,
                    )
                    .limit(1)
                )
                if found is None:
                    raise InvalidInputError(
                        f"corpus_ref {ref[:12]}: no such corpus version"
                    )
            elif (
                await AssetRefs.current(session, agent.project_id, "corpus", ref)
                is None
            ):
                raise InvalidInputError(
                    f"corpus_ref {ref}: the project has no such corpus"
                )

    @staticmethod
    def _corpora(spec: VersionSpec) -> list[str]:
        refs = [
            step.corpus_ref for step in spec.steps or [] if isinstance(step, SearchStep)
        ]
        return [*refs, spec.corpus_ref] if spec.corpus_ref else refs

    @staticmethod
    def _decision(row: AuditRow, actor: str | None) -> Decision:
        return Decision(
            stage=Stage(row.detail["to"]),
            by=actor,
            at=row.at,
            reason=row.reason,
            override=row.action == "version.gate_override",
        )

    @staticmethod
    def ref(project: str, agent: str, number: int) -> str:
        return f"{project}/{agent}@v{number}"

    @classmethod
    async def _was_production(cls, session: AsyncSession, ref: str) -> bool:
        details = await session.scalars(
            select(AuditRow.detail).where(
                AuditRow.target == f"version:{ref}",
                AuditRow.action.in_(cls.STAGE_ACTIONS),
            )
        )
        return any(detail.get("to") == Stage.PRODUCTION.value for detail in details)

    async def _check_rollback(
        self, session: AsyncSession, ref: str, change: StageChange
    ) -> None:
        if not await self._was_production(session, ref):
            raise ConflictError(
                f"{ref}: was never in production. A rollback needs a version that was"
            )
        if not change.reason.strip():
            raise ConflictError(f"{ref}: a rollback needs a reason")

    @staticmethod
    async def _rollback_needs_gate(session: AsyncSession, project: ProjectRow) -> bool:
        """The choice of the team lead; a personal project needs no gate."""
        if project.team_id is None:
            return False
        team = await session.get(TeamRow, project.team_id)
        return team is not None and team.rollback_needs_gate

    async def _check_gate(
        self,
        session: AsyncSession,
        principal: Principal,
        agent: AgentRow,
        row: AgentVersionRow,
        ref: str,
        change: StageChange,
    ) -> bool:
        """Production needs a PASS that is still true for this version.
        Returns True when somebody overrides a missing one."""
        missing = await self._evidence.missing(session, agent, row)
        if missing is None:
            return False
        if not self._policy.allows(principal, "gate.override", None):
            raise ForbiddenError(
                f"{ref}: {missing}. Production needs a PASS of the agent's own gate"
            )
        Confirmation.require(principal)
        if not change.reason.strip():
            raise ConflictError(f"{ref}: a gate override needs a reason")
        return True

    async def _retire_production(
        self,
        session: AsyncSession,
        principal: Principal,
        agent: AgentRow,
        project_slug: str,
        reason: str,
    ) -> None:
        current = await session.scalars(
            select(AgentVersionRow).where(
                AgentVersionRow.agent_id == agent.id,
                AgentVersionRow.stage == Stage.PRODUCTION.value,
            )
        )
        for previous in current:
            previous.stage = Stage.RETIRED.value
            AuditLog.add(
                session,
                principal.user_id,
                "version.stage",
                f"version:{self.ref(project_slug, agent.slug, previous.number)}",
                reason=reason,
                detail={"from": "production", "to": "retired"},
                project_id=agent.project_id,
            )
        # The database allows one live version: this one leaves first.
        await session.flush()

    @staticmethod
    async def _lock(session: AsyncSession, agent: AgentRow) -> None:
        """Two people cannot change the versions of one agent at a time: the
        second waits and then sees what the first did."""
        await session.execute(
            select(AgentRow.id).where(AgentRow.id == agent.id).with_for_update()
        )

    @staticmethod
    async def last_gate(session: AsyncSession, version_id: int) -> str | None:
        return await session.scalar(
            select(GateRunRow.verdict)
            .where(
                GateRunRow.agent_version_id == version_id,
                GateRunRow.verdict.is_not(None),
                # A stopped gate says nothing about the version.
                GateRunRow.verdict != "STOPPED",
                OwnData.of_gate(),
            )
            .order_by(GateRunRow.created_at.desc(), GateRunRow.id.desc())
            .limit(1)
        )

    @staticmethod
    async def find_team(session: AsyncSession, slug: str) -> TeamRow:
        team = await session.scalar(select(TeamRow).where(TeamRow.slug == slug))
        if team is None:
            raise NotFoundError(f"team '{slug}' does not exist")
        return team

    @staticmethod
    async def find_user(session: AsyncSession, username: str) -> UserRow:
        user = await session.scalar(select(UserRow).where(UserRow.username == username))
        if user is None:
            raise NotFoundError(f"user '{username}' does not exist")
        return user

    @staticmethod
    async def find_agent(
        session: AsyncSession, project: ProjectRow, slug: str
    ) -> AgentRow:
        agent = await session.scalar(
            select(AgentRow).where(
                AgentRow.project_id == project.id, AgentRow.slug == slug
            )
        )
        if agent is None:
            raise NotFoundError(f"agent '{project.slug}/{slug}' does not exist")
        return agent

    @staticmethod
    async def find_version(
        session: AsyncSession, agent: AgentRow, number: int
    ) -> AgentVersionRow:
        row = await session.scalar(
            select(AgentVersionRow).where(
                AgentVersionRow.agent_id == agent.id, AgentVersionRow.number == number
            )
        )
        if row is None:
            raise NotFoundError(f"agent '{agent.slug}' has no version {number}")
        return row

    @staticmethod
    async def _team_record(session: AsyncSession, team: TeamRow) -> TeamRecord:
        members = await session.execute(
            select(UserRow.username, MembershipRow.role)
            .join(UserRow, UserRow.id == MembershipRow.user_id)
            .where(MembershipRow.team_id == team.id)
            .order_by(UserRow.username)
        )
        return TeamRecord(
            slug=team.slug,
            name=team.name,
            rollback_needs_gate=team.rollback_needs_gate,
            members=dict(members.tuples().all()),
        )

    @classmethod
    async def _agent_record(
        cls, session: AsyncSession, project: ProjectRow, agent: AgentRow
    ) -> AgentRecord:
        team = await ProjectScope.team_of(session, project)
        return (await cls._agent_records(session, [(project, agent, team)]))[0]

    @staticmethod
    async def _agent_records(
        session: AsyncSession, found: list[tuple[ProjectRow, AgentRow, str | None]]
    ) -> list[AgentRecord]:
        """Two queries, however many agents there are."""
        owners = await session.execute(
            select(UserRow.id, UserRow.username).where(
                UserRow.id.in_({agent.owner_id for _, agent, _ in found})
            )
        )
        names = dict(owners.tuples().all())
        numbers = await session.execute(
            select(
                AgentVersionRow.agent_id, AgentVersionRow.number, AgentVersionRow.stage
            ).where(AgentVersionRow.agent_id.in_([agent.id for _, agent, _ in found]))
        )
        stages: dict[int, dict[int, str]] = {}
        for agent_id, number, stage in numbers.tuples():
            stages.setdefault(agent_id, {})[number] = stage
        return [
            AgentRecord(
                project=project.slug,
                team=team,
                slug=agent.slug,
                type=AgentType(agent.type),
                description=agent.description,
                owner=names.get(agent.owner_id or 0),
                on_call=agent.on_call,
                production=next(
                    (
                        number
                        for number, stage in stages.get(agent.id, {}).items()
                        if stage == Stage.PRODUCTION.value
                    ),
                    None,
                ),
                latest=max(stages.get(agent.id, {}), default=None),
            )
            for project, agent, team in found
        ]

    async def _version_record(
        self,
        session: AsyncSession,
        project: ProjectRow,
        agent: AgentRow,
        row: AgentVersionRow,
    ) -> VersionRecord:
        return (await self._version_records(session, project, agent, [row]))[0]

    async def _version_records(
        self,
        session: AsyncSession,
        project: ProjectRow,
        agent: AgentRow,
        rows: list[AgentVersionRow],
    ) -> list[VersionRecord]:
        """Three queries, however many versions there are."""
        refs = {row.id: self.ref(project.slug, agent.slug, row.number) for row in rows}
        audits = await session.scalars(
            select(AuditRow)
            .where(
                AuditRow.target.in_([f"version:{ref}" for ref in refs.values()]),
                AuditRow.action.in_(self.STAGE_ACTIONS),
            )
            .order_by(AuditRow.at, AuditRow.id)
        )
        moves: dict[str, list[AuditRow]] = {}
        for audit in audits:
            moves.setdefault(audit.target, []).append(audit)
        people = {row.created_by for row in rows} | {
            audit.actor_id for audits_of in moves.values() for audit in audits_of
        }
        found = await session.execute(
            select(UserRow.id, UserRow.username).where(UserRow.id.in_(people - {None}))
        )
        names = dict(found.tuples().all())
        verdicts = await self._last_gates(session, [row.id for row in rows])
        records = []
        for row in rows:
            history = moves.get(f"version:{refs[row.id]}", [])
            records.append(
                VersionRecord(
                    ref=refs[row.id],
                    number=row.number,
                    content_hash=row.content_hash,
                    stage=Stage(row.stage),
                    spec=VersionSpec.model_validate(row.spec),
                    created_by=names.get(row.created_by),
                    created_at=row.created_at,
                    label=row.label,
                    last_gate=verdicts.get(row.id),
                    decision=(
                        self._decision(history[-1], names.get(history[-1].actor_id))
                        if history
                        else None
                    ),
                    can_roll_back=row.stage == Stage.RETIRED.value
                    and any(
                        audit.detail.get("to") == Stage.PRODUCTION.value
                        for audit in history
                    ),
                )
            )
        return records

    @staticmethod
    async def _last_gates(
        session: AsyncSession, version_ids: list[int]
    ) -> dict[int, str | None]:
        """The newest verdict of each version; the last one read wins."""
        found = await session.execute(
            select(GateRunRow.agent_version_id, GateRunRow.verdict)
            .where(
                GateRunRow.agent_version_id.in_(version_ids),
                GateRunRow.verdict.is_not(None),
                # A stopped gate says nothing about the version.
                GateRunRow.verdict != "STOPPED",
                OwnData.of_gate(),
            )
            .order_by(GateRunRow.created_at, GateRunRow.id)
        )
        return dict(found.tuples().all())

    @staticmethod
    def _now() -> datetime:
        return datetime.now(UTC)
