"""How long each kind of data stays."""

from datetime import UTC, datetime, timedelta

from pydantic import BaseModel, Field, field_validator

from evenbeam.archive import ArchiveKind


class KeepingSettings(BaseModel):
    """Days. 0: for ever."""

    # Archived things; until then the user can bring them back.
    archived_days: int = Field(default=30, ge=0, le=3650)
    # The questions and answers of runs, and what the labs remember.
    run_days: int = Field(default=90, ge=0, le=3650)
    audit_days: int = Field(default=365, ge=0, le=3650)
    # Nothing is deleted before this time. An update to this release sets it,
    # so nobody loses data that was archived under the older rule.
    starts_at: datetime | None = None

    def delete_on(self, archived_at: datetime) -> datetime | None:
        """When something archived then is deleted; None: never."""
        if not self.archived_days:
            return None
        if archived_at.tzinfo is None:
            archived_at = archived_at.replace(tzinfo=UTC)
        end = archived_at + timedelta(days=self.archived_days)
        return max(end, self.starts_at) if self.starts_at else end


class KeepingChange(BaseModel):
    archived_days: int = Field(ge=0, le=3650)
    run_days: int = Field(ge=0, le=3650)
    # Who did what must stay long enough to look into an event; the database
    # refuses to delete a younger entry too.
    audit_days: int = Field(ge=0, le=3650)
    reason: str = Field(default="", max_length=500)

    @field_validator("audit_days")
    @classmethod
    def _a_month_at_least(cls, days: int) -> int:
        if 0 < days < 31:
            raise ValueError("the audit log stays 31 days or more; 0: for ever")
        return days


class RemoveThing(BaseModel):
    """Delete one archived thing now and for good."""

    kind: ArchiveKind
    key: str = Field(min_length=1, max_length=64)
    # The project of an agent; not used for the others.
    project: str | None = None


class Removed(BaseModel):
    """How much one pass deleted."""

    archived: int = 0
    runs: int = 0
    audit: int = 0
    files: int = 0
