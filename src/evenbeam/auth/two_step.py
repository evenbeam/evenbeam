"""The second step of the sign-in: a code of an app, or a recovery code."""

import secrets
import textwrap
from typing import ClassVar, Self

from pydantic import BaseModel

from evenbeam.db.tables import UserRow

from .credentials import Tokens
from .models import UserRecord
from .totp import Totp


class TwoStep(BaseModel):
    """Encrypted in the row of the user."""

    RECOVERY_CODES: ClassVar[int] = 10

    secret: str
    # False: the user has not typed the first code yet.
    on: bool = False
    # The step of the last code that was used.
    last_step: int = 0
    # Only the hashes; each one works one time.
    recovery: list[str] = []

    @classmethod
    def of(cls, user: UserRow) -> Self | None:
        return cls.model_validate(user.two_step) if user.two_step else None

    @classmethod
    def record_of(cls, user: UserRow) -> UserRecord:
        return UserRecord(
            id=user.id,
            username=user.username,
            display_name=user.display_name,
            is_admin=user.is_admin,
            is_auditor=user.is_auditor,
            is_active=user.is_active,
            two_step=cls.is_on(user),
            last_seen_at=user.last_seen_at,
        )

    @classmethod
    def is_on(cls, user: UserRow) -> bool:
        """A record that cannot be read counts as on: nobody gets in without
        the second step because a key is gone."""
        return bool(user.two_step) and user.two_step.get("on", True)

    @classmethod
    def accept(cls, user: UserRow, code: str) -> bool:
        """True for a right code; the code is used then. The caller commits."""
        if not user.two_step or "secret" not in user.two_step:
            return False
        state = cls.model_validate(user.two_step)
        typed = code.replace(" ", "").replace("-", "").lower()
        digest = Tokens.digest(typed)
        step = Totp.step_of(state.secret, typed, state.last_step)
        if step is not None:
            state.last_step = step
        elif digest in state.recovery:
            state.recovery.remove(digest)
        else:
            return False
        user.two_step = state.model_dump()
        return True

    def new_recovery_codes(self) -> list[str]:
        """The user sees them one time."""
        # 80 bits: nobody finds a code from its digest, also not in a stolen copy.
        codes = [secrets.token_hex(10) for _ in range(self.RECOVERY_CODES)]
        self.recovery = [Tokens.digest(code) for code in codes]
        return ["-".join(textwrap.wrap(code, 5)) for code in codes]
