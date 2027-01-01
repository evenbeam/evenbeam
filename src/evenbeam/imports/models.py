"""Models of a trace import: the records that a file gives, before they are
mapped to the fields of a golden set."""

from datetime import datetime
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from evenbeam.assets.models import ASSET_NAME


class TraceFormat(str, Enum):
    # One JSON object per line, any keys.
    JSONL = "jsonl"
    # Traces exported from Langfuse: a JSON list, {"data": [...]} or JSONL.
    LANGFUSE = "langfuse"
    # OTLP JSON of an OpenTelemetry collector, with the GenAI conventions.
    OTEL = "otel"


class TraceMessage(BaseModel):
    role: str
    content: str


class TraceRecord(BaseModel):
    """One model call of a trace, in one shape for every format.

    ``source`` is the record as the file has it, so a mapping can name any
    of its fields (e.g. ``source.metadata.expected``).
    """

    trace_id: str
    model: str | None = None
    timestamp: str | None = None
    messages: list[TraceMessage] = Field(default_factory=list)
    output: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    source: dict[str, Any] = Field(default_factory=dict)


class SkippedRecord(BaseModel):
    # The 1-based position of the record in the file (a line for JSONL).
    position: int
    reason: str


class TraceReadReport(BaseModel):
    format: TraceFormat
    records: list[TraceRecord]
    skipped: list[SkippedRecord]


class FieldMapping(BaseModel):
    """Target field of the golden set → path in a trace record.

    Paths: ``last_user``, ``first_user``, ``system``, ``output``, ``model``,
    ``trace_id``, ``metadata.<key>`` and ``source.<key>[.<key>|.<index>]``.
    """

    fields: dict[str, str] = Field(min_length=1)


class MappedRow(BaseModel):
    trace_id: str
    fields: dict[str, Any]
    # Target fields whose path gave no value; the user fills them in review.
    missing: list[str]


class CandidateStatus(str, Enum):
    PENDING = "pending"
    ACCEPTED = "accepted"
    REJECTED = "rejected"


class CandidateCounts(BaseModel):
    pending: int = 0
    accepted: int = 0
    rejected: int = 0


class ImportRecord(BaseModel):
    id: int
    project: str
    format: TraceFormat
    filename: str
    sha256: str
    records: int
    skipped: int
    mapping: FieldMapping | None
    created_by: str | None
    created_at: datetime
    counts: CandidateCounts
    # The datasets that got its rows.
    datasets: list[str] = []


class ImportDetail(ImportRecord):
    """An import with what the mapping form needs: the paths that the
    records have, the first records and the records that were skipped."""

    paths: list[str]
    samples: list[TraceRecord]
    skipped_records: list[SkippedRecord]
    # Kind -> records that seem to have it: e-mail, card number and others.
    personal_data: dict[str, int] = {}


class ImportMapped(ImportRecord):
    # New candidates of this mapping.
    created: int
    # Records that already are a candidate in the project.
    duplicates: int


class CandidateRecord(BaseModel):
    id: int
    import_id: int
    trace_id: str
    fields: dict[str, Any]
    # Fields that are empty: the row cannot be accepted until they are filled.
    missing: list[str]
    status: CandidateStatus
    dataset_version_id: int | None
    reviewed_by: str | None
    reviewed_at: datetime | None


class RowPlace(BaseModel):
    """The dataset version that took a record."""

    dataset_id: int
    name: str
    number: int


class ImportedRecord(CandidateRecord):
    place: RowPlace | None = None


class RecordSearch(BaseModel):
    """Which records to read. The text is from users: it is never in an address."""

    status: CandidateStatus | None = None
    search: str = Field(default="", max_length=200)
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=25, ge=1, le=200)


class ImportedRecords(BaseModel):
    """One page of the records of an import."""

    total: int
    records: list[ImportedRecord]


class CandidateUpdate(BaseModel):
    """New fields of a pending candidate, or its rejection (or undo)."""

    fields: dict[str, Any] | None = None
    status: Literal[CandidateStatus.PENDING, CandidateStatus.REJECTED] | None = None


class AcceptCandidates(BaseModel):
    """Add candidates to a dataset of the import's project as one new
    version: to ``dataset_id``, or to a new dataset ``new_dataset_name``."""

    candidate_ids: list[int] = Field(min_length=1, max_length=1000)
    dataset_id: int | None = None
    new_dataset_name: str | None = Field(default=None, pattern=ASSET_NAME)
    # The suite whose fields a new dataset must have.
    suite: str | None = None
    note: str = Field(default="", max_length=2000)

    @model_validator(mode="after")
    def one_target(self) -> "AcceptCandidates":
        if (self.dataset_id is None) == (self.new_dataset_name is None):
            raise ValueError("give dataset_id or new_dataset_name, not both")
        return self


class AcceptResult(BaseModel):
    asset_id: int
    number: int
    accepted: int
