"""The project and the person, or the run, that a lab call belongs to."""

from contextvars import ContextVar
from typing import ClassVar


class LabSpace:
    """A lab keeps facts, threads and results apart for each project, and what
    it remembers apart for each owner: a person, or one run. The run sets its
    space once, and each lab call of its nodes carries it. The names come from
    the studio only; a header of the browser does not reach a lab."""

    HEADER: ClassVar[str] = "X-Evenbeam-Project"
    OWNER: ClassVar[str] = "X-Evenbeam-Owner"
    _space: ClassVar[ContextVar[dict[str, str] | None]] = ContextVar(
        "lab_space", default=None
    )

    @classmethod
    def enter(cls, project_id: int, owner: str) -> None:
        cls._space.set(cls.of(project_id, owner))

    @classmethod
    def headers(cls) -> dict[str, str]:
        return cls._space.get() or {}

    @classmethod
    def of(cls, project_id: int, owner: str) -> dict[str, str]:
        return {cls.HEADER: str(project_id), cls.OWNER: owner}

    @staticmethod
    def user(user_id: int) -> str:
        return f"user-{user_id}"

    @staticmethod
    def run(run_id: str) -> str:
        return f"run-{run_id}"
