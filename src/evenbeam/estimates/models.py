"""Models of the estimates."""

from typing import Any

from pydantic import BaseModel, Field, model_validator

from evenbeam.engine import Workflow
from evenbeam.gates.models import GateRequest


class GateWork(GateRequest):
    agent: str
    version: int = Field(ge=1)
    # The same version on another model. Empty: its own model.
    model: str = ""


class LabWork(BaseModel):
    lab: str
    path: str
    body: dict[str, Any] = {}


class QuestionWork(BaseModel):
    """A text for one model, asked ``times`` times."""

    model: str = Field(min_length=1)
    text: str = Field(default="", max_length=400_000)
    max_tokens: int = Field(default=512, ge=1, le=32768)
    times: int = Field(default=1, ge=1, le=1000)


class EstimateRequest(BaseModel):
    """One kind of work."""

    gate: GateWork | None = None
    workflow: Workflow | None = None
    lab: LabWork | None = None
    questions: list[QuestionWork] | None = Field(default=None, max_length=100)
    # A run that stopped: the answers that are still missing.
    rest_of: str | None = None

    @model_validator(mode="after")
    def _check_one(self) -> "EstimateRequest":
        kinds = [self.gate, self.workflow, self.lab, self.questions, self.rest_of]
        if sum(kind is not None for kind in kinds) != 1:
            raise ValueError("give one of gate, workflow, lab, questions, rest_of")
        return self


class ModelWork(BaseModel):
    """The calls of one model."""

    model: str
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    # Every answer as long as it may be.
    most_tokens: int = 0
    provider: str = ""
    # None: no price is set for the provider.
    cost: float | None = None
    # A local model that is not in memory: its first answer waits until it
    # is. None: nobody knows, or a provider has the model.
    asleep: bool | None = None

    def part(self, left: int, of: int) -> "ModelWork":
        """This work when only ``left`` of ``of`` calls are missing."""
        if left == of:
            return self
        names = ("calls", "prompt_tokens", "completion_tokens", "most_tokens")
        return self.model_copy(
            update={name: -(-getattr(self, name) * left // of) for name in names}
        )


class Estimate(BaseModel):
    calls: int
    # About this many, from the length of the texts and of earlier answers.
    tokens: int
    # Never more than this; None: a lab decides itself.
    most_tokens: int | None
    cost: float | None
    models: list[ModelWork]
    # What the limits of today still give; None: no limit.
    tokens_left: int | None
