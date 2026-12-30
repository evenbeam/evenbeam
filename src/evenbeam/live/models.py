"""A question to an agent, its answer, and the use of a day."""

from datetime import date
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from evenbeam.flow import AgentFlow


class FlowTrial(BaseModel):
    """A flow of the Studio, also one that nobody saved yet, and the fields
    of one question."""

    flow: AgentFlow
    fields: dict[str, str] = Field(max_length=50)


class LiveQuestion(BaseModel):
    """The fields that the prompts of the agent use. Most agents need
    ``question`` only."""

    model_config = ConfigDict(
        extra="allow",
        json_schema_extra={"example": {"question": "Can I return it?"}},
    )

    question: str | None = None

    def fields(self) -> dict[str, Any]:
        return self.model_dump(exclude_none=True)


class LiveAnswer(BaseModel):
    answer: str
    # The version that answered, e.g. "support/triage@v4".
    version: str


class LiveUse(BaseModel):
    """What the live address did today (UTC). No text is kept, only counts."""

    day: date
    answers: int
    errors: int
    p95_s: float | None
    # The daily limit is one of the project and counts its model calls: an
    # agent with two models uses two for one answer. None: no limit.
    project_requests: int
    project_limit: int | None
