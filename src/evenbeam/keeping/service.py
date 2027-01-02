"""Deletes old data each night, and one thing or one person at once."""

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from sqlalchemy import ColumnElement, delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from evenbeam.agents import Stage
from evenbeam.archive import ArchiveChange, ArchiveKind, ArchiveService
from evenbeam.audit import AuditLog
from evenbeam.auth import AccessPolicy, Principal
from evenbeam.client.errors import LabCallError
from evenbeam.client.lab_space import LabSpace
from evenbeam.client.labs import LabClient
from evenbeam.db import Database
from evenbeam.db.tables import (
    AgentVersionRow,
    AppSettingRow,
    AuditRow,
    GateRunRow,
    InviteRow,
    MembershipRow,
    ModelUsageRow,
    NoteRow,
    PasswordLinkRow,
    ProjectMemberRow,
    ProjectRow,
    RunRow,
    SessionRow,
    UserRow,
    UserUsageRow,
)
from evenbeam.engine import RunStatus
from evenbeam.errors import ConflictError, NotFoundError

from .files import UnusedFiles
from .models import KeepingChange, KeepingSettings, Removed, RemoveThing
from .removal import Removal

logger = logging.getLogger(__name__)


class KeepingService:
    PERMISSION = "platform.admin"
    NAME = "keeping"
    # Rows of one transaction, so a large pass holds no lock for long.
    BATCH = 500

    def __init__(
        self,
        database: Database,
        policy: AccessPolicy,
        archive: ArchiveService,
        files: UnusedFiles,
        labs: LabClient,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._database = database
        self._policy = policy
        self._archive = archive
        self._files = files
        self._labs = labs
        self._now = now

    # ---------------------------------------------------------- settings

    async def current(self) -> KeepingSettings:
        async with self._database.session() as session:
            row = await session.get(AppSettingRow, self.NAME)
            return KeepingSettings.model_validate(row.value if row else {})

    async def delete_on(self) -> Callable[[datetime], datetime | None]:
        """When a thing goes, for the archive page."""
        return (await self.current()).delete_on

    async def get(self, principal: Principal) -> KeepingSettings:
        self._policy.require(principal, self.PERMISSION)
        return await self.current()

    async def set(self, principal: Principal, body: KeepingChange) -> KeepingSettings:
        """Audit: keeping.settings. The next night uses the new times."""
        self._policy.require(principal, self.PERMISSION)
        before = await self.current()
        after = before.model_copy(update=body.model_dump(exclude={"reason"}))
        async with self._database.session() as session, session.begin():
            row = await session.get(AppSettingRow, self.NAME)
            if row is None:
                row = AppSettingRow(name=self.NAME)
                session.add(row)
            row.value = after.model_dump(mode="json")
            row.updated_by = principal.user_id
            row.updated_at = self._now()
            AuditLog.add(
                session,
                principal.user_id,
                "keeping.settings",
                "platform:keeping",
                reason=body.reason,
                detail={
                    "before": before.model_dump(mode="json"),
                    "after": after.model_dump(mode="json"),
                },
            )
        return after

    # ------------------------------------------------------------- night

    async def night(self) -> Removed:
        """Delete what is older than the settings allow."""
        settings, now = await self.current(), self._now()
        if settings.starts_at is not None and now < settings.starts_at:
            return Removed()
        removed = Removed()
        if settings.archived_days:
            removed.archived = await self._old_things(
                now - timedelta(days=settings.archived_days)
            )
        if settings.run_days:
            removed.runs = await self._old_runs(now - timedelta(days=settings.run_days))
            await self._old_lab_data(settings.run_days)
        if settings.audit_days:
            removed.audit = await self._old_people_data(
                now - timedelta(days=settings.audit_days)
            )
        removed.files = await self._files.delete()
        if any(removed.model_dump().values()):
            async with self._database.session() as session, session.begin():
                AuditLog.add(
                    session,
                    None,
                    "keeping.night",
                    "platform:keeping",
                    detail=removed.model_dump(),
                )
        return removed

    async def _old_things(self, before: datetime) -> int:
        count = 0
        for kind, table in ArchiveService.ROWS.items():
            async with self._database.session() as session:
                ids = list(
                    await session.scalars(
                        select(table.id).where(table.archived_at < before)
                    )
                )
            for one in ids:
                async with self._database.session() as session, session.begin():
                    row = await session.get(table, one, with_for_update=True)
                    # Somebody brought it back a moment ago, or still reads it.
                    if row is None or row.archived_at is None:
                        continue
                    if await Removal.users_of(session, row):
                        continue
                    await self._remove(session, None, kind, row)
                    count += 1
        return count

    async def _old_runs(self, before: datetime) -> int:
        """Runs that ended, but not the proof of a live version. A gate keeps
        its verdict and its numbers without the run."""
        proof = (
            select(GateRunRow.run_id)
            .join(AgentVersionRow, AgentVersionRow.id == GateRunRow.agent_version_id)
            .where(
                AgentVersionRow.stage == Stage.PRODUCTION.value,
                GateRunRow.run_id.is_not(None),
            )
        )
        async with self._database.session() as session, session.begin():
            await session.execute(delete(NoteRow).where(NoteRow.deleted_at < before))
        return await self._delete_all(
            RunRow,
            RunRow.created_at < before,
            RunRow.status.not_in(
                [
                    RunStatus.QUEUED.value,
                    RunStatus.RUNNING.value,
                    RunStatus.PAUSED.value,
                ]
            ),
            RunRow.id.not_in(proof),
        )

    async def _old_people_data(self, before: datetime) -> int:
        """The audit log, and the sign-in traces that ended before it."""
        now = self._now()
        async with self._database.session() as session, session.begin():
            await session.execute(delete(SessionRow).where(SessionRow.expires_at < now))
            for table in (InviteRow, PasswordLinkRow):
                await session.execute(delete(table).where(table.expires_at < before))
            for table in (UserUsageRow, ModelUsageRow):
                await session.execute(delete(table).where(table.day < before.date()))
        return await self._delete_all(AuditRow, AuditRow.at < before)

    async def _delete_all(self, table, *where: ColumnElement[bool]) -> int:
        count = 0
        while True:
            async with self._database.session() as session, session.begin():
                ids = list(
                    await session.scalars(
                        select(table.id).where(*where).limit(self.BATCH)
                    )
                )
                await session.execute(delete(table).where(table.id.in_(ids)))
            count += len(ids)
            if len(ids) < self.BATCH:
                return count

    async def _old_lab_data(self, days: int) -> None:
        for lab, body in (
            ("memory", {"older_than_days": days}),
            ("rag", {"unused_days": days}),
        ):
            await self._tell_lab(lab, body)

    async def _tell_lab(self, lab: str, body: dict) -> bool:
        try:
            await self._labs.post(lab, "/forget", body)
        except LabCallError as error:
            # A lab that is off. The next night asks again.
            logger.warning("the %s lab deleted nothing: %s", lab, error)
            return False
        return True

    # -------------------------------------------------------------- now

    async def remove(self, principal: Principal, body: RemoveThing) -> None:
        """Delete one archived thing at once. Audit: <kind>.delete."""
        self._policy.require(principal, self.PERMISSION)
        if body.kind is ArchiveKind.TEAM:
            raise ConflictError("a team stays in the archive")
        async with self._database.session() as session, session.begin():
            row = await self._archive.archived(
                session, principal, ArchiveChange(**body.model_dump(), archived=True)
            )
            if users := await Removal.users_of(session, row):
                raise ConflictError(f"{', '.join(users)} reads '{row.name}'")
            await self._remove(session, principal.user_id, body.kind, row)
        await self._files.delete()

    @staticmethod
    async def _remove(
        session: AsyncSession, actor_id: int | None, kind: ArchiveKind, row
    ) -> None:
        project = await session.get(ProjectRow, row.project_id)
        name = ArchiveService.name_of(row)
        await Removal.thing(session, row)
        AuditLog.add(
            session,
            actor_id,
            f"{kind.value}.delete",
            f"{kind.value}:{project.slug}/{name}",
            project_id=project.id,
        )

    async def erase_person(self, principal: Principal, username: str) -> None:
        """Delete a deactivated user for good: the names, the sign-in data, the
        own projects and what the labs remember. Work in a team project stays,
        under the name ``deleted-<id>``. The audit log keeps its entries until
        they are too old. Audit: user.erase, without the name."""
        self._policy.require(principal, "user.manage")
        async with self._database.session() as session, session.begin():
            user = await session.scalar(
                select(UserRow).where(UserRow.username == username)
            )
            if user is None:
                raise NotFoundError(f"user '{username}' does not exist")
            if user.is_active:
                raise ConflictError("deactivate the user first")
            user_id, everywhere = (
                user.id,
                list(await session.scalars(select(ProjectRow.id))),
            )
            own = await session.scalars(
                select(ProjectRow).where(ProjectRow.owner_user_id == user_id)
            )
            for project in list(own):
                await Removal.project(session, project)
            for table in (MembershipRow, ProjectMemberRow, SessionRow, PasswordLinkRow):
                await session.execute(delete(table).where(table.user_id == user_id))
            user.username = user.display_name = f"deleted-{user_id}"
            user.password_hash = None
            user.two_step = None
            user.is_admin = user.is_auditor = False
            AuditLog.add(
                session, principal.user_id, "user.erase", f"user:deleted-{user_id}"
            )
        owner = LabSpace.user(user_id)
        await self._tell_lab(
            "memory", {"owners": [f"{project}/{owner}" for project in everywhere]}
        )
        await self._files.delete()
