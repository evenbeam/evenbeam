"""Tells the tokens and the cost of a piece of work before it starts."""

import json
import logging
from typing import Any

from sqlalchemy import select

from evenbeam.auth import AccessPolicy, Principal
from evenbeam.client.gateway import GatewayChatClient
from evenbeam.client.lab_cost import LabCost
from evenbeam.db import Database
from evenbeam.db.tables import RunRow
from evenbeam.engine import NodeCatalog, RunStatus, Workflow
from evenbeam.errors import InvalidInputError
from evenbeam.gates import GateService
from evenbeam.projects import ProjectScope
from evenbeam.providers import ProviderService
from evenbeam.quotas import QuotaService
from evenbeam.runs import RunStore
from evenbeam.runs.answers import AnswerStore
from evenbeam.runs.models import ModelUsage, RunUsage
from evenbeam.runs.usage import UsageMeter

from .models import Estimate, EstimateRequest, LabWork, ModelWork
from .workflow_work import WorkflowWork

logger = logging.getLogger(__name__)


class EstimateService:
    PERMISSION = "agent.read"
    # The runs whose answers tell how long an answer usually is.
    LOOK_BACK = 3

    def __init__(
        self,
        database: Database,
        policy: AccessPolicy,
        catalog: NodeCatalog,
        store: RunStore,
        gates: GateService,
        providers: ProviderService,
        quotas: QuotaService,
        gateway: GatewayChatClient,
    ) -> None:
        self._database = database
        self._scope = ProjectScope(policy)
        self._catalog = catalog
        self._store = store
        self._gates = gates
        self._providers = providers
        self._quotas = quotas
        self.gateway = gateway

    async def of(
        self, principal: Principal, project: str | None, body: EstimateRequest
    ) -> Estimate:
        async with self._database.session() as session:
            row = await self._scope.require(
                session, principal, project, self.PERMISSION, write=False
            )
            project_id = row.id
        works = await self._works(principal, project, project_id, body)
        usage = await self._providers.price(
            RunUsage(
                models=[
                    ModelUsage(
                        model=work.model,
                        calls=work.calls,
                        prompt_tokens=work.prompt_tokens,
                        completion_tokens=work.completion_tokens,
                    )
                    for work in works
                ],
                prompt_tokens=sum(work.prompt_tokens for work in works),
                completion_tokens=sum(work.completion_tokens for work in works),
            )
        )
        for work, priced in zip(works, usage.models, strict=True):
            work.provider, work.cost = priced.provider or "", priced.cost
        await self._sleepers(works)
        return Estimate(
            calls=sum(work.calls for work in works),
            tokens=usage.prompt_tokens + usage.completion_tokens,
            most_tokens=(
                None if self._lab(body) else sum(work.most_tokens for work in works)
            ),
            cost=usage.cost,
            models=works,
            tokens_left=await self._quotas.tokens_left(principal, project_id),
        )

    async def _sleepers(self, works: list[ModelWork]) -> None:
        tags = {item.get("name"): item for item in await self.gateway.tags() or []}
        local = {name: tag for name, tag in tags.items() if self._is_local(tag)}
        asked = [work for work in works if work.model in local]
        awake = await self.gateway.awake() if asked else None
        if awake is None:
            return
        for work in asked:
            # An alias is in memory with the name of its model.
            upstream = local[work.model].get("model") or work.model
            names = {work.model, upstream, f"{upstream}:latest"}
            work.asleep = not names & awake

    @staticmethod
    def _is_local(tag: dict[str, Any]) -> bool:
        provider = (tag.get("details") or {}).get("provider", "ollama")
        return provider == "ollama" and not tag.get("remote_host")

    def _lab(self, body: EstimateRequest) -> bool:
        """Does a lab make prompts of its own in this work?"""
        if body.workflow is None:
            return body.lab is not None
        return any(
            getattr(self._catalog.get(node.type), "LAB", None)
            or node.type in WorkflowWork.LAB_SETS
            for node in body.workflow.nodes
        )

    async def _works(
        self,
        principal: Principal,
        project: str | None,
        project_id: int,
        body: EstimateRequest,
    ) -> list[ModelWork]:
        if body.lab is not None:
            return self._lab_work(body.lab)
        answers = await self._usual_answers(project_id)
        if body.questions is not None:
            work = WorkflowWork(self._catalog, Workflow(name="", nodes=[]), answers)
            for question in body.questions:
                work.add(
                    question.model,
                    len(question.text),
                    None,
                    question.max_tokens,
                    question.times,
                )
            return work.found()
        workflow = body.workflow
        if body.gate is not None:
            workflow = await self._gates.workflow_of(
                principal,
                project,
                body.gate.agent,
                body.gate.version,
                body.gate,
                body.gate.model,
            )
        kept = 0
        if body.rest_of is not None:
            workflow, kept = await self._rest_of(principal, body.rest_of)
        try:
            works = await WorkflowWork(self._catalog, workflow, answers).models()
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            json.JSONDecodeError,
        ) as error:
            raise InvalidInputError(
                f"the work cannot be estimated yet: {error}"
            ) from error
        calls = sum(work.calls for work in works)
        return [work.part(max(0, calls - kept), calls) for work in works]

    async def _rest_of(self, principal: Principal, run_id: str) -> tuple[Workflow, int]:
        """The workflow of a run and the answers that it kept."""
        async with self._database.session() as session:
            project = await self._store.project_of(session, run_id)
            await self._scope.check(session, principal, project, self.PERMISSION)
            kept = (await AnswerStore.counts(session, [run_id])).get(run_id, 0)
        return (await self._store.get(run_id)).workflow, kept

    @staticmethod
    def _lab_work(body: LabWork) -> list[ModelWork]:
        cost = LabCost.of(body.lab, body.path, body.body)
        name = body.body.get("model")
        return [
            ModelWork(
                model=name if isinstance(name, str) and name else f"{body.lab} lab",
                calls=cost.calls,
                prompt_tokens=cost.tokens,
                most_tokens=cost.tokens,
            )
        ]

    async def _usual_answers(self, project_id: int) -> dict[str, int]:
        """The mean length of an answer, by model, from the last runs."""
        async with self._database.session() as session:
            ids = (
                await session.scalars(
                    select(RunRow.id)
                    .where(
                        RunRow.project_id == project_id,
                        RunRow.status == RunStatus.SUCCEEDED.value,
                    )
                    .order_by(RunRow.created_at.desc())
                    .limit(self.LOOK_BACK)
                )
            ).all()
        calls: dict[str, int] = {}
        tokens: dict[str, int] = {}
        for run_id in ids:
            usage = UsageMeter().count((await self._store.get(run_id)).nodes)
            for model in usage.models if usage else []:
                calls[model.model] = calls.get(model.model, 0) + model.calls
                tokens[model.model] = (
                    tokens.get(model.model, 0) + model.completion_tokens
                )
        return {
            name: -(-tokens[name] // count) for name, count in calls.items() if count
        }
