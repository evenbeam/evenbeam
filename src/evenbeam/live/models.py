"""A question to an agent, its answer, and the use of a day."""

from datetime import date
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from evenbeam.assets import DatasetFields, NumberedRow
from evenbeam.flow import AgentFlow


class FlowTrial(BaseModel):
    """A flow of the Studio, also one that nobody saved yet, and the fields
    of one question."""

    flow: AgentFlow
    fields: dict[str, str] = Field(max_length=50)


class LiveQuestion(BaseModel):
    """The fields that the prompts of the agent use. Most agents need
    ``question`` only."""

    model_config = ConfigDict(
        extra="allow",
        json_schema_extra={"example": {"question": "Can I return it?"}},
    )

    question: str | None = None

    def fields(self) -> dict[str, Any]:
        return self.model_dump(exclude_none=True)


class LiveAnswer(BaseModel):
    answer: str
    # The version that answered, e.g. "support/triage@v4".
    version: str


class LiveUse(BaseModel):
    """What the live address did today (UTC). No text is kept, only counts."""

    day: date
    answers: int
    errors: int
    p95_s: float | None
    # The daily limit is one of the project and counts its model calls: an
    # agent with two models uses two for one answer. None: no limit.
    project_requests: int
    project_limit: int | None


class FileCheck(BaseModel):
    """A file that passed the checks of an upload and is not stored yet. A
    dataset has rows, a document has text. Neither: the text of this PDF
    cannot be read now."""

    rows: int | None = None
    fields: list[str] = []
    sample: list[dict[str, Any]] = []
    # What each field holds: the sent rules, or those found in the rows.
    report: DatasetFields | None = None
    # The rows of ``report.misfits``, so that the user can repair them.
    wrong_rows: list[NumberedRow] = []
    characters: int | None = None
    text: str | None = None


class DocumentText(BaseModel):
    """A part of the text of a document, from the character ``offset`` on."""

    characters: int
    offset: int
    text: str
    # Where the searched words start in the whole text.
    places: list[int] = []


class TextSearch(BaseModel):
    """A part of a document, and the words to find in it. A search is a POST:
    its words can be personal data, and an address stays in logs."""

    find: str = Field(default="", max_length=200)
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=4000, ge=1, le=20_000)


class PieceQuestion(BaseModel):
    """A question to the document search, with the settings of an agent."""

    question: str = Field(min_length=1, max_length=2000)
    chunk_size: int = Field(default=300, ge=50, le=4000)
    chunk_overlap: int = Field(default=30, ge=0, le=1000)
    top_k: int = Field(default=2, ge=1, le=20)

    @model_validator(mode="after")
    def _overlap_less_than_size(self) -> "PieceQuestion":
        if self.chunk_overlap >= self.chunk_size:
            raise ValueError("chunk_overlap must be less than chunk_size")
        return self


class DocumentPieces(BaseModel):
    pieces: list[str]
    # How near each piece is to the question, from 0 to 1. Empty: not known.
    scores: list[float] = []
