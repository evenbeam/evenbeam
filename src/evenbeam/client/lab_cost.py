"""The model calls of one request to a lab."""

from typing import Any, ClassVar

from pydantic import BaseModel, Field

from .spending import ModelUse


class LabCalls(BaseModel):
    """About how many calls, and the tokens of one of them."""

    calls: int
    tokens_each: int
    models: set[str] = Field(default_factory=set)

    @property
    def tokens(self) -> int:
        return self.calls * self.tokens_each

    @property
    def use(self) -> ModelUse:
        return ModelUse.shared(self.models, self.calls, self.tokens)


class LabCost:
    """The labs make their own prompts, so this is an estimate before the
    request. The lab tells the real count with its answer."""

    NONE: ClassVar[LabCalls] = LabCalls(calls=0, tokens_each=0)
    SHORT: ClassVar[int] = 700
    LONG: ClassVar[int] = 1500
    CHARS_PER_TOKEN: ClassVar[int] = 3

    @classmethod
    def of(cls, lab: str, path: str, body: dict[str, Any] | None) -> LabCalls:
        cost = cls._calls(lab, path, body or {})
        return cost.model_copy(update={"models": cls._models(body or {})})

    @staticmethod
    def _models(body: dict[str, Any]) -> set[str]:
        """The embedding model of a search makes no answer: it has no tokens."""
        found: set[str] = set()
        for name, value in body.items():
            if name.startswith("embed") or not name.endswith(("model", "models")):
                continue
            values = value if isinstance(value, list) else [value]
            found |= {one for one in values if isinstance(one, str) and one}
        return found

    @classmethod
    def _calls(cls, lab: str, path: str, body: dict[str, Any]) -> LabCalls:
        match lab, path.strip("/").split("/")[-1]:
            case "rag", "benchmark":
                configs = (
                    cls._count(body, "chunk_sizes")
                    * cls._count(body, "chunk_overlaps")
                    * cls._count(body, "models")
                )
                # An answer, and a judge that reads it.
                per_query = 2 if body.get("judge_model") else 1
                calls = configs * cls._count(body, "test_queries") * per_query
                return LabCalls(calls=calls, tokens_each=cls.SHORT)
            case "prompt", "run":
                return LabCalls(
                    calls=int(body.get("repeats") or 1),
                    tokens_each=cls.SHORT + cls._text(body),
                )
            case "prompt", "evaluate":
                # An answer, and a judge that reads it.
                calls = 2 * cls._count(body, "questions")
                return LabCalls(calls=calls, tokens_each=cls.LONG)
            case "review", "review":
                return LabCalls(calls=1, tokens_each=cls.LONG + cls._text(body))
            case "schema", "extract":
                return LabCalls(calls=1, tokens_each=cls.LONG + cls._text(body))
            case "schema", "empty-input":
                return LabCalls(calls=cls._count(body, "texts"), tokens_each=cls.LONG)
            case "memory", "chat":
                # The answer, and a look for facts to remember.
                return LabCalls(calls=2, tokens_each=cls.SHORT + cls._text(body))
            case "memory", "consistency":
                return LabCalls(calls=12, tokens_each=cls.SHORT)
            case _, "feedback" | "extract-document" | "retrieve":
                return cls.NONE
        return LabCalls(calls=1, tokens_each=cls.LONG + cls._text(body))

    @staticmethod
    def _count(body: dict[str, Any], name: str) -> int:
        value = body.get(name)
        return max(1, len(value)) if isinstance(value, list) else 1

    @classmethod
    def _text(cls, body: dict[str, Any]) -> int:
        return (
            sum(len(value) for value in body.values() if isinstance(value, str))
            // cls.CHARS_PER_TOKEN
        )
