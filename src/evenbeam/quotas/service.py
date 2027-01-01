"""Daily limits of model use, for a project and for a person.

Each model call counts when its answer comes (``TokenLedger``). Before a call
the ledger keeps room for the longest possible answer, so no token is spent
over a limit. New work of a project or a person without room answers 429
until the next day (UTC), and the audit log gets ``quota.exceeded``.
"""

from datetime import UTC, date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from evenbeam.audit import AuditLog
from evenbeam.auth import AccessPolicy, Principal
from evenbeam.client.spending import ModelUse, Spender
from evenbeam.db import Database
from evenbeam.db.tables import (
    AppSettingRow,
    ProjectQuotaRow,
    ProjectRow,
    ProjectUsageRow,
    UserQuotaRow,
    UserRow,
    UserUsageRow,
)
from evenbeam.errors import NotFoundError, QuotaExceededError
from evenbeam.projects import ProjectScope

from .by_model import ModelTokenService
from .ledger import TokenLedger
from .models import (
    DayTokens,
    EverybodyTokens,
    OwnTokens,
    PersonLimit,
    PersonLimits,
    PersonTokens,
    ProjectQuota,
    QuotaSettings,
)


class QuotaService:
    PERMISSION_SET = "platform.admin"
    # The days that the chart of the people shows.
    DAYS = 7
    PERMISSION_READ = "agent.read"

    def __init__(self, database: Database, policy: AccessPolicy) -> None:
        self._database = database
        self._policy = policy
        self._scope = ProjectScope(policy)
        self.ledger = TokenLedger(database)
        self.by_model = ModelTokenService(database, policy, self.ledger)

    # ----------------------------------------------------------- project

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
            return await self._record(session, principal, row)

    async def get(self, principal: Principal, project: str) -> ProjectQuota:
        """The limits of a project and of the person, and the use today."""
        async with self._database.session() as session:
            row = await self._scope.require(
                session, principal, project, self.PERMISSION_READ, write=False
            )
            return await self._record(session, principal, row)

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

    async def _record(
        self, session: AsyncSession, principal: Principal, row: ProjectRow
    ) -> ProjectQuota:
        day = self.ledger.today()
        quota = await session.get(ProjectQuotaRow, row.id)
        usage = await session.get(ProjectUsageRow, (row.id, day))
        return ProjectQuota(
            project=row.slug,
            day=day,
            requests_per_day=quota.requests_per_day if quota else None,
            tokens_per_day=quota.tokens_per_day if quota else None,
            requests_today=usage.requests if usage else 0,
            tokens_today=usage.tokens if usage else 0,
            person=await self._person(session, principal),
        )

    async def _person(
        self, session: AsyncSession, principal: Principal
    ) -> PersonTokens:
        if principal.user_id is None:
            return PersonTokens(tokens_per_day=None, tokens_today=0)
        usage = await session.get(
            UserUsageRow, (principal.user_id, self.ledger.today())
        )
        return PersonTokens(
            tokens_per_day=await self.ledger.most_of(session, principal.user_id),
            tokens_today=usage.tokens if usage else 0,
        )

    # ------------------------------------------------------------ people

    @classmethod
    async def _days(cls, session: AsyncSession, today: date) -> list[DayTokens]:
        days = [today - timedelta(days=back) for back in reversed(range(cls.DAYS))]
        rows = await session.execute(
            select(UserUsageRow.day, func.sum(UserUsageRow.tokens))
            .where(UserUsageRow.day >= days[0])
            .group_by(UserUsageRow.day)
        )
        used = dict(rows.tuples().all())
        return [DayTokens(day=day, tokens=int(used.get(day) or 0)) for day in days]

    async def people(self, principal: Principal) -> PersonLimits:
        """The daily tokens of every person (platform admin)."""
        self._policy.require(principal, self.PERMISSION_SET)
        day = self.ledger.today()
        async with self._database.session() as session:
            rows = (
                await session.execute(
                    select(UserRow, UserQuotaRow.tokens_per_day, UserUsageRow.tokens)
                    .outerjoin(UserQuotaRow, UserQuotaRow.user_id == UserRow.id)
                    .outerjoin(
                        UserUsageRow,
                        (UserUsageRow.user_id == UserRow.id)
                        & (UserUsageRow.day == day),
                    )
                    .order_by(UserRow.username)
                )
            ).tuples()
            return PersonLimits(
                days=await self._days(session, day),
                tokens_per_day=await self.ledger.everybody(session),
                people=[
                    PersonLimit(
                        username=user.username,
                        display_name=user.display_name,
                        own=own,
                        tokens_today=used or 0,
                    )
                    for user, own, used in rows
                ],
            )

    async def set_everybody(
        self, principal: Principal, body: EverybodyTokens
    ) -> PersonLimits:
        self._policy.require(principal, self.PERMISSION_SET)
        async with self._database.session() as session, session.begin():
            row = await session.get(AppSettingRow, TokenLedger.EVERYBODY)
            if row is None:
                row = AppSettingRow(name=TokenLedger.EVERYBODY)
                session.add(row)
            row.value = body.model_dump()
            row.updated_by = principal.user_id
            row.updated_at = datetime.now(UTC)
            AuditLog.add(
                session,
                principal.user_id,
                "quota.set",
                "people",
                detail=body.model_dump(),
            )
        return await self.people(principal)

    async def set_person(
        self, principal: Principal, username: str, body: OwnTokens
    ) -> PersonLimits:
        self._policy.require(principal, self.PERMISSION_SET)
        async with self._database.session() as session, session.begin():
            user = await session.scalar(
                select(UserRow).where(UserRow.username == username)
            )
            if user is None:
                raise NotFoundError(f"user '{username}' does not exist")
            row = await session.get(UserQuotaRow, user.id)
            if body.tokens_per_day is None:
                if row is not None:
                    await session.delete(row)
            else:
                if row is None:
                    row = UserQuotaRow(user_id=user.id)
                    session.add(row)
                row.tokens_per_day = body.tokens_per_day
                row.updated_by = principal.user_id
                row.updated_at = datetime.now(UTC)
            AuditLog.add(
                session,
                principal.user_id,
                "quota.set",
                f"user:{username}",
                detail=body.model_dump(),
            )
        return await self.people(principal)

    # ------------------------------------------------------------- check

    async def check(self, principal: Principal | None, project_id: int) -> None:
        """429 when the project or the person has nothing left today."""
        spender = Spender(
            project_id=project_id, user_id=principal.user_id if principal else None
        )
        async with self._database.session() as session, session.begin():
            limits = await self.ledger.limits(session, spender)
            spent = next((limit for limit in limits if limit.used >= limit.most), None)
            if spent is None:
                return
            AuditLog.add(
                session,
                spender.user_id,
                "quota.exceeded",
                f"project:{project_id}",
                reason=spent.refusal(),
                project_id=project_id,
            )
        raise QuotaExceededError(spent.refusal())

    async def add(
        self,
        project_id: int,
        requests: int,
        tokens: int = 0,
        user_id: int | None = None,
    ) -> None:
        """Count model use that did not go through the ledger."""
        spender = Spender(project_id=project_id, user_id=user_id)
        await self.ledger.settle([], spender, ModelUse.of("", requests, tokens))

    async def tokens_left(self, principal: Principal, project_id: int) -> int | None:
        """The tokens that the next work can use; None: no limit."""
        spender = Spender(project_id=project_id, user_id=principal.user_id)
        async with self._database.session() as session:
            limits = await self.ledger.limits(session, spender)
        left = [x.most - x.used - x.held for x in limits if x.unit == "tokens"]
        return max(0, min(left)) if left else None
