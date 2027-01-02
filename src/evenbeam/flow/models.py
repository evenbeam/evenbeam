"""The steps of a flow and what each one gave."""

from typing import Annotated, ClassVar, Literal

from pydantic import BaseModel, Field, model_validator

from evenbeam.prompt_text import PromptText


class FlowStep(BaseModel):
    """The output of a step is a field with its name: a later step uses it in
    its prompt, like a field of the question."""

    NAME: ClassVar[str] = r"^[^\W\d]\w{0,39}$"

    name: str = Field(pattern=NAME)


class SearchStep(FlowStep):
    """Finds the pieces of a document that fit a text."""

    kind: Literal["search"] = "search"
    corpus_ref: str = Field(
        pattern=r"^([0-9a-f]{64}|[a-z0-9][a-z0-9._-]{0,99})$",
        description="sha256 of one corpus version, or the name of a corpus",
    )
    query: str = Field(default="{question}", min_length=1, max_length=2000)
    chunk_size: int = Field(default=300, ge=50, le=4000)
    chunk_overlap: int = Field(default=30, ge=0, le=1000)
    top_k: int = Field(default=2, ge=1, le=20)

    @model_validator(mode="after")
    def _overlap_less_than_size(self) -> "SearchStep":
        if self.chunk_overlap >= self.chunk_size:
            raise ValueError("chunk_overlap must be less than chunk_size")
        return self

    def fields(self) -> list[str]:
        return PromptText(self.query).fields()


class ModelStep(FlowStep):
    """Asks a model."""

    kind: Literal["model"] = "model"
    model: str = Field(min_length=1, max_length=200)
    system: str = Field(default="", max_length=20_000)
    template: str = Field(min_length=1, max_length=20_000)
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    max_tokens: int = Field(default=512, ge=1, le=32768)

    def fields(self) -> list[str]:
        return PromptText(self.template).fields()


Step = Annotated[SearchStep | ModelStep, Field(discriminator="kind")]


class AgentFlow(BaseModel):
    """The steps in their order. The last one gives the answer."""

    steps: list[Step] = Field(min_length=1, max_length=10)

    def inputs(self) -> list[str]:
        """The fields that come from the question, in order."""
        made: set[str] = set()
        needed: dict[str, None] = {}
        for step in self.steps:
            for name in step.fields():
                if name not in made:
                    needed[name] = None
            made.add(step.name)
        return list(needed)

    def models(self) -> list[str]:
        return [step.model for step in self.steps if isinstance(step, ModelStep)]

    def searches(self) -> list[SearchStep]:
        return [step for step in self.steps if isinstance(step, SearchStep)]

    @property
    def single(self) -> bool:
        """One model and nothing else."""
        return len(self.steps) == 1

    def pinned(self, documents: dict[str, str]) -> "AgentFlow":
        """The same flow with the sha256 of each corpus in place of its name."""
        steps = [
            (
                step.model_copy(
                    update={
                        "corpus_ref": documents.get(step.corpus_ref, step.corpus_ref)
                    }
                )
                if isinstance(step, SearchStep)
                else step
            )
            for step in self.steps
        ]
        return self.model_copy(update={"steps": steps})


class StepResult(BaseModel):
    """What one step gave for one question."""

    name: str
    kind: Literal["search", "model"]
    output: str | None = None
    # The pieces that a search found, best first.
    pieces: list[str] = Field(default_factory=list)
    model: str | None = None
    latency_s: float = 0.0
    # Seconds until a cold model was in memory; not in the times above.
    load_s: float = 0.0
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    # The answer reached ``max_tokens``: its end is missing.
    cut: bool = False
    error: str | None = None
    # Is the right document in the pieces? None: the question does not say.
    source_found: bool | None = None


class FlowAnswer(BaseModel):
    """The answer of the last step; None when a step failed."""

    output: str | None
    latency_s: float
    error: str | None = None
    ttft_s: float | None = None
    # Seconds until a cold model was in memory; not in the times above.
    load_s: float = 0.0
    steps: list[StepResult]

    @property
    def calls(self) -> int:
        return sum(step.kind == "model" and step.error is None for step in self.steps)

    @property
    def tokens(self) -> int:
        return sum(
            (step.prompt_tokens or 0) + (step.completion_tokens or 0)
            for step in self.steps
        )
