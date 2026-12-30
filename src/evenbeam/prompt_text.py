"""The text of a prompt with its fields."""

import re
from typing import Any, ClassVar


class PromptText:
    """``{question}`` takes the field ``question`` of a dataset item. Every
    other brace is text, so a JSON example like ``{"label": "yes"}`` stays as
    it is. ``{{question}}`` is the text ``{question}``."""

    FIELD: ClassVar[re.Pattern[str]] = re.compile(
        r"\{\{|\}\}|\{([^\W\d]\w*)\}", re.UNICODE
    )

    def __init__(self, template: str) -> None:
        self.template = template

    def fields(self) -> list[str]:
        """The field names in order, without repeats."""
        names = [match[1] for match in self.FIELD.finditer(self.template) if match[1]]
        return list(dict.fromkeys(names))

    def fill(self, values: dict[str, Any]) -> str:
        return self.FIELD.sub(lambda match: self._piece(match, values), self.template)

    @staticmethod
    def _piece(match: re.Match[str], values: dict[str, Any]) -> str:
        if match[1]:
            return str(values[match[1]])
        return match[0][0]

    def problem(self) -> str | None:
        """Why the prompt cannot ask a question; None: it can."""
        if not self.template.strip():
            return "the prompt is empty"
        if not self.fields():
            return (
                "the prompt has no field, so every question gets the same text."
                " Put the field of your dataset in braces, for example {question}"
            )
        return None
