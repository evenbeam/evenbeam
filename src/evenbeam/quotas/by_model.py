"""Tokens of each model: who used what today, and the limits."""

from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from evenbeam.audit import AuditLog
from evenbeam.auth import AccessPolicy, Principal
from evenbeam.client.spending import Spender
from evenbeam.db import Database
from evenbeam.db.tables import ModelLimitRow, ModelUsageRow, ProjectRow, UserRow
from evenbeam.errors import InvalidInputError
from evenbeam.projects import ProjectScope

from .ledger import TokenLedger
from .models import (
    HourTokens,
    ModelLimit,
    ModelLimitChange,
    ModelTokenReport,
    ModelTokens,
    OwnModelTokens,
)


class ModelTokenService:
    PERMISSION_SET = "platform.admin"
    PERMISSION_READ = "agent.read"

    def __init__(
        self, database: Database, policy: AccessPolicy, ledger: TokenLedger
    ) -> None:
        self._database = database
        self._policy = policy
        self._scope = ProjectScope(policy)
        self._ledger = ledger

    async def report(self, principal: Principal) -> ModelTokenReport:
        """The use of every model today (platform admin)."""
        self._policy.require(principal, self.PERMISSION_SET)
        day = self._ledger.today()
        found: dict[str, ModelTokens] = {}
        async with self._database.session() as session:
            for row in await session.scalars(select(ModelLimitRow)):
                found[row.model] = self._tokens(row.model, self._limit(row))
            rows = await session.execute(
                select(
                    ModelUsageRow.model,
                    UserRow.username,
                    func.sum(ModelUsageRow.requests),
                    func.sum(ModelUsageRow.tokens),
                )
                .outerjoin(UserRow, UserRow.id == ModelUsageRow.user_id)
                .where(ModelUsageRow.day == day)
                .group_by(ModelUsageRow.model, UserRow.username)
            )
            for model, username, requests, tokens in rows.tuples():
                one = found.setdefault(model, self._tokens(model, None))
                one.requests_today += int(requests)
                one.tokens_today += int(tokens)
                name = username or ""
                one.people[name] = one.people.get(name, 0) + int(tokens)
            hours = await session.execute(
                select(ModelUsageRow.hour, func.sum(ModelUsageRow.tokens))
                .where(ModelUsageRow.day == day)
                .group_by(ModelUsageRow.hour)
                .order_by(ModelUsageRow.hour)
            )
            return ModelTokenReport(
                day=day,
                models=sorted(found.values(), key=lambda x: (-x.tokens_today, x.model)),
                hours=[HourTokens(hour=h, tokens=int(t)) for h, t in hours.tuples()],
            )

    async def set(
        self, principal: Principal, body: ModelLimitChange
    ) -> ModelTokenReport:
        self._policy.require(principal, self.PERMISSION_SET)
        async with self._database.session() as session, session.begin():
            await self._check(session, body)
            row = await session.get(ModelLimitRow, body.model)
            if row is None:
                row = ModelLimitRow(model=body.model)
                session.add(row)
            for name, value in body.model_dump(exclude={"model"}).items():
                setattr(row, name, value)
            row.updated_by = principal.user_id
            row.updated_at = datetime.now(UTC)
            AuditLog.add(
                session,
                principal.user_id,
                "quota.set",
                f"model:{body.model}",
                detail=body.model_dump(exclude={"model"}),
            )
        return await self.report(principal)

    async def own(
        self, principal: Principal, project: str, models: list[str]
    ) -> list[OwnModelTokens]:
        """What the next call of each model can use, for the signed-in person
        in this project."""
        async with self._database.session() as session:
            row = await self._scope.require(
                session, principal, project, self.PERMISSION_READ, write=False
            )
            spender = Spender(project_id=row.id, user_id=principal.user_id)
            used = dict(
                (
                    await session.execute(
                        select(ModelUsageRow.model, func.sum(ModelUsageRow.tokens))
                        .where(
                            ModelUsageRow.day == self._ledger.today(),
                            ModelUsageRow.user_id == (principal.user_id or 0),
                        )
                        .group_by(ModelUsageRow.model)
                    )
                )
                .tuples()
                .all()
            )
            found = []
            for model in sorted({*models, *used} - {""}):
                limits = await self._ledger.limits(session, spender, {model})
                left = [x.most - x.used - x.held for x in limits if x.unit == "tokens"]
                found.append(
                    OwnModelTokens(
                        model=model,
                        tokens_today=int(used.get(model, 0)),
                        tokens_left=max(0, min(left)) if left else None,
                    )
                )
            return found

    async def _check(self, session: AsyncSession, body: ModelLimitChange) -> None:
        if body.instead == body.model:
            raise InvalidInputError("the other model must not be the same model")
        for names, column, what in (
            (body.people, UserRow.username, "user"),
            (body.projects, ProjectRow.slug, "project"),
        ):
            known = set(await session.scalars(select(column).where(column.in_(names))))
            if missing := sorted(set(names) - known):
                raise InvalidInputError(f"{what} '{missing[0]}' does not exist")

    @staticmethod
    def _tokens(model: str, limit: ModelLimit | None) -> ModelTokens:
        return ModelTokens(
            model=model, requests_today=0, tokens_today=0, people={}, limit=limit
        )

    @staticmethod
    def _limit(row: ModelLimitRow) -> ModelLimit:
        return ModelLimit.model_validate(row, from_attributes=True)
