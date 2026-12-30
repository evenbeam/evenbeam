"""The inputs of a gate as the gateway resolves them when the gate starts."""

from typing import Any, Protocol

from evenbeam.agents import VersionSpec
from evenbeam.assets.documents import FlowDocuments
from evenbeam.flow import ModelStep

from .models import ResolvedInputs, ResolvedModel, Suite
from .suites import SuiteStore


class ModelDirectory(Protocol):
    """The part of the gateway client that the resolver uses."""

    async def model_providers(self) -> dict[str, str] | None: ...

    async def tags(self) -> list[dict[str, Any]] | None: ...


class InputResolver:
    """Records provider, upstream model and Ollama digest of each model of a
    gate, with the dataset, corpus and saved prompt. When the gateway does
    not answer, the model fields stay empty: the gate still runs."""

    def __init__(self, gateway: ModelDirectory | None, suites: SuiteStore) -> None:
        self.gateway = gateway
        self._suites = suites

    async def resolve(
        self,
        candidate: VersionSpec,
        baseline: VersionSpec | None,
        suite: Suite,
        documents: dict[str, str] | None = None,
    ) -> ResolvedInputs:
        """``documents``: corpus name -> sha256, as the version searches them
        now."""
        providers, tags = await self._lookup()
        # The judge of the gate, else the one that the version names.
        judge = suite.judge.model if suite.judge else candidate.judge
        return ResolvedInputs(
            candidate=self._model(candidate.model, providers, tags),
            baseline=self._model(baseline.model, providers, tags) if baseline else None,
            judge=self._model(judge, providers, tags) if judge else None,
            dataset_sha256=self._suites.dataset_sha256(suite),
            corpus_sha256=FlowDocuments.fingerprint(documents or {}),
            documents=documents or {},
            prompt_ref=candidate.prompt_ref,
            steps=[
                self._model(step.model, providers, tags)
                for step in candidate.steps or []
                if isinstance(step, ModelStep)
            ],
        )

    async def _lookup(self) -> tuple[dict[str, str], dict[str, dict[str, Any]]]:
        if self.gateway is None:
            return {}, {}
        providers = await self._call("model_providers") or {}
        tags = await self._call("tags") or []
        return providers, {item.get("name", ""): item for item in tags}

    async def _call(self, name: str) -> Any:
        # A test double may not have the method.
        method = getattr(self.gateway, name, None)
        return await method() if method is not None else None

    @staticmethod
    def _model(
        name: str, providers: dict[str, str], tags: dict[str, dict[str, Any]]
    ) -> ResolvedModel:
        entry = tags.get(name) or tags.get(f"{name}:latest") or {}
        # None: the gateway did not say. The name itself would hide that an
        # alias moved to another model.
        upstream = entry.get("model")
        details = entry.get("details") or {}
        provider = providers.get(name) or details.get("provider")
        # An alias of an Ollama model: the digest is on the upstream entry.
        weights = entry if entry.get("digest") else tags.get(upstream or "") or {}
        return ResolvedModel(
            name=name,
            provider=provider or None,
            upstream=upstream,
            digest=weights.get("digest"),
        )
