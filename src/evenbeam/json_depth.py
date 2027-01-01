"""JSON that is nested too deep: Python and pydantic give up on it, each at
another depth, and then a page shows an error of the server."""

import json
import re
from typing import Any, ClassVar

from evenbeam.errors import InvalidInputError


class JsonDepth:
    # Real data has less than ten levels.
    MAX: ClassVar[int] = 100
    MESSAGE: ClassVar[str] = "the JSON has too many levels inside each other"
    # A whole string, so that a bracket inside a text does not count.
    _PARTS: ClassVar[re.Pattern[str]] = re.compile(
        r'"(?:[^"\\]|\\.)*"|[\[{]|[\]}]', re.DOTALL
    )

    @classmethod
    def is_deep(cls, text: str) -> bool:
        if text.count("[") + text.count("{") <= cls.MAX:
            return False
        depth = 0
        for part in cls._PARTS.finditer(text):
            first = part[0][0]
            if first in "[{":
                depth += 1
                if depth > cls.MAX:
                    return True
            elif first in "]}":
                depth -= 1
        return False

    @classmethod
    def loads(cls, text: str) -> Any:
        """``json.loads`` for a text from outside."""
        if cls.is_deep(text):
            raise InvalidInputError(cls.MESSAGE)
        return json.loads(text)
