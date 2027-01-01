"""The generate node: batch inference through the gateway."""

import asyncio
from typing import Any

from pydantic import Field

from evenbeam.client.errors import NotAskedError
from evenbeam.client.models import ChatMessage
from evenbeam.client.patient import ChatClient, PatientChat
from evenbeam.engine import Node, NodeConfig, NodeSpec, Port, PortType, RunContext
from evenbeam.prompt_text import PromptText

from .payloads import (
    Dataset,
    DatasetItem,
    ModelRef,
    Prediction,
    Predictions,
    PromptTemplate,
)


class GenerateConfig(NodeConfig):
    # More than one rerun gives the input of determinism_check.
    reruns: int = Field(default=1, ge=1, le=10)
    # Calls in flight from this node. The gateway also limits each provider.
    concurrency: int = Field(default=4, ge=1, le=64)


class GenerateNode(Node):
    """Runs every dataset item ``reruns`` times through one model and prompt.

    An error of the model is recorded in its row (error, no output) and the
    other calls continue. A question that the model did not get, because of a
    full quota or a lost connection, is no wrong answer: the node fails and
    the answers so far stay, so a later run asks only the rest.
    """

    spec = NodeSpec(
        type="generate",
        title="Generate",
        category="generate",
        description="Batch inference through the gateway, with timing and tokens.",
        inputs=[
            Port(name="dataset", type=PortType.DATASET),
            Port(name="model", type=PortType.MODEL),
            Port(name="prompt", type=PortType.PROMPT),
        ],
        outputs=[Port(name="predictions", type=PortType.PREDICTIONS)],
        timeout_s=3600,
    )
    config_model = GenerateConfig
    config: GenerateConfig

    async def run(self, inputs: dict[str, Any], context: RunContext) -> dict[str, Any]:
        dataset: Dataset = inputs["dataset"]
        model: ModelRef = inputs["model"]
        prompt: PromptTemplate = inputs["prompt"]
        self._check_variables(dataset, prompt)

        client = PatientChat(self.resources["chat_client"])
        limit = asyncio.Semaphore(self.config.concurrency)
        wanted = [
            (item, rerun)
            for rerun in range(self.config.reruns)
            for item in dataset.items
        ]
        kept = await context.answers.begin(context.run_id, self.node_id, len(wanted))
        jobs = [
            self._answer(context, kept, client, limit, model, prompt, item, rerun)
            for item, rerun in wanted
        ]
        done = await asyncio.gather(*jobs, return_exceptions=True)
        rows = [row for row in done if isinstance(row, Prediction)]
        self.check_all_asked(done, len(rows))

        failed = [row for row in rows if row.error is not None]
        if rows and len(failed) == len(rows):
            raise RuntimeError(
                f"all {len(rows)} calls failed. First: {failed[0].error}"
            )
        return {
            "predictions": Predictions(
                model=model.alias,
                prompt=f"{prompt.name}@{prompt.version}",
                dataset_hash=dataset.content_hash,
                reruns=self.config.reruns,
                rows=rows,
            )
        }

    async def _answer(
        self,
        context: RunContext,
        kept: dict[tuple[str, int], dict[str, Any]],
        client: ChatClient,
        limit: asyncio.Semaphore,
        model: ModelRef,
        prompt: PromptTemplate,
        item: DatasetItem,
        rerun: int,
    ) -> Prediction:
        """The answer that an earlier run has, or a new one. A failed call is
        not kept: a later run asks again."""
        if (item.id, rerun) in kept:
            return Prediction.model_validate(kept[item.id, rerun])
        row = await self._predict(client, limit, model, prompt, item, rerun)
        if row.error is None:
            await context.answers.add(
                context.run_id,
                self.node_id,
                item.id,
                rerun,
                row.model_dump(mode="json"),
            )
        return row

    async def _predict(
        self,
        client: ChatClient,
        limit: asyncio.Semaphore,
        model: ModelRef,
        prompt: PromptTemplate,
        item: DatasetItem,
        rerun: int,
    ) -> Prediction:
        messages = [
            ChatMessage(
                role="user", content=PromptText(prompt.template).fill(item.fields)
            )
        ]
        if prompt.system:
            messages.insert(0, ChatMessage(role="system", content=prompt.system))
        async with limit:
            try:
                reply = await client.chat(
                    model.model, messages, model.temperature, model.max_tokens
                )
            except NotAskedError:
                raise
            # One failed call is one failed row; the other calls continue.
            except Exception as error:  # noqa: BLE001
                return Prediction(
                    item_id=item.id,
                    rerun=rerun,
                    output=None,
                    expected=item.expected,
                    latency_s=None,
                    error=f"{type(error).__name__}: {error}",
                )
        return Prediction(
            item_id=item.id,
            rerun=rerun,
            output=reply.output,
            expected=item.expected,
            latency_s=reply.latency_s,
            ttft_s=reply.ttft_s,
            load_s=reply.load_s,
            prompt_tokens=reply.prompt_tokens,
            completion_tokens=reply.completion_tokens,
            cut=reply.cut,
        )

    @staticmethod
    def check_all_asked(done: list[Prediction | BaseException], answered: int) -> None:
        """Raises when the provider stopped before the last question."""
        errors = [error for error in done if isinstance(error, BaseException)]
        for error in errors:
            if not isinstance(error, NotAskedError):
                raise error
        if errors:
            raise NotAskedError(
                f"{answered} of {len(done)} calls have an answer, then the provider"
                f" stopped: {errors[0]}"
            )

    @staticmethod
    def _check_variables(dataset: Dataset, prompt: PromptTemplate) -> None:
        for item in dataset.items:
            missing = [name for name in prompt.variables if name not in item.fields]
            if missing:
                raise ValueError(
                    f"prompt '{prompt.name}' needs {missing}, "
                    f"which item '{item.id}' does not have"
                )
