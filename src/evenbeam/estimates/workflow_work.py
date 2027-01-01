"""Reads a workflow and adds up the model calls that it will make."""

from typing import Any, ClassVar

from evenbeam.client.lab_cost import LabCost
from evenbeam.client.metered import MeteredChat
from evenbeam.engine import NodeCatalog, Workflow, WorkflowNode
from evenbeam.nodes.payloads import DatasetItem
from evenbeam.prompt_text import PromptText

from .models import ModelWork


class WorkflowWork:
    """Only the datasets are read: nothing runs."""

    CHARS_PER_TOKEN: ClassVar[int] = 3
    # An answer of a model that the project did not ask yet.
    ANSWER: ClassVar[int] = 120
    LAB_SETS: ClassVar[dict[str, tuple[str, str]]] = {
        "code_review_set": ("review", "/review"),
        "schema_extract_set": ("schema", "/extract"),
        "memory_chat_set": ("memory", "/chat"),
    }

    def __init__(
        self, catalog: NodeCatalog, workflow: Workflow, answers: dict[str, int]
    ) -> None:
        """``answers``: the usual tokens of an answer of each model."""
        self._catalog = catalog
        self._workflow = workflow
        self._answers = answers
        self._items: dict[str, list[DatasetItem]] = {}
        self._found: dict[str, ModelWork] = {}

    async def models(self) -> list[ModelWork]:
        for node in self._workflow.nodes:
            if node.type == "dataset_loader":
                loader = self._catalog.create(node.id, node.type, node.config)
                self._items[node.id] = (await loader.run({}, None))["dataset"].items
        for node in self._workflow.nodes:
            self._read(node)
        return list(self._found.values())

    def _read(self, node: WorkflowNode) -> None:
        config = node.config
        match node.type:
            case "generate":
                self._generate(node)
            case "agent_flow":
                self._flow(node)
            case "model_judge" | "faithfulness":
                for item in self._rows(node):
                    asked = self._length(item.fields) + 400
                    self.add(
                        config.get("judge_model", ""), asked + self.ANSWER * 3, 5, 1024
                    )
            case kind if kind in self.LAB_SETS:
                model = self._above(node, "model_ref")
                for item in self._rows(node):
                    self._lab(
                        *self.LAB_SETS[kind], item.fields, self._name(model, config)
                    )
            case kind:
                lab = self._catalog.get(kind)
                if getattr(lab, "PATH", None) and getattr(lab, "LAB", None):
                    self._lab(lab.LAB, lab.PATH, config, config.get("model") or "")

    def _generate(self, node: WorkflowNode) -> None:
        model, prompt = (
            self._above(node, "model_ref"),
            self._above(node, "prompt_template"),
        )
        if model is None or prompt is None:
            return
        most = int(model.config.get("max_tokens") or 512)
        system = len(str(prompt.config.get("system") or ""))
        template = PromptText(str(prompt.config.get("template") or ""))
        for item in self._rows(node):
            asked = system + len(template.fill(item.fields))
            self.add(
                self._name(model, {}),
                asked,
                None,
                most,
                int(node.config.get("reruns") or 1),
            )

    def _flow(self, node: WorkflowNode) -> None:
        steps = (node.config.get("flow") or {}).get("steps") or []
        for item in self._rows(node):
            values: dict[str, Any] = dict(item.fields)
            for step in steps:
                if step.get("kind") == "search":
                    size = int(step.get("chunk_size") or 300)
                    values[step["name"]] = "x" * size * int(step.get("top_k") or 2)
                    continue
                model = step["model"]
                asked = len(str(step.get("system") or "")) + len(
                    PromptText(step["template"]).fill(values)
                )
                most = int(step.get("max_tokens") or 512)
                times = int(node.config.get("reruns") or 1)
                self.add(model, asked, None, most, times)
                usual = self._answers.get(model, self.ANSWER)
                values[step["name"]] = "x" * usual * self.CHARS_PER_TOKEN

    def _lab(self, lab: str, path: str, body: dict[str, Any], model: str) -> None:
        cost = LabCost.of(lab, path, body)
        if cost.calls:
            work = self._work(model or f"{lab} lab")
            work.calls += cost.calls
            work.prompt_tokens += cost.tokens
            work.most_tokens += cost.tokens

    def add(
        self, model: str, chars: int, answer: int | None, most: int, times: int = 1
    ) -> None:
        """``chars``: the length of the question. ``answer`` None: as long
        as the answers of this model usually are."""
        usual = self._answers.get(model, self.ANSWER) if answer is None else answer
        work = self._work(model)
        work.calls += times
        work.prompt_tokens += times * (chars // self.CHARS_PER_TOKEN + 10)
        work.completion_tokens += times * min(usual, most)
        longest = chars // MeteredChat.CHARS_PER_TOKEN + 2 * MeteredChat.PER_MESSAGE
        work.most_tokens += times * (longest + most)

    def found(self) -> list[ModelWork]:
        return list(self._found.values())

    def _work(self, model: str) -> ModelWork:
        return self._found.setdefault(model, ModelWork(model=model))

    def _rows(self, node: WorkflowNode) -> list[DatasetItem]:
        source = self._above(node, "dataset_loader")
        return self._items.get(source.id, []) if source else []

    def _above(self, node: WorkflowNode, kind: str) -> WorkflowNode | None:
        """The nearest node of this kind before ``node``."""
        seen, level = {node.id}, [node.id]
        while level:
            before = [
                edge.source for edge in self._workflow.edges if edge.target in level
            ]
            level = [found for found in dict.fromkeys(before) if found not in seen]
            seen.update(level)
            for name in level:
                found = self._workflow.node(name)
                if found is not None and found.type == kind:
                    return found
        return None

    @staticmethod
    def _name(model: WorkflowNode | None, config: dict[str, Any]) -> str:
        source = model.config if model else config
        return source.get("model") or source.get("alias") or ""

    @staticmethod
    def _length(fields: dict[str, Any]) -> int:
        return sum(len(str(value)) for value in fields.values())
