"""The agent flows inside a workflow."""

from typing import ClassVar

from pydantic import ValidationError

from evenbeam.engine import Workflow
from evenbeam.flow import AgentFlow, CorpusReader


class FlowNodes:
    """A flow reads documents and uses a lab like the nodes of the canvas do,
    so the same checks apply to it."""

    TYPE: ClassVar[str] = "agent_flow"

    @classmethod
    def of(cls, workflow: Workflow) -> list[AgentFlow]:
        """A flow that is not valid is not here: its node refuses it."""
        flows: list[AgentFlow] = []
        for node in workflow.nodes:
            if node.type != cls.TYPE:
                continue
            try:
                flows.append(AgentFlow.model_validate(node.config.get("flow")))
            except ValidationError:
                continue
        return flows

    @classmethod
    def documents(cls, workflow: Workflow) -> set[str]:
        return {
            step.corpus_ref for flow in cls.of(workflow) for step in flow.searches()
        }

    @classmethod
    def labs(cls, workflow: Workflow) -> set[str]:
        return {CorpusReader.LAB} if cls.documents(workflow) else set()
