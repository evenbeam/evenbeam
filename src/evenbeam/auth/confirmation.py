"""The password again, before an action that is hard to undo."""

from datetime import UTC, datetime, timedelta
from typing import ClassVar

from evenbeam.errors import ConfirmError, ForbiddenError

from .models import Principal


class Confirmation:
    LASTS: ClassVar[timedelta] = timedelta(minutes=15)

    @classmethod
    def require(cls, principal: Principal) -> None:
        """A person in the browser who typed the password a short time ago.
        Not a key: who finds one could open more doors with it."""
        if principal.via != "session":
            raise ForbiddenError("an API key cannot do this. Sign in")
        typed = principal.confirmed_at
        if typed is not None and typed.tzinfo is None:
            typed = typed.replace(tzinfo=UTC)
        if typed is None or datetime.now(UTC) - typed > cls.LASTS:
            raise ConfirmError()
