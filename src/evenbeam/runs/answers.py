"""The answers of runs that did not succeed yet, one database row each."""

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.ext.asyncio import AsyncSession

from evenbeam.db import Database
from evenbeam.db.tables import NodeRunRow, RunAnswerRow, RunRow
from evenbeam.engine import AnswerLog, NodeRunStatus

from .models import NodeAnswer, NodeRunRecord


class AnswerStore(AnswerLog):
    # Answers of a run that nobody continued in this time go away.
    KEEP = timedelta(days=30)

    def __init__(self, database: Database) -> None:
        self._database = database

    async def begin(
        self, run_id: str, node_id: str, total: int
    ) -> dict[tuple[str, int], dict[str, Any]]:
        now = datetime.now(UTC)
        async with self._database.session() as session, session.begin():
            await session.execute(
                update(NodeRunRow)
                .where(NodeRunRow.run_id == run_id, NodeRunRow.node_id == node_id)
                .values(total=total)
            )
            # A run that was paused has its own answers.
            own = (
                await session.scalars(
                    select(RunAnswerRow).where(
                        RunAnswerRow.run_id == run_id, RunAnswerRow.node_id == node_id
                    )
                )
            ).all()
            if own:
                return {(row.item_id, row.rerun): row.row for row in own}
            earlier = await session.scalar(
                select(RunRow.continue_from).where(RunRow.id == run_id)
            )
            if earlier is None:
                return {}
            rows = (
                await session.scalars(
                    select(RunAnswerRow).where(
                        RunAnswerRow.run_id == earlier, RunAnswerRow.node_id == node_id
                    )
                )
            ).all()
            # The new run has them too, so it can be continued again.
            session.add_all(
                RunAnswerRow(
                    run_id=run_id,
                    node_id=node_id,
                    item_id=row.item_id,
                    rerun=row.rerun,
                    row=row.row,
                    at=now,
                )
                for row in rows
            )
            return {(row.item_id, row.rerun): row.row for row in rows}

    async def add(
        self, run_id: str, node_id: str, item_id: str, rerun: int, row: dict[str, Any]
    ) -> None:
        async with self._database.session() as session, session.begin():
            dialect = session.get_bind().dialect.name
            insert = (postgresql if dialect == "postgresql" else sqlite).insert
            # After a quick pause and resume, the answer that was on its way
            # can come twice: the first one stays.
            await session.execute(
                insert(RunAnswerRow)
                .values(
                    run_id=run_id,
                    node_id=node_id,
                    item_id=item_id,
                    rerun=rerun,
                    row=row,
                    at=datetime.now(UTC),
                )
                .on_conflict_do_nothing()
            )

    async def read(
        self, run_id: str, node_id: str, after: int, limit: int
    ) -> list[NodeAnswer]:
        """The answers of a node so far, in the order in which they came."""
        async with self._database.session() as session:
            rows = await session.scalars(
                select(RunAnswerRow)
                .where(
                    RunAnswerRow.run_id == run_id,
                    RunAnswerRow.node_id == node_id,
                    RunAnswerRow.id > after,
                )
                .order_by(RunAnswerRow.id)
                .limit(limit)
            )
            return [
                NodeAnswer(id=row.id, item_id=row.item_id, rerun=row.rerun, row=row.row)
                for row in rows
            ]

    @staticmethod
    async def progress(
        session: AsyncSession, run_id: str, nodes: list[NodeRunRecord]
    ) -> None:
        """Fill the counts of the nodes that ask for answers."""
        rows = await session.execute(
            select(RunAnswerRow.node_id, func.count(), func.max(RunAnswerRow.at))
            .where(RunAnswerRow.run_id == run_id)
            .group_by(RunAnswerRow.node_id)
        )
        found = {node_id: (count, last) for node_id, count, last in rows.tuples()}
        for node in nodes:
            if node.total is not None:
                node.answered, last = found.get(node.node_id, (0, None))
                node.last_answer_at = last
                if node.status is NodeRunStatus.SUCCEEDED:
                    # Its answers moved to its output.
                    node.answered = node.total

    @staticmethod
    async def counts(session: AsyncSession, run_ids: list[str]) -> dict[str, int]:
        """The answers of each run, all nodes together."""
        rows = await session.execute(
            select(RunAnswerRow.run_id, func.count())
            .where(RunAnswerRow.run_id.in_(run_ids))
            .group_by(RunAnswerRow.run_id)
        )
        return dict(rows.tuples().all())

    @staticmethod
    async def new_calls(session: AsyncSession, run_id: str) -> tuple[int, int]:
        """The model calls and tokens of the answers that this run asked
        itself, without those of the run that it continues."""
        calls, tokens = await AnswerStore._calls(session, run_id)
        old_calls, old_tokens = await AnswerStore.of_earlier(session, run_id)
        return max(0, calls - old_calls), max(0, tokens - old_tokens)

    @staticmethod
    async def of_earlier(session: AsyncSession, run_id: str) -> tuple[int, int]:
        """The calls and tokens that the run took over from the one before."""
        earlier = await session.scalar(
            select(RunRow.continue_from).where(RunRow.id == run_id)
        )
        return await AnswerStore._calls(session, earlier) if earlier else (0, 0)

    @staticmethod
    async def _calls(session: AsyncSession, run_id: str) -> tuple[int, int]:
        rows = (
            await session.scalars(
                select(RunAnswerRow.row).where(RunAnswerRow.run_id == run_id)
            )
        ).all()
        tokens = sum(
            (row.get("prompt_tokens") or 0) + (row.get("completion_tokens") or 0)
            for row in rows
        )
        return sum(AnswerStore._calls_of(row) for row in rows), tokens

    @staticmethod
    def _calls_of(row: dict[str, Any]) -> int:
        """One, or for an agent with steps one for each model step."""
        steps = row.get("steps") or []
        return sum(step["kind"] == "model" for step in steps) if steps else 1

    @staticmethod
    async def kept(session: AsyncSession, run_id: str | None) -> bool:
        """True when a later run can continue with the answers of this one."""
        if run_id is None:
            return False
        found = await session.scalar(
            select(RunAnswerRow.id).where(RunAnswerRow.run_id == run_id).limit(1)
        )
        return found is not None

    @staticmethod
    async def forget(session: AsyncSession, run_id: str) -> None:
        """A run that succeeded has its answers in its outputs."""
        await session.execute(delete(RunAnswerRow).where(RunAnswerRow.run_id == run_id))

    async def prune(self) -> None:
        async with self._database.session() as session, session.begin():
            await session.execute(
                delete(RunAnswerRow).where(
                    RunAnswerRow.at < datetime.now(UTC) - self.KEEP
                )
            )
