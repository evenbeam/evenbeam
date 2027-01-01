"""Models of the daily limits."""

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field


class Limit(BaseModel):
    """One limit of the day: what is used, and what open calls keep."""

    whose: Literal["project", "person"]
    unit: Literal["requests", "tokens"]
    most: int
    used: int
    held: int = 0

    def need(self, calls: int, tokens: int) -> int:
        return calls if self.unit == "requests" else tokens

    def refusal(self, calls: int = 0, tokens: int = 0) -> str:
        owner = "the project has" if self.whose == "project" else "you have"
        left = max(0, self.most - self.used)
        unit = "model requests" if self.unit == "requests" else "tokens"
        text = f"{owner} {left} of {self.most} {unit} left today"
        if left and (need := self.need(calls, tokens)):
            text += f", and this can need {need}"
        return f"{text}. They come back at 00:00 UTC"


class QuotaSettings(BaseModel):
    """The daily limits of a project. None: no limit."""

    requests_per_day: int | None = Field(default=None, ge=0)
    tokens_per_day: int | None = Field(default=None, ge=0)


class PersonTokens(BaseModel):
    """The daily tokens of the signed-in person, all projects together."""

    # None: no limit.
    tokens_per_day: int | None
    tokens_today: int


class ProjectQuota(QuotaSettings):
    """The limits of a project and its use today (UTC)."""

    project: str
    day: date
    requests_today: int
    tokens_today: int
    person: PersonTokens


class EverybodyTokens(BaseModel):
    """The daily tokens of each person without a number of their own. None:
    no limit."""

    tokens_per_day: int | None = Field(ge=0)


class OwnTokens(BaseModel):
    """The daily tokens of one person. None: the number for everybody."""

    tokens_per_day: int | None = Field(ge=0)


class PersonLimit(BaseModel):
    username: str
    display_name: str
    # The number of this person; None: the one for everybody.
    own: int | None
    tokens_today: int


class PersonLimits(BaseModel):
    """Everybody's daily tokens (platform admin)."""

    tokens_per_day: int | None
    people: list[PersonLimit]
