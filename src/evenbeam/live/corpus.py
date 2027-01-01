"""What is in a document, and what the search of an agent finds in it."""

from typing import Any

from evenbeam.assets.models import AssetKind, MediaType
from evenbeam.assets.service import AssetService
from evenbeam.auth import Principal
from evenbeam.client.errors import LabCallError
from evenbeam.client.lab_space import LabSpace
from evenbeam.flow import SearchStep

from .desk import QuestionDesk
from .errors import DocumentUnreadError
from .models import DocumentPieces, DocumentText, FileCheck, PieceQuestion


class CorpusService:
    SAMPLE_ROWS = 20
    SAMPLE_TEXT = 4_000
    MOST_PLACES = 500

    def __init__(self, assets: AssetService, desk: QuestionDesk) -> None:
        self._assets = assets
        self._desk = desk

    async def check(
        self,
        principal: Principal,
        kind: AssetKind,
        rules: str | None = None,
        **upload: Any,
    ) -> FileCheck:
        """The first rows or the first text of a file before it is saved. For
        a dataset also what each field holds, and the rows that do not fit."""
        checked = await self._assets.check(principal, kind, **upload)
        if checked.media_type is MediaType.JSONL:
            report, misfits = self._assets.read_fields(checked, rules)
            return FileCheck(
                rows=checked.rows,
                fields=checked.fields,
                sample=self._assets.sample(checked, self.SAMPLE_ROWS),
                report=report,
                wrong_rows=misfits,
            )
        try:
            text = await self._desk.search.read(checked.media_type, checked.content)
        except LabCallError:
            # The file itself is good: only its text cannot be shown now.
            return FileCheck()
        return FileCheck(characters=len(text), text=text[: self.SAMPLE_TEXT])

    async def text(
        self,
        principal: Principal,
        asset_id: int,
        number: int,
        offset: int,
        limit: int,
        find: str,
    ) -> DocumentText:
        _, sha = await self._assets.corpus(principal, asset_id, number)
        try:
            text = await self._desk.search.text(sha)
        except LabCallError as error:
            raise DocumentUnreadError(str(error)) from error
        return DocumentText(
            characters=len(text),
            offset=offset,
            text=text[offset : offset + limit],
            places=self._places(text, find),
        )

    async def pieces(
        self, principal: Principal, asset_id: int, number: int, body: PieceQuestion
    ) -> DocumentPieces:
        project_id, sha = await self._assets.corpus(principal, asset_id, number)
        await self._desk.check_lab()
        LabSpace.enter(project_id, LabSpace.user(principal.user_id))
        step = SearchStep(
            name="search",
            corpus_ref=sha,
            chunk_size=body.chunk_size,
            chunk_overlap=body.chunk_overlap,
            top_k=body.top_k,
        )
        try:
            pieces, scores = await self._desk.search.find_scored(step, body.question)
        except LabCallError as error:
            raise DocumentUnreadError(str(error)) from error
        return DocumentPieces(pieces=pieces, scores=scores)

    @classmethod
    def _places(cls, text: str, find: str) -> list[int]:
        """Where ``find`` starts, without a difference of upper and lower case."""
        places: list[int] = []
        wanted, inside = find.strip().lower(), text.lower()
        # Lower case can be longer, e.g. of "İ": then the places would be wrong.
        if len(inside) != len(text):
            wanted, inside = find.strip(), text
        at = inside.find(wanted) if wanted else -1
        while at >= 0 and len(places) < cls.MOST_PLACES:
            places.append(at)
            at = inside.find(wanted, at + len(wanted))
        return places
