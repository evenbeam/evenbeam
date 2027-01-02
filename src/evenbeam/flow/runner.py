"""Runs a flow for one question."""

import time
from typing import Any, Protocol

from evenbeam.client.errors import LabCallError, NotAskedError
from evenbeam.client.models import ChatMessage
from evenbeam.client.patient import ChatClient
from evenbeam.prompt_text import PromptText

from .models import AgentFlow, FlowAnswer, ModelStep, SearchStep, StepResult


class Search(Protocol):
    async def find(self, step: SearchStep, query: str) -> list[str]: ...


class FlowRunner:
    """The gate, the Studio and the live address all use this class.

    A step that fails ends the question: the later steps have nothing to work
    with. A quota or a service that does not answer is no fault of the agent
    and raises NotAskedError.
    """

    def __init__(self, chat: ChatClient, search: Search) -> None:
        self._chat = chat
        self._search = search

    async def answer(self, flow: AgentFlow, fields: dict[str, Any]) -> FlowAnswer:
        """``flow`` names each corpus by its sha256."""
        values = dict(fields)
        steps: list[StepResult] = []
        ttft_s: float | None = None
        for step in flow.steps:
            if isinstance(step, SearchStep):
                result = await self._find(step, values)
            else:
                result, first_s = await self._ask(step, values)
                if first_s is not None and step is flow.steps[-1]:
                    ttft_s = sum(done.latency_s for done in steps) + first_s
            steps.append(result)
            if result.error is not None:
                break
            values[step.name] = result.output
        last = steps[-1]
        failed = last.error is not None
        reason = last.error if flow.single else f"step '{last.name}': {last.error}"
        return FlowAnswer(
            output=None if failed else last.output,
            latency_s=sum(step.latency_s for step in steps),
            error=reason if failed else None,
            ttft_s=ttft_s,
            load_s=sum(step.load_s for step in steps),
            steps=steps,
        )

    async def _find(self, step: SearchStep, values: dict[str, Any]) -> StepResult:
        start = time.perf_counter()
        try:
            pieces = await self._search.find(step, PromptText(step.query).fill(values))
        except LabCallError as error:
            raise NotAskedError(
                "the document search does not answer. Try again in a minute"
            ) from error
        return StepResult(
            name=step.name,
            kind="search",
            output="\n\n".join(pieces),
            pieces=pieces,
            latency_s=time.perf_counter() - start,
        )

    async def _ask(
        self, step: ModelStep, values: dict[str, Any]
    ) -> tuple[StepResult, float | None]:
        """The result, and the seconds to the first token."""
        messages = [
            ChatMessage(role="user", content=PromptText(step.template).fill(values))
        ]
        if step.system:
            messages.insert(0, ChatMessage(role="system", content=step.system))
        start = time.perf_counter()
        try:
            reply = await self._chat.chat(
                step.model, messages, step.temperature, step.max_tokens
            )
        except NotAskedError:
            raise
        # A model that fails gives a failed step; the other questions go on.
        except Exception as error:  # noqa: BLE001
            failed = StepResult(
                name=step.name,
                kind="model",
                model=step.model,
                latency_s=time.perf_counter() - start,
                error=f"{type(error).__name__}: {error}",
            )
            return failed, None
        done = StepResult(
            name=step.name,
            kind="model",
            model=step.model,
            output=reply.output,
            latency_s=reply.latency_s,
            load_s=reply.load_s,
            prompt_tokens=reply.prompt_tokens,
            completion_tokens=reply.completion_tokens,
            cut=reply.cut,
        )
        return done, reply.ttft_s
