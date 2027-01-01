"""Datasets and corpora of a project, with immutable versions."""

import json
from datetime import UTC, datetime
from typing import Any, ClassVar, TypeVar

from pydantic import BaseModel, ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from evenbeam.audit import AuditLog
from evenbeam.auth import AccessPolicy, Principal
from evenbeam.db import Database
from evenbeam.db.tables import (
    AgentRow,
    AssetRow,
    AssetVersionRow,
    ProjectRow,
    UserRow,
)
from evenbeam.errors import (
    ConflictError,
    InvalidInputError,
    NotFoundError,
    UnsafeFileError,
)
from evenbeam.gates import SuiteStore
from evenbeam.json_depth import JsonDepth
from evenbeam.projects import ProjectScope
from evenbeam.save_order import SaveOrder
from evenbeam.uploads.audit import RejectedUploads

from .checks import UploadRules
from .field_models import (
    DatasetFields,
    FieldRule,
    FieldRules,
    NumberedRow,
    RowRepair,
    RowRepairs,
)
from .fields import FieldCheck, FieldGuess
from .models import (
    AppendRows,
    AssetDetail,
    AssetKind,
    AssetRecord,
    AssetRows,
    AssetVersionCreated,
    AssetVersionRecord,
    CheckedFile,
    MediaType,
    OfficialMark,
    RowsVersion,
)
from .refs import AssetRefs
from .storage import UploadStorage

Form = TypeVar("Form", bound=BaseModel)


