"""The agent_flow node: every question goes through all steps of an agent."""

import asyncio
from typing import Any

from pydantic import Field, field_validator

from evenbeam.assets.refs import AssetRefs
from evenbeam.client.patient import PatientChat
from evenbeam.engine import Node, NodeSpec, Port, PortType, RunContext
from evenbeam.flow import (
    AgentFlow,
    DocumentSearch,
    FlowAnswer,
    FlowRules,
    FlowRunner,
    StepResult,
)

from .generate import GenerateConfig, GenerateNode
from .payloads import Dataset, DatasetItem, Prediction, Predictions


class AgentFlowConfig(GenerateConfig):
    flow: AgentFlow = Field(description="The steps from a question to the answer")

    @field_validator("flow")
    @classmethod
    def _fixed_documents(cls, flow: AgentFlow) -> AgentFlow:
        """A name can mean another document tomorrow, and a run must not."""
        for step in flow.searches():
            if not AssetRefs.is_sha256(step.corpus_ref):
                raise ValueError(
                    f"the step '{step.name}' needs the sha256 of a corpus version"
                )
        return flow


class AgentFlowNode(Node):
    """Like generate, with the whole flow in place of one call. The answer of
    the last step is the prediction, its time is the time of all steps, and
    each row keeps what every step gave."""

    spec = NodeSpec(
        type="agent_flow",
        title="Agent flow",
        category="generate",
        description="Every question goes through all steps of an agent.",
        inputs=[Port(name="dataset", type=PortType.DATASET)],
        outputs=[Port(name="predictions", type=PortType.PREDICTIONS)],
        timeout_s=7200,
    )
    config_model = AgentFlowConfig
    config: AgentFlowConfig

    async def run(self, inputs: dict[str, Any], context: RunContext) -> dict[str, Any]:
        dataset: Dataset = inputs["dataset"]
        flow = self.config.flow
        self._check(dataset, flow)
        runner = FlowRunner(
            PatientChat(self.resources["chat_client"]),
            DocumentSearch(self.resources["uploads_dir"], self.resources["lab_client"]),
        )
        limit = asyncio.Semaphore(self.config.concurrency)
        wanted = [
            (item, rerun)
            for rerun in range(self.config.reruns)
            for item in dataset.items
        ]
        kept = await context.answers.begin(context.run_id, self.node_id, len(wanted))
        done = await asyncio.gather(
            *(
                self._answer(context, kept, runner, limit, item, rerun)
                for item, rerun in wanted
            ),
            return_exceptions=True,
        )
        rows = [row for row in done if isinstance(row, Prediction)]
        GenerateNode.check_all_asked(done, len(rows))
        failed = [row for row in rows if row.error is not None]
        if rows and len(failed) == len(rows):
            raise RuntimeError(
                f"all {len(rows)} questions failed. First: {failed[0].error}"
            )
        return {
            "predictions": Predictions(
                model=flow.models()[-1],
                prompt=flow.steps[-1].name,
                dataset_hash=dataset.content_hash,
                reruns=self.config.reruns,
                rows=rows,
            )
        }

    async def _answer(
        self,
        context: RunContext,
        kept: dict[tuple[str, int], dict[str, Any]],
        runner: FlowRunner,
        limit: asyncio.Semaphore,
        item: DatasetItem,
        rerun: int,
    ) -> Prediction:
        """The answer that an earlier run has, or a new one."""
        if (item.id, rerun) in kept:
            return Prediction.model_validate(kept[item.id, rerun])
        async with limit:
            answer = await runner.answer(self.config.flow, item.fields)
        row = self._row(item, rerun, answer)
        if row.error is None:
            await context.answers.add(
                context.run_id,
                self.node_id,
                item.id,
                rerun,
                row.model_dump(mode="json"),
            )
        return row

    @classmethod
    def _row(cls, item: DatasetItem, rerun: int, answer: FlowAnswer) -> Prediction:
        return Prediction(
            item_id=item.id,
            rerun=rerun,
            output=answer.output,
            expected=item.expected,
            latency_s=answer.latency_s if answer.error is None else None,
            ttft_s=answer.ttft_s,
            load_s=answer.load_s,
            prompt_tokens=sum(step.prompt_tokens or 0 for step in answer.steps),
            completion_tokens=sum(step.completion_tokens or 0 for step in answer.steps),
            cut=answer.steps[-1].cut,
            error=answer.error,
            steps=[cls._judged(step, item) for step in answer.steps],
        )

    @staticmethod
    def _judged(step: StepResult, item: DatasetItem) -> StepResult:
        """Is the right document in the pieces? Only a question with the field
        ``expected_source`` can tell: a name or a phrase of that document."""
        source = str(item.fields.get(FlowRules.EXPECTED_SOURCE) or "").strip()
        if step.kind != "search" or not source:
            return step
        found = source.casefold() in (step.output or "").casefold()
        return step.model_copy(update={"source_found": found})

    @staticmethod
    def _check(dataset: Dataset, flow: AgentFlow) -> None:
        if problem := FlowRules.problem(flow):
            raise ValueError(problem)
        for item in dataset.items:
            missing = [name for name in flow.inputs() if name not in item.fields]
            if missing:
                raise ValueError(
                    f"the flow needs {missing}, which item '{item.id}' does not have"
                )
