"""Daily model use of each project, and its limits.

A run counts its model calls and tokens when it ends; a lab call through
the studio counts one request. When a project has used its limit, a new
run, gate or lab call answers 429 until the next day (UTC), and the audit
log gets ``quota.exceeded``. A run that reaches the limit stops and keeps
its answers, so it can continue the next day.
"""

from datetime import UTC, date, datetime

from sqlalchemy import select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.ext.asyncio import AsyncSession

from evenbeam.audit import AuditLog
from evenbeam.auth import AccessPolicy, Principal
from evenbeam.db import Database
from evenbeam.db.tables import ProjectQuotaRow, ProjectRow, ProjectUsageRow
from evenbeam.engine import RunResult, RunStatus
from evenbeam.errors import QuotaExceededError
from evenbeam.projects import ProjectScope
from evenbeam.runs import RunFinisher, RunStore
from evenbeam.runs.answers import AnswerStore
from evenbeam.runs.usage import UsageMeter

from .models import ProjectQuota, QuotaSettings


class QuotaService(RunFinisher):
    PERMISSION_SET = "platform.admin"
    PERMISSION_READ = "agent.read"

    def __init__(
        self, database: Database, policy: AccessPolicy, store: RunStore
    ) -> None:
        self._database = database
        self._policy = policy
        self._scope = ProjectScope(policy)
        self._store = store
        self._meter = UsageMeter()

    @staticmethod
    def today() -> date:
        return datetime.now(UTC).date()

    # ------------------------------------------------------------ limits

    async def set(
        self, principal: Principal, project: str, settings: QuotaSettings
    ) -> ProjectQuota:
        """Set the limits of a project (platform admin)."""
        self._policy.require(principal, self.PERMISSION_SET)
        async with self._database.session() as session, session.begin():
            row = await self._team_project(session, principal, project)
            quota = await session.get(ProjectQuotaRow, row.id)
            if quota is None:
                quota = ProjectQuotaRow(project_id=row.id)
                session.add(quota)
            quota.requests_per_day = settings.requests_per_day
            quota.tokens_per_day = settings.tokens_per_day
            quota.updated_by = principal.user_id
            quota.updated_at = datetime.now(UTC)
            AuditLog.add(
                session,
                principal.user_id,
                "quota.set",
                f"project:{row.slug}",
                detail=settings.model_dump(),
                project_id=row.id,
            )
            return await self._record(session, row)

    async def get(self, principal: Principal, project: str) -> ProjectQuota:
        """The limits of a project and its use today."""
        async with self._database.session() as session:
            row = await self._scope.require(
                session, principal, project, self.PERMISSION_READ, write=False
            )
            return await self._record(session, row)

    async def _team_project(
        self, session: AsyncSession, principal: Principal, slug: str
    ) -> ProjectRow:
        """An admin limits the cost of every team, also without being in it."""
        row = await session.scalar(
            select(ProjectRow).where(
                ProjectRow.slug == slug, ProjectRow.team_id.is_not(None)
            )
        )
        return row or await self._scope.find(session, principal, slug)

    async def _record(self, session: AsyncSession, row: ProjectRow) -> ProjectQuota:
        quota = await session.get(ProjectQuotaRow, row.id)
        usage = await self._usage(session, row.id, self.today())
        return ProjectQuota(
            project=row.slug,
            day=self.today(),
            requests_per_day=quota.requests_per_day if quota else None,
            tokens_per_day=quota.tokens_per_day if quota else None,
            requests_today=usage.requests if usage else 0,
            tokens_today=usage.tokens if usage else 0,
        )

    # ------------------------------------------------------------- check

    async def check(self, principal: Principal | None, project_id: int) -> None:
        """429 when the project has used a daily limit."""
        async with self._database.session() as session, session.begin():
            quota = await session.get(ProjectQuotaRow, project_id)
            if quota is None:
                return
            usage = await self._usage(session, project_id, self.today())
            requests = usage.requests if usage else 0
            tokens = usage.tokens if usage else 0
            reason = self._over(quota, requests, tokens)
            if reason is None:
                return
            AuditLog.add(
                session,
                principal.user_id if principal else None,
                "quota.exceeded",
                f"project:{project_id}",
                reason=reason,
                project_id=project_id,
            )
        raise QuotaExceededError(
            f"the project used its daily limit: {reason}. It resets at 00:00 UTC"
        )

    @staticmethod
    def _over(quota: ProjectQuotaRow, requests: int, tokens: int) -> str | None:
        if quota.requests_per_day is not None and requests >= quota.requests_per_day:
            return f"{requests} of {quota.requests_per_day} model requests"
        if quota.tokens_per_day is not None and tokens >= quota.tokens_per_day:
            return f"{tokens} of {quota.tokens_per_day} tokens"
        return None

    # ------------------------------------------------------------- count

    async def add(self, project_id: int, requests: int, tokens: int = 0) -> None:
        """Add model use to the project's day."""
        if requests == 0 and tokens == 0:
            return
        day = self.today()
        async with self._database.session() as session, session.begin():
            dialect = session.get_bind().dialect.name
            insert = (postgresql if dialect == "postgresql" else sqlite).insert
            # The database adds, so no call at the same time is lost.
            await session.execute(
                insert(ProjectUsageRow)
                .values(
                    project_id=project_id, day=day, requests=requests, tokens=tokens
                )
                .on_conflict_do_update(
                    index_elements=["project_id", "day"],
                    set_={
                        "requests": ProjectUsageRow.requests + requests,
                        "tokens": ProjectUsageRow.tokens + tokens,
                    },
                )
            )

    async def finished(self, run_id: str, result: RunResult | None) -> None:
        """Count the model calls and tokens of a run that ended. A run that
        stopped early counts the answers that it got."""
        record = await self._store.get(run_id)
        async with self._database.session() as session:
            project = await self._store.project_of(session, run_id)
            calls, tokens = await AnswerStore.new_calls(session, run_id)
        if record.status is RunStatus.SUCCEEDED:
            usage = self._meter.count(record.nodes)
            if usage is None:
                return
            calls = sum(model.calls for model in usage.models)
            tokens = usage.prompt_tokens + usage.completion_tokens
            async with self._database.session() as session:
                # The answers of the run that it continues were counted then.
                old = await AnswerStore.of_earlier(session, run_id)
            calls, tokens = max(0, calls - old[0]), max(0, tokens - old[1])
        await self.add(project.id, calls, tokens)

    async def used_up(self, run_id: str) -> str | None:
        """The limit counts the runs that did not end yet too, so a gate
        cannot go far over it."""
        async with self._database.session() as session:
            project = await self._store.project_of(session, run_id)
            quota = await session.get(ProjectQuotaRow, project.id)
            if quota is None:
                return None
            usage = await self._usage(session, project.id, self.today())
            requests = usage.requests if usage else 0
            tokens = usage.tokens if usage else 0
            for running in await self._store.running_of(session, project.id):
                calls, used = await AnswerStore.new_calls(session, running)
                requests += calls
                tokens += used
        reason = self._over(quota, requests, tokens)
        if reason is None:
            return None
        return (
            f"the project used its daily limit: {reason}. The answers so far stay:"
            " continue after 00:00 UTC"
        )

    @staticmethod
    async def _usage(
        session: AsyncSession, project_id: int, day: date
    ) -> ProjectUsageRow | None:
        return await session.scalar(
            select(ProjectUsageRow).where(
                ProjectUsageRow.project_id == project_id, ProjectUsageRow.day == day
            )
        )
