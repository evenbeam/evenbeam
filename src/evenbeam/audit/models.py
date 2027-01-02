"""Models of the audit log."""

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import AwareDatetime, BaseModel, Field


class AuditEntry(BaseModel):
    id: int
    at: datetime
    actor: str | None
    action: str
    target: str
    reason: str
    detail: dict[str, Any]


class AuditArea(StrEnum):
    """The groups of the log that a person looks for."""

    RELEASES = "releases"
    GATES = "gates"
    ACCESS = "access"
    PROVIDERS = "providers"

    @property
    def kinds(self) -> tuple[str, ...]:
        return {
            AuditArea.RELEASES: ("version", "agent"),
            AuditArea.GATES: ("gate", "suite", "revalidation", "check_service"),
            AuditArea.ACCESS: (
                "user",
                "auth",
                "access",
                "team",
                "invite",
                "api_key",
                "project",
                "quota",
            ),
            AuditArea.PROVIDERS: ("provider", "gateway", "outbound", "labs"),
        }[self]


class AuditSearch(BaseModel):
    """What to find in the log. It is a body: an address stays in logs, and
    the text can be the name of a person."""

    limit: int = Field(default=100, ge=1, le=1000)
    # Only entries older than this id, for the next page.
    before: int | None = None
    area: AuditArea | None = None
    search: str | None = Field(default=None, max_length=200)
    since: AwareDatetime | None = None
    # This time itself is not in the list.
    until: AwareDatetime | None = None


class SecurityAlertKind(StrEnum):
    # Many failed sign-ins or refused requests in one hour.
    BURST = "burst"
    # Data can leave to a new place.
    EGRESS = "egress"
    # Somebody got more rights, or a sign-in became easier.
    RIGHTS = "rights"
    KEEPING = "keeping"
    FILE = "file"


class SecurityAlert(BaseModel):
    kind: SecurityAlertKind
    at: datetime
    # The action in the audit log.
    action: str
    actor: str | None = None
    target: str = ""
    count: int = 1
