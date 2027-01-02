"""The models that a request names."""

from typing import Any, ClassVar

from evenbeam.engine import Workflow


class ModelNames:
    """Finds each model in a workflow or a lab call, also in a list and at
    any depth, so a project uses only the providers that it may use."""

    FIELDS: ClassVar[tuple[str, ...]] = ("model", "models")
    ENDINGS: ClassVar[tuple[str, ...]] = ("_model", "_models")

    @classmethod
    def of_workflow(cls, workflow: Workflow) -> set[str]:
        """With the alias of a model node that has no model."""
        names: set[str] = set()
        for node in workflow.nodes:
            names |= cls.of_value(node.config)
            alias = node.config.get("alias")
            if node.type == "model_ref" and isinstance(alias, str) and alias:
                names.add(node.config.get("model") or alias)
        return names

    @classmethod
    def of_value(cls, value: Any, names_model: bool = False) -> set[str]:
        """``names_model``: the value is that of a model field."""
        if isinstance(value, str):
            return {value} if names_model and value else set()
        if isinstance(value, list):
            return set().union(*(cls.of_value(item, names_model) for item in value))
        if isinstance(value, dict):
            return set().union(
                *(cls.of_value(item, cls._is_field(key)) for key, item in value.items())
            )
        return set()

    @classmethod
    def _is_field(cls, name: str) -> bool:
        return name in cls.FIELDS or name.endswith(cls.ENDINGS)
