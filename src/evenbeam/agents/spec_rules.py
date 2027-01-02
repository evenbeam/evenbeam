"""What a new version must have to work at all."""

from typing import Any, ClassVar

from evenbeam.errors import InvalidInputError
from evenbeam.flow import FlowRules, ModelStep
from evenbeam.prompt_text import PromptText

from .models import AgentType, VersionSpec


class SpecRules:
    """Refuses a version that could only fail in its gate. Older versions
    stay as they are: the rules are for new ones."""

    # Parameter -> its type, least and most value.
    PARAMS: ClassVar[dict[str, tuple[type, float, float]]] = {
        "temperature": (float, 0.0, 2.0),
        "max_tokens": (int, 1, 32768),
    }

    @classmethod
    def check(cls, spec: VersionSpec, models: set[str] | None, agent_type: str) -> None:
        """``models``: the names that the gateway serves; None: unknown."""
        for name in [spec.model, *cls._step_models(spec)]:
            if models is not None and name not in models:
                raise InvalidInputError(f"the gateway has no model '{name}'")
        if spec.tools:
            raise InvalidInputError(
                "an agent cannot call tools yet, so the tools would have no effect"
            )
        # The prompt of a code reviewer is the rules of the team, no question.
        asks = agent_type != AgentType.CODE.value
        if asks and (problem := PromptText(spec.prompt.template).problem()):
            raise InvalidInputError(problem)
        for name, value in spec.params.items():
            cls._check_param(name, value)
        cls._check_flow(spec, asks)

    @staticmethod
    def _step_models(spec: VersionSpec) -> list[str]:
        return [step.model for step in spec.steps or [] if isinstance(step, ModelStep)]

    @staticmethod
    def _check_flow(spec: VersionSpec, asks: bool) -> None:
        if not asks:
            if spec.steps:
                raise InvalidInputError(
                    "a code agent has one step: the review lab reads the code"
                )
            return
        if spec.steps and (spec.corpus_ref or spec.rag):
            raise InvalidInputError(
                "give the documents in a search step, not also in corpus_ref or rag"
            )
        if spec.corpus_ref and not spec.searches_context():
            raise InvalidInputError(
                "the prompt does not use the documents. Put {context} where their"
                " text goes"
            )
        if spec.rag and not spec.corpus_ref:
            raise InvalidInputError(
                "the search settings need a corpus: without one nothing is searched"
            )
        try:
            flow = spec.flow()
        except ValueError as error:
            raise InvalidInputError(
                f"the search settings do not work: {error}"
            ) from None
        if problem := FlowRules.problem(flow):
            raise InvalidInputError(problem)

    @classmethod
    def _check_param(cls, name: str, value: Any) -> None:
        rule = cls.PARAMS.get(name)
        if rule is None:
            raise InvalidInputError(
                f"the parameter '{name}' has no effect here. Known parameters:"
                f" {', '.join(cls.PARAMS)}"
            )
        kind, least, most = rule
        kinds = (int, float) if kind is float else (int,)
        if (
            isinstance(value, bool)
            or not isinstance(value, kinds)
            or not least <= value <= most
        ):
            raise InvalidInputError(f"{name} must be a number from {least} to {most}")
