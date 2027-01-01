"""Turns the second step of the sign-in on and off."""

from datetime import UTC, datetime

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from evenbeam.audit import AuditLog
from evenbeam.db import Database
from evenbeam.db.tables import SessionRow, UserRow
from evenbeam.errors import ConflictError, InvalidInputError, NotFoundError

from .credentials import Passwords, Tokens
from .models import Principal, RecoveryCodes, TwoStepStart
from .throttle import LoginThrottle
from .totp import Totp
from .two_step import TwoStep


class TwoStepService:
    def __init__(
        self, database: Database, passwords: Passwords, throttle: LoginThrottle
    ) -> None:
        self._database = database
        self._passwords = passwords
        self._throttle = throttle

    async def start(self, principal: Principal) -> TwoStepStart:
        """A secret for the app. Nothing changes until the first code."""
        async with self._database.session() as session, session.begin():
            user = await self._user(session, principal.username)
            if TwoStep.is_on(user):
                raise ConflictError("the two-step sign-in is on already")
            state = TwoStep(secret=Totp.new_secret())
            user.two_step = state.model_dump()
        return TwoStepStart(
            secret=state.secret, address=Totp.address(state.secret, user.username)
        )

    async def turn_on(
        self, principal: Principal, code: str, token: str
    ) -> RecoveryCodes:
        """The first code proves that the app has the secret. The other
        sessions of the user end. Audit: user.two_step_on."""
        async with self._database.session() as session, session.begin():
            user = await self._user(session, principal.username)
            if TwoStep.is_on(user):
                raise ConflictError("the two-step sign-in is on already")
            if user.two_step is None:
                raise ConflictError("start the setup first")
            if not TwoStep.accept(user, code):
                raise InvalidInputError("the code is wrong. Type the newest one")
            state = TwoStep.model_validate(user.two_step)
            codes = state.new_recovery_codes()
            user.two_step = state.model_copy(update={"on": True}).model_dump()
            await session.execute(
                delete(SessionRow).where(
                    SessionRow.user_id == user.id,
                    SessionRow.token_hash != Tokens.digest(token),
                )
            )
            self._log(session, principal.user_id, "on", user)
        return RecoveryCodes(codes=codes)

    async def turn_off(self, principal: Principal, code: str, address: str) -> None:
        """With a code, so an open computer is not enough."""
        attempt = await self._throttle.enter(address, principal.username)
        async with self._database.session() as session, session.begin():
            user = await self._user(session, principal.username)
            if not TwoStep.accept(user, code):
                raise InvalidInputError("the code is wrong. Type the newest one")
            user.two_step = None
            self._log(session, principal.user_id, "off", user)
        await self._throttle.succeeded(address, principal.username, attempt)

    async def remove(self, principal: Principal, username: str) -> None:
        """An admin helps a user without the phone and the recovery codes.
        Every session of the user ends."""
        if username == principal.username:
            raise ConflictError("turn off your own two-step sign-in with a code")
        async with self._database.session() as session, session.begin():
            user = await self._user(session, username)
            if user.two_step is None:
                return
            user.two_step = None
            await session.execute(
                delete(SessionRow).where(SessionRow.user_id == user.id)
            )
            self._log(session, principal.user_id, "remove", user)

    async def confirm(
        self, principal: Principal, password: str, token: str, address: str
    ) -> None:
        """The password again, before an action that is hard to undo."""
        attempt = await self._throttle.enter(address, principal.username)
        async with self._database.session() as session, session.begin():
            user = await self._user(session, principal.username)
            valid = self._passwords.verify(user.password_hash, password)
            if valid:
                row = await session.get(SessionRow, Tokens.digest(token))
                row.confirmed_at = datetime.now(UTC)
        if not valid:
            raise InvalidInputError("the password is wrong")
        await self._throttle.succeeded(address, principal.username, attempt)

    @staticmethod
    def _log(
        session: AsyncSession, actor_id: int | None, change: str, user: UserRow
    ) -> None:
        AuditLog.add(
            session, actor_id, f"user.two_step_{change}", f"user:{user.username}"
        )

    @staticmethod
    async def _user(session: AsyncSession, username: str) -> UserRow:
        """Locked: two requests cannot use the same code."""
        user = await session.scalar(
            select(UserRow).where(UserRow.username == username).with_for_update()
        )
        if user is None:
            raise NotFoundError(f"user '{username}' does not exist")
        return user