class AssetService:
    HTTP_TYPES: ClassVar[dict[MediaType, str]] = {
        MediaType.JSONL: "application/jsonl",
        MediaType.PDF: "application/pdf",
        MediaType.TXT: "text/plain; charset=utf-8",
    }
    # Marking the official version of a golden set (G7).
    MARK_OFFICIAL: ClassVar[str] = "dataset.mark_official"
    """Every change of content is a new version; a version never changes.

    The same content as an existing version of the asset adds nothing and
    returns that version, so an upload can be repeated safely.
    """

    def __init__(
        self,
        database: Database,
        policy: AccessPolicy,
        storage: UploadStorage,
        suites: SuiteStore,
        rules: UploadRules | None = None,
    ) -> None:
        self._database = database
        self._scope = ProjectScope(policy)
        self._storage = storage
        self._suites = suites
        self._rules = rules or UploadRules()

    async def all(
        self,
        principal: Principal,
        kind: AssetKind | None = None,
        project: str | None = None,
    ) -> list[AssetRecord]:
        """The assets of ``project``; None or ``*``: of every project that
        the user sees."""
        async with self._database.session() as session:
            ids = await self._scope.ids(session, principal, project)
            query = (
                select(AssetRow, ProjectRow.slug)
                .join(ProjectRow, ProjectRow.id == AssetRow.project_id)
                .where(AssetRow.project_id.in_(ids), AssetRow.archived_at.is_(None))
            )
            if kind is not None:
                query = query.where(AssetRow.kind == kind.value)
            rows = await session.execute(query.order_by(AssetRow.kind, AssetRow.name))
            used = await self._used_by(session)
            return [
                await self._record(session, asset, project, used)
                for asset, project in rows.tuples()
            ]

    async def get(self, principal: Principal, asset_id: int) -> AssetDetail:
        async with self._database.session() as session:
            asset, project = await self._open(session, principal, asset_id)
            used = await self._used_by(session)
            record = await self._record(session, asset, project, used)
            versions = await session.scalars(
                select(AssetVersionRow)
                .where(AssetVersionRow.asset_id == asset.id)
                .order_by(AssetVersionRow.number.desc())
            )
            history = [
                await self._version_record(session, row, used.get(row.id, []))
                for row in versions
            ]
            return AssetDetail(**record.model_dump(), history=history)

    async def check(
        self,
        principal: Principal,
        kind: AssetKind,
        filename: str,
        content: bytes,
        suite: str | None = None,
        project_slug: str | None = None,
        fields: list[str] | None = None,
    ) -> CheckedFile:
        """The checks of an upload, before the user gives it a name. Nothing
        is stored."""
        return await self._checked(
            principal,
            kind,
            f"{kind.value}:{filename}",
            filename,
            content,
            suite,
            project_slug,
            fields,
        )

    async def _checked(
        self,
        principal: Principal,
        kind: AssetKind,
        target: str,
        filename: str,
        content: bytes,
        suite: str | None,
        project_slug: str | None,
        fields: list[str] | None,
    ) -> CheckedFile:
        """The right comes first: nobody else makes the server read a file.
        An unsafe file leaves a line in the audit log."""
        async with self._database.session() as session:
            await self._scope.require(session, principal, project_slug, "asset.write")
        try:
            return self._rules.check(
                kind, filename, content, fields or self._required(suite)
            )
        except UnsafeFileError as error:
            async with self._database.session() as session, session.begin():
                project = await self._scope.require(
                    session, principal, project_slug, "asset.write"
                )
                RejectedUploads.record(
                    session, principal, project.id, target, filename, content, error
                )
            raise

    async def create(
        self,
        principal: Principal,
        kind: AssetKind,
        name: str,
        description: str,
        filename: str,
        content: bytes,
        suite: str | None = None,
        project_slug: str | None = None,
        fields: list[str] | None = None,
        rules: str | None = None,
        repairs: str | None = None,
    ) -> AssetDetail:
        """``rules`` and ``repairs`` are JSON: what the user said about the
        fields of a new dataset, and the rows that they changed."""
        said = self._form(FieldRules, rules)
        changed = self._form(RowRepairs, repairs)
        if kind is not AssetKind.DATASET and (said or changed):
            raise InvalidInputError("only a dataset has fields")
        checked = await self._checked(
            principal,
            kind,
            f"{kind.value}:{name}",
            filename,
            content,
            suite,
            project_slug,
            fields,
        )
        if changed and changed.repairs:
            checked = self._repaired(checked, changed.repairs)
        if said:
            FieldCheck(said.rules).require(self._rules.parse_jsonl(checked.content))
        async with self._database.session() as session, session.begin():
            project = await self._scope.require(
                session, principal, project_slug, "asset.write"
            )
            asset = AssetRow(
                project_id=project.id,
                kind=kind.value,
                name=name,
                description=description,
                field_rules=(
                    [rule.model_dump(mode="json") for rule in said.rules]
                    if said
                    else None
                ),
                created_by=principal.user_id,
                created_at=datetime.now(UTC),
            )
            session.add(asset)
            try:
                await session.flush()
            except IntegrityError:
                raise ConflictError(f"a {kind.value} named '{name}' exists") from None
            await self._add_version(session, principal, asset, checked, note="")
            AuditLog.add(
                session,
                principal.user_id,
                "asset.create",
                f"{kind.value}:{name}",
                detail={"sha256": self._storage.sha256(checked.content)},
                project_id=project.id,
            )
            asset_id = asset.id
        return await self.get(principal, asset_id)

    async def add_file(
        self,
        principal: Principal,
        asset_id: int,
        filename: str,
        content: bytes,
        note: str = "",
        suite: str | None = None,
        fields: list[str] | None = None,
    ) -> AssetVersionCreated:
        async with self._database.session() as session:
            asset, _ = await self._open(session, principal, asset_id, write=True)
            kind, rules = AssetKind(asset.kind), self._field_rules(asset)
        try:
            checked = self._rules.check(
                kind, filename, content, fields or self._required(suite)
            )
        except UnsafeFileError as error:
            async with self._database.session() as session, session.begin():
                RejectedUploads.record(
                    session,
                    principal,
                    asset.project_id,
                    f"{kind.value}:{asset.name}",
                    filename,
                    content,
                    error,
                )
            raise
        if rules:
            FieldCheck(rules).require(self._rules.parse_jsonl(checked.content))
        return await self._new_version(principal, asset_id, checked, note)

    async def add_rows(
        self, principal: Principal, asset_id: int, body: RowsVersion
    ) -> AssetVersionCreated:
        """A new dataset version from edited rows."""
        async with self._database.session() as session:
            asset, _ = await self._open(session, principal, asset_id, write=True)
            if asset.kind != AssetKind.DATASET.value:
                raise InvalidInputError("only a dataset has rows")
            rules = self._field_rules(asset)
        checked = self._rules.check_rows(body.rows, self._required(body.suite))
        FieldCheck(rules).require(body.rows)
        return await self._new_version(
            principal, asset_id, checked, body.note, body.known_version
        )

    async def append_rows(
        self, principal: Principal, asset_id: int, body: AppendRows
    ) -> AssetVersionCreated:
        """A new dataset version: the latest rows and ``body.rows`` after them.

        The new rows need the fields that every row of the latest version has.
        """
        async with self._database.session() as session:
            asset, _ = await self._open(session, principal, asset_id, write=True)
            if asset.kind != AssetKind.DATASET.value:
                raise InvalidInputError("only a dataset has rows")
            latest = await session.scalar(
                select(AssetVersionRow)
                .where(AssetVersionRow.asset_id == asset_id)
                .order_by(AssetVersionRow.number.desc())
                .limit(1)
            )
        existing = self._rules.parse_jsonl(
            self._storage.read(latest.sha256, MediaType.JSONL)
        )
        # Row numbers in an error count the new rows only.
        self._rules.check_rows(body.rows, list(latest.fields))
        FieldCheck(self._field_rules(asset)).require(body.rows)
        checked = self._rules.check_rows(existing + body.rows)
        return await self._new_version(principal, asset_id, checked, body.note)

    # ------------------------------------------------------------- fields

    async def fields(
        self, principal: Principal, asset_id: int, tried: FieldRules | None = None
    ) -> DatasetFields:
        """The rules of a dataset and how the newest rows fit them.
        ``tried``: other rules, before somebody saves them."""
        async with self._database.session() as session:
            asset, _ = await self._open(session, principal, asset_id)
            rows = await self._newest_rows(session, asset)
        saved = self._field_rules(asset)
        rules = tried.rules if tried else saved or FieldGuess.of(rows)
        return FieldCheck(rules).report(rows, saved=asset.field_rules is not None)

    async def set_fields(
        self, principal: Principal, asset_id: int, body: FieldRules
    ) -> DatasetFields:
        """Later rows must fit. Rows that do not fit now stay, and a gate does
        not start on them. Audit: asset.fields."""
        async with self._database.session() as session, session.begin():
            asset, _ = await self._open(session, principal, asset_id, write=True)
            rows = await self._newest_rows(session, asset)
            asset.field_rules = [rule.model_dump(mode="json") for rule in body.rules]
            AuditLog.add(
                session,
                principal.user_id,
                "asset.fields",
                f"{asset.kind}:{asset.name}",
                detail={"fields": [rule.name for rule in body.rules]},
                project_id=asset.project_id,
            )
        return FieldCheck(body.rules).report(rows)

    async def _newest_rows(
        self, session: AsyncSession, asset: AssetRow
    ) -> list[dict[str, Any]]:
        if asset.kind != AssetKind.DATASET.value:
            raise InvalidInputError("only a dataset has fields")
        sha = await session.scalar(
            select(AssetVersionRow.sha256)
            .where(AssetVersionRow.asset_id == asset.id)
            .order_by(AssetVersionRow.number.desc())
            .limit(1)
        )
        return self._rules.parse_jsonl(self._storage.read(sha, MediaType.JSONL))

    @staticmethod
    def _field_rules(asset: AssetRow) -> list[FieldRule]:
        return [FieldRule.model_validate(rule) for rule in asset.field_rules or []]

    async def rows(
        self, principal: Principal, asset_id: int, number: int, offset: int, limit: int
    ) -> AssetRows:
        async with self._database.session() as session:
            await self._open(session, principal, asset_id)
            version = await self._find_version(session, asset_id, number)
        if version.media_type != MediaType.JSONL.value:
            raise InvalidInputError("only a dataset has rows")
        content = self._storage.read(version.sha256, MediaType.JSONL)
        rows = self._rules.parse_jsonl(content)
        return AssetRows(
            number=number,
            total=len(rows),
            offset=offset,
            rows=rows[offset : offset + limit],
        )

    def read_fields(
        self, checked: CheckedFile, rules: str | None
    ) -> tuple[DatasetFields, list[NumberedRow]]:
        """What the fields of a new file hold, and the rows that do not fit."""
        rows = self._rules.parse_jsonl(checked.content)
        sent = self._form(FieldRules, rules)
        found = sent.rules if sent else FieldGuess.of(rows, new_file=True)
        report = FieldCheck(found).report(rows, saved=False)
        wrong = sorted({misfit.row for misfit in report.misfits})
        return report, [NumberedRow(row=at, fields=rows[at - 1]) for at in wrong]

    @staticmethod
    def _form(model: type[Form], text: str | None) -> Form | None:
        """A JSON part of a file upload."""
        if text is None:
            return None
        try:
            return model.model_validate(JsonDepth.loads(text))
        except json.JSONDecodeError as error:
            raise InvalidInputError(f"not valid JSON: {error.msg}") from None
        except ValidationError as error:
            first = error.errors()[0]
            place = ".".join(str(part) for part in first["loc"])
            raise InvalidInputError(f"{place}: {first['msg']}") from None

    def _repaired(self, checked: CheckedFile, repairs: list[RowRepair]) -> CheckedFile:
        """The rows of a file with the values that the user wrote."""
        rows: list[dict[str, Any] | None] = list(
            self._rules.parse_jsonl(checked.content)
        )
        for repair in repairs:
            if repair.row > len(rows):
                raise InvalidInputError(f"the file has no row {repair.row}")
            old = rows[repair.row - 1]
            rows[repair.row - 1] = (
                None if repair.fields is None else {**(old or {}), **repair.fields}
            )
        return self._rules.check_rows([row for row in rows if row is not None])

    def sample(self, checked: CheckedFile, count: int) -> list[dict[str, Any]]:
        return self._rules.parse_jsonl(checked.content)[:count]

    async def corpus(
        self, principal: Principal, asset_id: int, number: int
    ) -> tuple[int, str]:
        """The project and the sha256 of one version of a document."""
        async with self._database.session() as session:
            asset, _ = await self._open(session, principal, asset_id)
            version = await self._find_version(session, asset_id, number)
        if asset.kind != AssetKind.CORPUS.value:
            raise InvalidInputError("only a document has text")
        return asset.project_id, version.sha256

    async def file(
        self, principal: Principal, asset_id: int, number: int
    ) -> tuple[bytes, str, str]:
        """The bytes, the HTTP media type and a file name of one version."""
        async with self._database.session() as session:
            asset, _ = await self._open(session, principal, asset_id)
            version = await self._find_version(session, asset_id, number)
        media_type = MediaType(version.media_type)
        content = self._storage.read(version.sha256, media_type)
        return (
            content,
            self.HTTP_TYPES[media_type],
            f"{asset.name}-v{number}.{media_type.value}",
        )

    async def _new_version(
        self,
        principal: Principal,
        asset_id: int,
        checked: CheckedFile,
        note: str,
        known_version: int | None = None,
    ) -> AssetVersionCreated:
        async with self._database.session() as session, session.begin():
            asset, _ = await self._find(session, asset_id)
            # Two people who save at the same moment get two numbers.
            await session.execute(
                select(AssetRow.id).where(AssetRow.id == asset_id).with_for_update()
            )
            sha = self._storage.sha256(checked.content)
            existing = await session.scalar(
                select(AssetVersionRow).where(
                    AssetVersionRow.asset_id == asset.id,
                    AssetVersionRow.sha256 == sha,
                )
            )
            if existing is not None:
                record = await self._version_record(session, existing, [])
                return AssetVersionCreated(created=False, **record.model_dump())
            row = await self._add_version(session, principal, asset, checked, note)
            SaveOrder.check(row.number - 1, known_version)
            AuditLog.add(
                session,
                principal.user_id,
                "asset.version",
                f"{asset.kind}:{asset.name}@{row.number}",
                reason=note,
                detail={"sha256": sha},
                project_id=asset.project_id,
            )
            record = await self._version_record(session, row, [])
            return AssetVersionCreated(created=True, **record.model_dump())

    async def _add_version(
        self,
        session: AsyncSession,
        principal: Principal,
        asset: AssetRow,
        checked: CheckedFile,
        note: str,
    ) -> AssetVersionRow:
        sha = self._storage.put(checked.content, checked.media_type)
        number = (
            await session.scalar(
                select(func.max(AssetVersionRow.number)).where(
                    AssetVersionRow.asset_id == asset.id
                )
            )
            or 0
        ) + 1
        row = AssetVersionRow(
            asset_id=asset.id,
            number=number,
            sha256=sha,
            media_type=checked.media_type.value,
            size_bytes=len(checked.content),
            rows=checked.rows,
            fields=checked.fields,
            note=note,
            created_by=principal.user_id,
            created_at=datetime.now(UTC),
        )
        session.add(row)
        await session.flush()
        return row

    def _required(self, suite: str | None) -> list[str]:
        """The fields a dataset needs to serve as the data of the suite."""
        if not suite:
            return []
        dataset = self._suites.load(suite).dataset
        fields = list(dataset.fields)
        if dataset.expected_field:
            fields.append(dataset.expected_field)
        return fields

    async def _record(
        self,
        session: AsyncSession,
        asset: AssetRow,
        project: str,
        used: dict[int, list[str]],
    ) -> AssetRecord:
        versions = (
            await session.scalars(
                select(AssetVersionRow)
                .where(AssetVersionRow.asset_id == asset.id)
                .order_by(AssetVersionRow.number.desc())
            )
        ).all()
        latest = versions[0] if versions else None
        return AssetRecord(
            id=asset.id,
            project=project,
            kind=AssetKind(asset.kind),
            name=asset.name,
            description=asset.description,
            created_at=asset.created_at,
            latest=(
                await self._version_record(session, latest, used.get(latest.id, []))
                if latest
                else None
            ),
            used_by=sorted({name for row in versions for name in used.get(row.id, [])}),
            versions=latest.number if latest else 0,
            official=await self._official_number(session, asset),
        )

    @staticmethod
    async def _official_number(session: AsyncSession, asset: AssetRow) -> int | None:
        if asset.official_version_id is None:
            return None
        row = await session.get(AssetVersionRow, asset.official_version_id)
        return row.number if row else None

    # ----------------------------------------------------------- official

    async def mark_official(
        self, principal: Principal, asset_id: int, mark: OfficialMark
    ) -> AssetDetail:
        """G7: one version of a golden set is the official one (project
        lead). Audit: asset.official."""
        async with self._database.session() as session, session.begin():
            asset, _ = await self._open(
                session, principal, asset_id, permission=self.MARK_OFFICIAL
            )
            if asset.kind != AssetKind.DATASET.value:
                raise ConflictError(f"{asset.kind} '{asset.name}' is not a golden set")
            before = await self._official_number(session, asset)
            if mark.version is None:
                asset.official_version_id = None
            else:
                version = await self._find_version(session, asset_id, mark.version)
                asset.official_version_id = version.id
            AuditLog.add(
                session,
                principal.user_id,
                "asset.official",
                f"{asset.kind}:{asset.name}",
                reason=mark.reason,
                detail={"before": before, "after": mark.version},
                project_id=asset.project_id,
            )
        return await self.get(principal, asset_id)

    @staticmethod
    async def _version_record(
        session: AsyncSession, row: AssetVersionRow, used_by: list[str]
    ) -> AssetVersionRecord:
        author = await session.get(UserRow, row.created_by) if row.created_by else None
        return AssetVersionRecord(
            id=row.id,
            number=row.number,
            sha256=row.sha256,
            media_type=MediaType(row.media_type),
            size_bytes=row.size_bytes,
            rows=row.rows,
            fields=list(row.fields),
            note=row.note,
            created_by=author.username if author else None,
            created_at=row.created_at,
            used_by=used_by,
        )

    @staticmethod
    async def _used_by(session: AsyncSession) -> dict[int, list[str]]:
        """Asset version id -> "project/agent" of the agents whose gates use
        it. A dataset is used only by agents of its own project."""
        rows = await session.execute(
            select(
                ProjectRow.slug, ProjectRow.id, AgentRow.slug, AgentRow.gate_settings
            )
            .join(AgentRow, AgentRow.project_id == ProjectRow.id)
            .where(AgentRow.gate_settings.is_not(None))
        )
        used: dict[int, list[str]] = {}
        for project, project_id, agent, settings in rows.tuples():
            version_id = (settings or {}).get("dataset_version_id")
            if name := (settings or {}).get("dataset"):
                current = await AssetRefs.current(session, project_id, "dataset", name)
                version_id = current.id if current else None
            if version_id is not None:
                used.setdefault(version_id, []).append(f"{project}/{agent}")
        return used

    async def _open(
        self,
        session: AsyncSession,
        principal: Principal,
        asset_id: int,
        write: bool = False,
        permission: str | None = None,
    ) -> tuple[AssetRow, str]:
        """The asset and its project slug; 404 when the user does not see
        its project."""
        asset, slug = await self._find(session, asset_id)
        project = await session.get(ProjectRow, asset.project_id)
        try:
            await self._scope.check(
                session,
                principal,
                project,
                permission or ("asset.write" if write else "asset.read"),
                write or permission is not None,
            )
        except NotFoundError:
            raise NotFoundError(f"asset {asset_id} does not exist") from None
        if write or permission is not None:
            self._scope.check_open(f"'{asset.name}'", asset.archived_at)
        return asset, slug

    @staticmethod
    async def _find(session: AsyncSession, asset_id: int) -> tuple[AssetRow, str]:
        row = await session.execute(
            select(AssetRow, ProjectRow.slug)
            .join(ProjectRow, ProjectRow.id == AssetRow.project_id)
            .where(AssetRow.id == asset_id)
        )
        found = row.tuples().first()
        if found is None:
            raise NotFoundError(f"asset {asset_id} does not exist")
        return found

    @staticmethod
    async def _find_version(
        session: AsyncSession, asset_id: int, number: int
    ) -> AssetVersionRow:
        version = await session.scalar(
            select(AssetVersionRow).where(
                AssetVersionRow.asset_id == asset_id,
                AssetVersionRow.number == number,
            )
        )
        if version is None:
            raise NotFoundError(f"asset {asset_id} has no version {number}")
        return version
