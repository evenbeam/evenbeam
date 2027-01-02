"""The lab routes that the studio opens to its users."""

import re
from typing import ClassVar

from evenbeam.errors import NotFoundError


class LabPaths:
    """A lab can have more routes than the studio checks (a webhook, the pages
    for developers), so a route that is not here does not exist for a user."""

    READ: ClassVar[frozenset[str]] = frozenset({"GET", "HEAD"})
    UPLOAD: ClassVar[tuple[str, str]] = ("rag", "extract-document")
    ROUTES: ClassVar[dict[str, dict[str, tuple[str, ...]]]] = {
        "rag": {
            "GET": ("health",),
            "POST": ("benchmark", "batch-evaluate", "retrieve", "extract-document"),
        },
        "prompt": {
            "GET": ("health", "prompts", r"prompts/\w[\w.-]*", "diff", "leaderboard"),
            "POST": ("run", "evaluate"),
        },
        "schema": {"GET": ("health",), "POST": ("extract", "probe/empty-input")},
        "memory": {"GET": ("health",), "POST": ("chat", "feedback", "consistency")},
        "review": {"GET": ("health",), "POST": ("review",)},
    }

    @classmethod
    def check(cls, lab: str, method: str, path: str) -> str:
        """The path as the lab gets it, else 404."""
        routes = cls.ROUTES.get(lab)
        if routes is None:
            raise NotFoundError(f"lab '{lab}' does not exist")
        name = "GET" if method.upper() in cls.READ else method.upper()
        if not any(re.fullmatch(known, path) for known in routes.get(name, ())):
            raise NotFoundError(f"lab '{lab}' has no '{method} /{path}'")
        return path

    @classmethod
    def takes_file(cls, lab: str, path: str) -> bool:
        return (lab, path) == cls.UPLOAD
