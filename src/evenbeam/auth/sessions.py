"""The open sessions of a user, and the way to end one."""

from datetime import UTC, datetime

from sqlalchemy import delete, select

from evenbeam.audit import AuditLog
from evenbeam.db import Database
from evenbeam.db.tables import SessionRow
from evenbeam.errors import NotFoundError

from .credentials import Tokens
from .models import OpenSession, Principal


class SessionService:
    # A part of the hash names a session; it opens nothing.
    ID_LENGTH = 16

    def __init__(self, database: Database) -> None:
        self._database = database

    async def mine(self, principal: Principal, token: str) -> list[OpenSession]:
        here = Tokens.digest(token)
        async with self._database.session() as session:
            rows = await session.scalars(
                select(SessionRow)
                .where(
                    SessionRow.user_id == principal.user_id,
                    SessionRow.expires_at > datetime.now(UTC),
                )
                .order_by(SessionRow.created_at.desc())
            )
            found = [
                OpenSession(
                    id=row.token_hash[: self.ID_LENGTH],
                    device=row.device,
                    created_at=row.created_at,
                    here=row.token_hash == here,
                )
                for row in rows
            ]
        return sorted(found, key=lambda item: not item.here)

    async def end(self, principal: Principal, session_id: str) -> None:
        if len(session_id) != self.ID_LENGTH:
            raise NotFoundError("this session is not open")
        async with self._database.session() as session, session.begin():
            ended = await session.execute(
                delete(SessionRow).where(
                    SessionRow.user_id == principal.user_id,
                    SessionRow.token_hash.startswith(session_id, autoescape=True),
                )
            )
            if not ended.rowcount:
                raise NotFoundError("this session is not open")
            AuditLog.add(
                session,
                principal.user_id,
                "auth.session_end",
                f"user:{principal.username}",
            )
