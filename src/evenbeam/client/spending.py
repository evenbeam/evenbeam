"""Who pays for a model call, and is there still room for it?"""

from contextvars import ContextVar
from typing import ClassVar, Protocol

from pydantic import BaseModel, Field


class Spender(BaseModel):
    """The project that a call belongs to, and the person who started it.
    None: nobody did, for example a nightly check or the live address."""

    project_id: int
    user_id: int | None = None


class Calls(BaseModel):
    calls: int = 0
    tokens: int = 0


class ModelUse(BaseModel):
    """Calls and tokens of each model. "" is a model that nobody named."""

    models: dict[str, Calls] = Field(default_factory=dict)

    @classmethod
    def of(cls, model: str, calls: int, tokens: int) -> "ModelUse":
        return cls(models={model: Calls(calls=calls, tokens=tokens)})

    @classmethod
    def shared(cls, models: set[str], calls: int, tokens: int) -> "ModelUse":
        """An estimate for several models: each can have the whole of it."""
        names = sorted(models) or [""]
        part = len(names)
        return cls(
            models={
                name: Calls(calls=-(-calls // part), tokens=-(-tokens // part))
                for name in names
            }
        )

    @property
    def calls(self) -> int:
        return sum(use.calls for use in self.models.values())

    @property
    def tokens(self) -> int:
        return sum(use.tokens for use in self.models.values())


class TokenMeter(Protocol):
    """Counts model use (quotas package)."""

    async def hold(self, spender: Spender, use: ModelUse) -> list[int]:
        """Keep room for what the next call can use at most. Raises
        SpentError when the limits of the day do not have it."""

    async def settle(self, held: list[int], spender: Spender, use: ModelUse) -> None:
        """Count what the call really used and give the rest back."""


class Spending:
    """A run or a request enters once; each model call in it then asks the
    meter first. Without an entry nothing is counted (tests, scripts)."""

    _now: ClassVar[ContextVar[tuple[Spender, TokenMeter] | None]] = ContextVar(
        "spending", default=None
    )
    # A gate must measure the model that it names; a trial may use another.
    _may_swap: ClassVar[ContextVar[bool]] = ContextVar("may_swap", default=False)

    @classmethod
    def enter(cls, spender: Spender, meter: TokenMeter, may_swap: bool = False) -> None:
        cls._now.set((spender, meter))
        cls._may_swap.set(may_swap)

    @classmethod
    def may_swap(cls) -> bool:
        return cls._may_swap.get()

    @classmethod
    def now(cls) -> tuple[Spender, TokenMeter] | None:
        return cls._now.get()
