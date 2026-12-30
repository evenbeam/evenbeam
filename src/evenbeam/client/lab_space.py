"""The project that a lab call belongs to."""

from contextvars import ContextVar
from typing import ClassVar


class LabSpace:
    """A lab keeps facts, threads and results apart for each project. The run
    sets its project once, and each lab call of its nodes carries it."""

    HEADER: ClassVar[str] = "X-Evenbeam-Project"
    _project: ClassVar[ContextVar[int | None]] = ContextVar("lab_project", default=None)

    @classmethod
    def enter(cls, project_id: int | None) -> None:
        cls._project.set(project_id)

    @classmethod
    def headers(cls) -> dict[str, str]:
        project_id = cls._project.get()
        return {} if project_id is None else cls.of(project_id)

    @classmethod
    def of(cls, project_id: int) -> dict[str, str]:
        return {cls.HEADER: str(project_id)}
