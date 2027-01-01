"""Counts each model call when it happens, and refuses it when the limits
of the day have no room for it."""

import asyncio
import logging
from datetime import UTC, date, datetime, timedelta
from typing import Any, ClassVar, Literal

from sqlalchemy import delete, func, select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.ext.asyncio import AsyncSession

from evenbeam.audit import AuditLog
from evenbeam.client.errors import SpentError
from evenbeam.client.spending import Calls, ModelUse, Spender, TokenMeter
from evenbeam.db import Database
from evenbeam.db.tables import (
    AppSettingRow,
    ModelLimitRow,
    ModelUsageRow,
    ProjectQuotaRow,
    ProjectRow,
    ProjectUsageRow,
    TokenHoldRow,
    UserQuotaRow,
    UserRow,
    UserUsageRow,
)

from .models import Limit

logger = logging.getLogger(__name__)


class TokenLedger(TokenMeter):
    # The daily tokens of everybody who has no number of their own.
    EVERYBODY: ClassVar[str] = "tokens_per_person"
    # A call that lost its process gives its room back after this time. It is
    # longer than the longest lab call.
    FORGOTTEN: ClassVar[timedelta] = timedelta(minutes=20)
    # Other calls that are open can give room back: wait for them.
    LOOK_AGAIN_S: ClassVar[float] = 0.5

    def __init__(self, database: Database) -> None:
        self._database = database

    @staticmethod
    def today() -> date:
        return datetime.now(UTC).date()

    async def hold(self, spender: Spender, use: ModelUse) -> list[int]:
        while True:
            async with self._database.session() as session, session.begin():
                # Two calls at the same time must not take the same room.
                await self._lock(session, spender, use)
                limits = await self.limits(session, spender, set(use.models))
                if not limits:
                    return []
                never = [x for x in limits if x.used + x.need(use) > x.most]
                if not never and all(
                    x.used + x.held + x.need(use) <= x.most for x in limits
                ):
                    rows = [
                        TokenHoldRow(
                            project_id=spender.project_id,
                            user_id=spender.user_id,
                            model=model,
                            requests=each.calls,
                            tokens=each.tokens,
                            at=datetime.now(UTC),
                        )
                        for model, each in use.models.items()
                    ]
                    session.add_all(rows)
                    await session.flush()
                    return [row.id for row in rows]
                if never:
                    # Another model helps only when no other limit is in the way.
                    general = [x for x in never if x.model is None]
                    stop = (general or never)[0]
                    reason = stop.refusal(use)
                    AuditLog.add(
                        session,
                        spender.user_id,
                        "quota.exceeded",
                        f"project:{spender.project_id}",
                        reason=reason,
                        project_id=spender.project_id,
                    )
            if never:
                raise SpentError(reason, stop.instead)
            await asyncio.sleep(self.LOOK_AGAIN_S)

    async def settle(self, held: list[int], spender: Spender, use: ModelUse) -> None:
        # A stopped run cancels its calls, and the room must come back then too.
        await asyncio.shield(self._settle(held, spender, use))

    async def _settle(self, held: list[int], spender: Spender, use: ModelUse) -> None:
        async with self._database.session() as session, session.begin():
            if held:
                await session.execute(
                    delete(TokenHoldRow).where(TokenHoldRow.id.in_(held))
                )
            if not (use.calls or use.tokens):
                return
            now = datetime.now(UTC)
            project = {"project_id": spender.project_id, "day": now.date()}
            await self._add(session, ProjectUsageRow, project, use)
            if spender.user_id is not None:
                person = {"user_id": spender.user_id, "day": now.date()}
                await self._add(session, UserUsageRow, person, use)
            for model, each in sorted(use.models.items()):
                key = {
                    **project,
                    "hour": now.hour,
                    "model": model,
                    "user_id": spender.user_id or 0,
                }
                await self._add(session, ModelUsageRow, key, each)

    @staticmethod
    async def _add(
        session: AsyncSession,
        table: type[ProjectUsageRow | UserUsageRow | ModelUsageRow],
        key: dict[str, Any],
        use: ModelUse | Calls,
    ) -> None:
        dialect = session.get_bind().dialect.name
        insert = (postgresql if dialect == "postgresql" else sqlite).insert
        # The database adds, so no call at the same time is lost.
        await session.execute(
            insert(table)
            .values(**key, requests=use.calls, tokens=use.tokens)
            .on_conflict_do_update(
                index_elements=list(key),
                set_={
                    "requests": table.requests + use.calls,
                    "tokens": table.tokens + use.tokens,
                },
            )
        )

    @staticmethod
    async def _lock(session: AsyncSession, spender: Spender, use: ModelUse) -> None:
        await session.execute(
            select(ProjectRow.id)
            .where(ProjectRow.id == spender.project_id)
            .with_for_update(key_share=True)
        )
        if spender.user_id is not None:
            await session.execute(
                select(UserRow.id)
                .where(UserRow.id == spender.user_id)
                .with_for_update(key_share=True)
            )
        # Every project shares the limit of a model. Always in one order.
        await session.execute(
            select(ModelLimitRow.model)
            .where(ModelLimitRow.model.in_(use.models))
            .order_by(ModelLimitRow.model)
            .with_for_update()
        )

    # ------------------------------------------------------------ limits

    async def limits(
        self, session: AsyncSession, spender: Spender, models: set[str] | None = None
    ) -> list[Limit]:
        """The limits that a call of the ``models`` must fit, with the use of
        today."""
        found: list[Limit] = []
        quota = await session.get(ProjectQuotaRow, spender.project_id)
        if quota is not None:
            usage = await session.get(
                ProjectUsageRow, (spender.project_id, self.today())
            )
            requests, tokens = await self._held(
                session, TokenHoldRow.project_id == spender.project_id
            )
            if quota.requests_per_day is not None:
                found.append(
                    Limit(
                        whose="project",
                        unit="requests",
                        most=quota.requests_per_day,
                        used=usage.requests if usage else 0,
                        held=requests,
                    )
                )
            if quota.tokens_per_day is not None:
                found.append(
                    Limit(
                        whose="project",
                        unit="tokens",
                        most=quota.tokens_per_day,
                        used=usage.tokens if usage else 0,
                        held=tokens,
                    )
                )
        if spender.user_id is not None:
            most = await self.most_of(session, spender.user_id)
            if most is not None:
                own = await session.get(UserUsageRow, (spender.user_id, self.today()))
                _, tokens = await self._held(
                    session, TokenHoldRow.user_id == spender.user_id
                )
                found.append(
                    Limit(
                        whose="person",
                        unit="tokens",
                        most=most,
                        used=own.tokens if own else 0,
                        held=tokens,
                    )
                )
        for model in sorted(models or ()):
            found += await self._of_model(session, spender, model)
        return found

    async def _of_model(
        self, session: AsyncSession, spender: Spender, model: str
    ) -> list[Limit]:
        row = await session.get(ModelLimitRow, model)
        if row is None:
            return []
        found = []
        if row.tokens_for_all is not None:
            found.append(
                await self._model_limit(session, row, "everybody", row.tokens_for_all)
            )
        project = await session.get(ProjectRow, spender.project_id)
        if (most := row.projects.get(project.slug)) is not None:
            found.append(
                await self._model_limit(session, row, "project", most, project.id)
            )
        if spender.user_id is not None:
            user = await session.get(UserRow, spender.user_id)
            most = row.people.get(user.username, row.tokens_per_person)
            if most is not None:
                found.append(
                    await self._model_limit(
                        session, row, "person", most, spender.user_id
                    )
                )
        return found

    async def _model_limit(
        self,
        session: AsyncSession,
        row: ModelLimitRow,
        whose: Literal["everybody", "project", "person"],
        most: int,
        owner: int | None = None,
    ) -> Limit:
        used = select(func.coalesce(func.sum(ModelUsageRow.tokens), 0)).where(
            ModelUsageRow.day == self.today(), ModelUsageRow.model == row.model
        )
        kept = TokenHoldRow.model == row.model
        if whose == "person":
            used = used.where(ModelUsageRow.user_id == owner)
            kept = kept & (TokenHoldRow.user_id == owner)
        if whose == "project":
            used = used.where(ModelUsageRow.project_id == owner)
            kept = kept & (TokenHoldRow.project_id == owner)
        _, held = await self._held(session, kept)
        return Limit(
            whose=whose,
            unit="tokens",
            most=most,
            used=int(await session.scalar(used)),
            held=held,
            model=row.model,
            instead=row.instead,
        )

    async def most_of(self, session: AsyncSession, user_id: int) -> int | None:
        """The daily tokens of a person; None: no limit."""
        own = await session.get(UserQuotaRow, user_id)
        return own.tokens_per_day if own else await self.everybody(session)

    async def everybody(self, session: AsyncSession) -> int | None:
        row = await session.get(AppSettingRow, self.EVERYBODY)
        return row.value.get("tokens_per_day") if row else None

    async def _held(self, session: AsyncSession, whose: Any) -> tuple[int, int]:
        row = (
            await session.execute(
                select(
                    func.coalesce(func.sum(TokenHoldRow.requests), 0),
                    func.coalesce(func.sum(TokenHoldRow.tokens), 0),
                ).where(whose, TokenHoldRow.at > datetime.now(UTC) - self.FORGOTTEN)
            )
        ).one()
        return int(row[0]), int(row[1])
