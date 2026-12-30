"""Can a flow answer a question at all?"""

from typing import ClassVar

from .models import AgentFlow, ModelStep


class FlowRules:
    """Finds the mistake that every question would run into."""

    # The dataset field that names the right document, for the gate only.
    EXPECTED_SOURCE: ClassVar[str] = "expected_source"

    @classmethod
    def problem(cls, flow: AgentFlow) -> str | None:
        """None: the steps are linked from the first to the last."""
        return cls._names(flow) or cls._order(flow) or cls._links(flow)

    @classmethod
    def _names(cls, flow: AgentFlow) -> str | None:
        seen: set[str] = set()
        for step in flow.steps:
            if step.name in seen:
                return f"two steps have the name '{step.name}'"
            seen.add(step.name)
        if not isinstance(flow.steps[-1], ModelStep):
            return "the last step must be a model: it gives the answer"
        return None

    @classmethod
    def _order(cls, flow: AgentFlow) -> str | None:
        """A step can use only what is there when it runs."""
        last = flow.steps[-1]
        later = {step.name for step in flow.steps}
        for step in flow.steps:
            if step is last:
                # No step comes after it, so its name cannot be meant.
                later.clear()
            for name in step.fields():
                if name in later:
                    return (
                        f"the step '{step.name}' uses {{{name}}}, which comes after it"
                    )
                if name == cls.EXPECTED_SOURCE:
                    return (
                        f"the step '{step.name}' uses {{{name}}}. That field is for"
                        " the gate: with it the agent would see the solution"
                    )
            later.discard(step.name)
        return None

    @classmethod
    def _links(cls, flow: AgentFlow) -> str | None:
        if not flow.inputs():
            return (
                "no step uses a field of the question, so every question gets the"
                " same text. Put it in braces, for example {question}"
            )
        used = {name for step in flow.steps for name in step.fields()}
        for step in flow.steps[:-1]:
            if step.name not in used:
                return (
                    f"no later step uses {{{step.name}}}, so the step"
                    f" '{step.name}' has no effect"
                )
        return None
