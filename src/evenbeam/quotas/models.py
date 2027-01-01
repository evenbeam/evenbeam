"""Models of the daily limits."""

from datetime import date
from typing import Annotated, ClassVar, Literal

from pydantic import BaseModel, Field

from evenbeam.client.spending import ModelUse


class Limit(BaseModel):
    """One limit of the day: what is used, and what open calls keep."""

    whose: Literal["project", "person", "everybody"]
    unit: Literal["requests", "tokens"]
    most: int
    used: int
    held: int = 0
    # Only for this model; None: for all models together.
    model: str | None = None
    instead: str | None = None

    OWNERS: ClassVar[dict[str, str]] = {
        "project": "the project has",
        "person": "you have",
        "everybody": "everybody together has",
    }

    def need(self, use: ModelUse) -> int:
        if self.model is not None:
            return use.models[self.model].tokens if self.model in use.models else 0
        return use.calls if self.unit == "requests" else use.tokens

    def refusal(self, use: ModelUse | None = None) -> str:
        owner = self.OWNERS[self.whose]
        left = max(0, self.most - self.used)
        unit = "model requests" if self.unit == "requests" else "tokens"
        if self.model is not None:
            unit = f"{unit} of {self.model}"
        text = f"{owner} {left} of {self.most} {unit} left today"
        if use and left and (need := self.need(use)):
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


class DayTokens(BaseModel):
    """The tokens of all people on one day (UTC)."""

    day: date
    tokens: int


class PersonLimits(BaseModel):
    """Everybody's daily tokens (platform admin)."""

    tokens_per_day: int | None
    people: list[PersonLimit]
    # The last seven days, today too; a day without calls has 0.
    days: list[DayTokens] = []


class ModelLimit(BaseModel):
    """The daily tokens of one model. None: no limit."""

    tokens_per_person: int | None = Field(default=None, ge=0)
    tokens_for_all: int | None = Field(default=None, ge=0)
    # A trial goes on with this model when the limit is used up. A gate never
    # does: it measures the model that it names.
    instead: str | None = Field(default=None, max_length=200)
    # Username -> tokens a day, in place of ``tokens_per_person``.
    people: dict[str, Annotated[int, Field(ge=0)]] = Field(
        default_factory=dict, max_length=1000
    )
    # Project slug -> tokens a day of that project.
    projects: dict[str, Annotated[int, Field(ge=0)]] = Field(
        default_factory=dict, max_length=1000
    )


class ModelLimitChange(ModelLimit):
    model: str = Field(min_length=1, max_length=200)


class ModelTokens(BaseModel):
    """One model: its use today and its limits."""

    model: str
    requests_today: int
    tokens_today: int
    # Username -> tokens today. "" is work that no person started.
    people: dict[str, int]
    limit: ModelLimit | None


class HourTokens(BaseModel):
    """The tokens of one hour (UTC) of today."""

    hour: int
    tokens: int


class ModelTokenReport(BaseModel):
    day: date
    models: list[ModelTokens]
    hours: list[HourTokens]


class OwnModelTokens(BaseModel):
    """What the signed-in person has left of one model today."""

    model: str
    tokens_today: int
    tokens_left: int | None
