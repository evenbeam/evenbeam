"""Datasets and corpora of the project: ``/api/v1/assets``."""

from typing import Annotated

from fastapi import APIRouter, File, Form, Query, Request, Response, UploadFile

from evenbeam.assets import (
    ASSET_NAME,
    AppendRows,
    AssetDetail,
    AssetKind,
    AssetRecord,
    AssetRows,
    AssetVersionCreated,
    DatasetFields,
    FieldRules,
    OfficialMark,
    RowsVersion,
)
from evenbeam.assets.service import AssetService
from evenbeam.auth import Authenticator
from evenbeam.live import CorpusService
from evenbeam.live.models import (
    DocumentPieces,
    DocumentText,
    FileCheck,
    PieceQuestion,
    TextSearch,
)
from evenbeam.uploads import UploadReader


class AssetRoutes:
    def __init__(
        self,
        service: AssetService,
        corpora: CorpusService,
        authenticator: Authenticator,
    ) -> None:
        self._service = service
        self._corpora = corpora
        self._auth = authenticator
        self.router = APIRouter(prefix="/api/v1/assets", tags=["assets"])
        routes = [
            ("", self.list_assets, "GET", list[AssetRecord], 200),
            ("", self.create, "POST", AssetDetail, 201),
            ("/check", self.check, "POST", FileCheck, 200),
            ("/{asset_id}", self.get_asset, "GET", AssetDetail, 200),
            ("/{asset_id}/versions", self.add_file, "POST", AssetVersionCreated, 201),
            ("/{asset_id}/rows", self.add_rows, "POST", AssetVersionCreated, 201),
            ("/{asset_id}/fields", self.fields, "GET", DatasetFields, 200),
            ("/{asset_id}/fields", self.set_fields, "PUT", DatasetFields, 200),
            ("/{asset_id}/fields/try", self.try_fields, "POST", DatasetFields, 200),
            ("/{asset_id}/official", self.mark_official, "PUT", AssetDetail, 200),
            (
                "/{asset_id}/rows:append",
                self.append_rows,
                "POST",
                AssetVersionCreated,
                201,
            ),
            ("/{asset_id}/versions/{number}/rows", self.rows, "GET", AssetRows, 200),
            (
                "/{asset_id}/versions/{number}/text",
                self.text,
                "POST",
                DocumentText,
                200,
            ),
            (
                "/{asset_id}/versions/{number}/pieces",
                self.pieces,
                "POST",
                DocumentPieces,
                200,
            ),
        ]
        self.router.add_api_route(
            "/{asset_id}/versions/{number}/file",
            self.file,
            methods=["GET"],
            response_class=Response,
            responses={200: {"content": {"application/octet-stream": {}}}},
        )
        for path, endpoint, method, model, status in routes:
            self.router.add_api_route(
                path,
                endpoint,
                methods=[method],
                response_model=model,
                status_code=status,
            )

    async def list_assets(
        self,
        request: Request,
        kind: AssetKind | None = None,
        project: str | None = None,
    ) -> list[AssetRecord]:
        """The assets of ``?project=``; without it, of every project."""
        return await self._service.all(
            await self._auth.principal(request), kind, project
        )

    async def create(
        self,
        request: Request,
        kind: Annotated[AssetKind, Form()],
        name: Annotated[str, Form(pattern=ASSET_NAME)],
        file: Annotated[UploadFile, File()],
        description: Annotated[str, Form(max_length=2000)] = "",
        suite: Annotated[str | None, Form()] = None,
        fields: Annotated[list[str] | None, Form(max_length=50)] = None,
        rules: Annotated[str | None, Form(max_length=200_000)] = None,
        repairs: Annotated[str | None, Form(max_length=1_000_000)] = None,
        project: str | None = None,
    ) -> AssetDetail:
        """Upload a JSONL dataset or a PDF/DOCX/TXT corpus as version 1 into
        ``?project=`` (default: the user's personal project). With ``suite``,
        every row must have the fields of that suite. ``fields`` names them
        directly, for the questions of one agent. ``rules`` is JSON of
        FieldRules: every row must fit. ``repairs`` is JSON of RowRepairs."""
        principal = await self._auth.principal(request)
        content = await UploadReader.read(file)
        return await self._service.create(
            principal,
            kind,
            name,
            description,
            file.filename or "",
            content,
            suite,
            project,
            fields,
            rules,
            repairs,
        )

    async def check(
        self,
        request: Request,
        kind: Annotated[AssetKind, Form()],
        file: Annotated[UploadFile, File()],
        suite: Annotated[str | None, Form()] = None,
        fields: Annotated[list[str] | None, Form(max_length=50)] = None,
        rules: Annotated[str | None, Form(max_length=200_000)] = None,
        project: str | None = None,
    ) -> FileCheck:
        """The checks of an upload without the upload: the first rows or the
        first text, or what is wrong. ``rules`` is JSON of FieldRules to try
        on the rows. Nothing is stored."""
        principal = await self._auth.principal(request)
        content = await UploadReader.read(file)
        return await self._corpora.check(
            principal,
            kind,
            rules,
            filename=file.filename or "",
            content=content,
            suite=suite,
            project_slug=project,
            fields=fields,
        )

    async def text(
        self, asset_id: int, number: int, body: TextSearch, request: Request
    ) -> DocumentText:
        """A part of the text of a document, and where ``find`` is in it."""
        principal = await self._auth.principal(request)
        return await self._corpora.text(
            principal, asset_id, number, body.offset, body.limit, body.find
        )

    async def pieces(
        self, asset_id: int, number: int, body: PieceQuestion, request: Request
    ) -> DocumentPieces:
        """The pieces that an agent would get for this question."""
        return await self._corpora.pieces(
            await self._auth.principal(request), asset_id, number, body
        )

    async def get_asset(self, asset_id: int, request: Request) -> AssetDetail:
        return await self._service.get(await self._auth.principal(request), asset_id)

    async def mark_official(
        self, asset_id: int, body: OfficialMark, request: Request
    ) -> AssetDetail:
        """Mark the official version of a golden set, or none (``version``
        null). Project lead; audit: asset.official."""
        return await self._service.mark_official(
            await self._auth.principal(request), asset_id, body
        )

    async def add_file(
        self,
        asset_id: int,
        request: Request,
        file: Annotated[UploadFile, File()],
        note: Annotated[str, Form(max_length=2000)] = "",
        suite: Annotated[str | None, Form()] = None,
    ) -> AssetVersionCreated:
        """A new version from a file. The same content returns the existing
        version with ``created: false``."""
        principal = await self._auth.principal(request)
        content = await UploadReader.read(file)
        return await self._service.add_file(
            principal, asset_id, file.filename or "", content, note, suite
        )

    async def add_rows(
        self, asset_id: int, body: RowsVersion, request: Request
    ) -> AssetVersionCreated:
        """A new dataset version from rows: a golden set edited in the UI."""
        return await self._service.add_rows(
            await self._auth.principal(request), asset_id, body
        )

    async def fields(self, asset_id: int, request: Request) -> DatasetFields:
        """What each field holds, and how many rows fit. Before somebody
        saves rules, these are found in the rows."""
        return await self._service.fields(await self._auth.principal(request), asset_id)

    async def try_fields(
        self, asset_id: int, body: FieldRules, request: Request
    ) -> DatasetFields:
        """How many rows would fit other rules. Nothing is saved."""
        return await self._service.fields(
            await self._auth.principal(request), asset_id, body
        )

    async def set_fields(
        self, asset_id: int, body: FieldRules, request: Request
    ) -> DatasetFields:
        """New rows must then fit, and a gate does not start on rows that do
        not fit."""
        return await self._service.set_fields(
            await self._auth.principal(request), asset_id, body
        )

    async def append_rows(
        self, asset_id: int, body: AppendRows, request: Request
    ) -> AssetVersionCreated:
        """A new dataset version with ``rows`` after the rows of the latest
        version, e.g. bad turns of a memory chat for the golden set."""
        return await self._service.append_rows(
            await self._auth.principal(request), asset_id, body
        )

    async def rows(
        self,
        asset_id: int,
        number: int,
        request: Request,
        offset: int = Query(default=0, ge=0),
        limit: int = Query(default=100, ge=1, le=1000),
    ) -> AssetRows:
        return await self._service.rows(
            await self._auth.principal(request), asset_id, number, offset, limit
        )

    async def file(self, asset_id: int, number: int, request: Request) -> Response:
        """The stored file of one version, e.g. a corpus for the RAG lab."""
        content, media_type, filename = await self._service.file(
            await self._auth.principal(request), asset_id, number
        )
        return Response(
            content,
            media_type=media_type,
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
