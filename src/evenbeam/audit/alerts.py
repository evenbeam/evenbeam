"""What an admin should look at: from the audit log of the last days."""

from datetime import UTC, datetime, timedelta
from typing import ClassVar

from sqlalchemy import select

from evenbeam.auth.models import Principal
from evenbeam.auth.policy import AccessPolicy
from evenbeam.db import Database
from evenbeam.db.tables import AuditRow

from .log import AuditLog
from .models import SecurityAlert, SecurityAlertKind


class SecurityAlerts:
    PERMISSION: ClassVar[str] = "audit.read"
    SHOWN_FOR: ClassVar[timedelta] = timedelta(days=7)
    # So many in one hour are an attack or a broken program, not a typo.
    MANY: ClassVar[dict[str, int]] = {"auth.login_failed": 20, "access.refused": 20}
    # Each one of these is worth a look.
    EACH: ClassVar[dict[str, SecurityAlertKind]] = {
        "gateway.egress": SecurityAlertKind.EGRESS,
        "outbound.allowed": SecurityAlertKind.EGRESS,
        "user.admin_give": SecurityAlertKind.RIGHTS,
        "user.auditor_give": SecurityAlertKind.RIGHTS,
        "user.two_step_remove": SecurityAlertKind.RIGHTS,
        "user.password_reset": SecurityAlertKind.RIGHTS,
        "keeping.settings": SecurityAlertKind.KEEPING,
        "upload.rejected": SecurityAlertKind.FILE,
    }

    def __init__(
        self, database: Database, policy: AccessPolicy, audit: AuditLog
    ) -> None:
        self._database = database
        self._policy = policy
        self._audit = audit

    async def recent(self, principal: Principal) -> list[SecurityAlert]:
        """Newest first. An action of the reader is in the list too: somebody
        else can use the account."""
        self._policy.require(principal, self.PERMISSION)
        since = datetime.now(UTC) - self.SHOWN_FOR
        found = [
            *await self._bursts(since),
            *await self._single(since),
        ]
        return sorted(found, key=lambda alert: alert.at, reverse=True)[:100]

    async def _single(self, since: datetime) -> list[SecurityAlert]:
        found = []
        for action, kind in self.EACH.items():
            for entry in await self._audit.list(50, action, since=since):
                found.append(
                    SecurityAlert(
                        kind=kind,
                        at=self._aware(entry.at),
                        action=action,
                        actor=entry.actor,
                        target=entry.target,
                    )
                )
        return found

    async def _bursts(self, since: datetime) -> list[SecurityAlert]:
        """One alert for each hour with too many of one action."""
        found = []
        async with self._database.session() as session:
            for action, many in self.MANY.items():
                times = await session.scalars(
                    select(AuditRow.at)
                    .where(AuditRow.action == action, AuditRow.at >= since)
                    .order_by(AuditRow.at.desc())
                    .limit(10_000)
                )
                hours: dict[datetime, list[datetime]] = {}
                for at in map(self._aware, times):
                    hour = at.replace(minute=0, second=0, microsecond=0)
                    hours.setdefault(hour, []).append(at)
                found += [
                    SecurityAlert(
                        kind=SecurityAlertKind.BURST,
                        at=max(inside),
                        action=action,
                        count=len(inside),
                    )
                    for inside in hours.values()
                    if len(inside) >= many
                ]
        return found

    @staticmethod
    def _aware(at: datetime) -> datetime:
        return at if at.tzinfo else at.replace(tzinfo=UTC)
