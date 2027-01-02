"""Things that a user put away. They can come back until their time ends."""

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field

from evenbeam.assets.models import ASSET_NAME


class ArchiveKind(StrEnum):
    AGENT = "agent"
    # A dataset or a corpus.
    ASSET = "asset"
    PROMPT = "prompt"
    WORKFLOW = "workflow"
    TEAM = "team"
    # A gate or a check service of the project, or a trace file.
    SUITE = "suite"
    CHECK_SERVICE = "check_service"
    IMPORT = "import"


class ArchivedThing(BaseModel):
    kind: ArchiveKind
    # The slug of an agent or a team, the id of the others.
    key: str
    name: str
    # None: a team.
    project: str | None
    archived_at: datetime | None
    # Who put it away and why; None: not known.
    archived_by: str | None = None
    reason: str = ""
    # When the installation deletes it for good; None: it stays.
    deleted_on: datetime | None = None


class ArchiveChange(BaseModel):
    kind: ArchiveKind
    key: str = Field(min_length=1, max_length=64)
    # The project of an agent; not used for the others.
    project: str | None = None
    archived: bool
    # Why, for the archive and the audit log.
    reason: str = Field(default="", max_length=500)


class DescribedKind(StrEnum):
    ASSET = "asset"
    PROMPT = "prompt"
    WORKFLOW = "workflow"


class DescriptionChange(BaseModel):
    kind: DescribedKind
    key: str = Field(min_length=1, max_length=64)
    description: str = Field(max_length=2000)


class NameChange(BaseModel):
    """A new name for a dataset or a corpus."""

    key: str = Field(min_length=1, max_length=64)
    name: str = Field(pattern=ASSET_NAME)


class Named(NameChange):
    """What is saved now."""


class Described(DescriptionChange):
    """What is saved now."""
