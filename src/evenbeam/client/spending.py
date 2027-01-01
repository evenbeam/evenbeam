"""Who pays for a model call, and is there still room for it?"""

from contextvars import ContextVar
from typing import ClassVar, Protocol

from pydantic import BaseModel


class Spender(BaseModel):
    """The project that a call belongs to, and the person who started it.
    None: nobody did, for example a nightly check or the live address."""

    project_id: int
    user_id: int | None = None


class TokenMeter(Protocol):
    """Counts model use (quotas package)."""

    async def hold(self, spender: Spender, calls: int, tokens: int) -> int | None:
        """Keep room for what the next call can use at most. Raises
        SpentError when the limits of the day do not have it."""

    async def settle(
        self, held: int | None, spender: Spender, calls: int, tokens: int
    ) -> None:
        """Count what the call really used and give the rest back."""


class Spending:
    """A run or a request enters once; each model call in it then asks the
    meter first. Without an entry nothing is counted (tests, scripts)."""

    _now: ClassVar[ContextVar[tuple[Spender, TokenMeter] | None]] = ContextVar(
        "spending", default=None
    )

    @classmethod
    def enter(cls, spender: Spender, meter: TokenMeter) -> None:
        cls._now.set((spender, meter))

    @classmethod
    def now(cls) -> tuple[Spender, TokenMeter] | None:
        return cls._now.get()
