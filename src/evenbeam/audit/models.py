"""Models of the audit log."""

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel


class AuditEntry(BaseModel):
    id: int
    at: datetime
    actor: str | None
    action: str
    target: str
    reason: str
    detail: dict[str, Any]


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
