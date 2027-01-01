"""Counts each model call when it happens, and refuses it when the limits
of the day have no room for it."""

import asyncio
import logging
from datetime import UTC, date, datetime, timedelta
from typing import Any, ClassVar

from sqlalchemy import delete, func, select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.ext.asyncio import AsyncSession

from evenbeam.audit import AuditLog
from evenbeam.client.errors import SpentError
from evenbeam.client.spending import Spender, TokenMeter
from evenbeam.db import Database
from evenbeam.db.tables import (
    AppSettingRow,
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

    async def hold(self, spender: Spender, calls: int, tokens: int) -> int | None:
        while True:
            async with self._database.session() as session, session.begin():
                # Two calls at the same time must not take the same room.
                await self._lock(session, spender)
                limits = await self.limits(session, spender)
                if not limits:
                    return None
                never = [x for x in limits if x.used + x.need(calls, tokens) > x.most]
                if not never and all(
                    x.used + x.held + x.need(calls, tokens) <= x.most for x in limits
                ):
                    row = TokenHoldRow(
                        project_id=spender.project_id,
                        user_id=spender.user_id,
                        requests=calls,
                        tokens=tokens,
                        at=datetime.now(UTC),
                    )
                    session.add(row)
                    await session.flush()
                    return row.id
                if never:
                    reason = never[0].refusal(calls, tokens)
                    AuditLog.add(
                        session,
                        spender.user_id,
                        "quota.exceeded",
                        f"project:{spender.project_id}",
                        reason=reason,
                        project_id=spender.project_id,
                    )
            if never:
                raise SpentError(reason)
            await asyncio.sleep(self.LOOK_AGAIN_S)

    async def settle(
        self, held: int | None, spender: Spender, calls: int, tokens: int
    ) -> None:
        # A stopped run cancels its calls, and the room must come back then too.
        await asyncio.shield(self._settle(held, spender, calls, tokens))

    async def _settle(
        self, held: int | None, spender: Spender, calls: int, tokens: int
    ) -> None:
        async with self._database.session() as session, session.begin():
            if held is not None:
                await session.execute(
                    delete(TokenHoldRow).where(TokenHoldRow.id == held)
                )
            if calls or tokens:
                await self._add(
                    session,
                    ProjectUsageRow,
                    "project_id",
                    spender.project_id,
                    calls,
                    tokens,
                )
                if spender.user_id is not None:
                    await self._add(
                        session, UserUsageRow, "user_id", spender.user_id, calls, tokens
                    )

    async def _add(
        self,
        session: AsyncSession,
        table: type[ProjectUsageRow] | type[UserUsageRow],
        owner: str,
        owner_id: int,
        calls: int,
        tokens: int,
    ) -> None:
        dialect = session.get_bind().dialect.name
        insert = (postgresql if dialect == "postgresql" else sqlite).insert
        values: dict[str, Any] = {owner: owner_id, "day": self.today()}
        # The database adds, so no call at the same time is lost.
        await session.execute(
            insert(table)
            .values(**values, requests=calls, tokens=tokens)
            .on_conflict_do_update(
                index_elements=[owner, "day"],
                set_={
                    "requests": table.requests + calls,
                    "tokens": table.tokens + tokens,
                },
            )
        )

    @staticmethod
    async def _lock(session: AsyncSession, spender: Spender) -> None:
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

    # ------------------------------------------------------------ limits

    async def limits(self, session: AsyncSession, spender: Spender) -> list[Limit]:
        """The limits that the call must fit, with the use of today."""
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
        return found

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
