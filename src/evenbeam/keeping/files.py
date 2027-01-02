"""Uploaded files that no row names any more."""

import asyncio
import hashlib
import logging
import time
from pathlib import Path
from typing import ClassVar

from sqlalchemy import select

from evenbeam.assets.models import MediaType
from evenbeam.client.errors import LabCallError
from evenbeam.client.labs import LabClient
from evenbeam.db import Database
from evenbeam.db.tables import AssetVersionRow, TraceImportRow
from evenbeam.errors import StudioError
from evenbeam.flow.search import CorpusReader

logger = logging.getLogger(__name__)


class UnusedFiles:
    """One file can belong to several versions, so it goes with the last one.
    The RAG lab keeps the chunks of a document: they go with the file."""

    # A new file is on the disk a moment before its row is in the database.
    FRESH_S: ClassVar[float] = 60.0

    def __init__(self, database: Database, root: str, labs: LabClient) -> None:
        self._database = database
        self._root = Path(root)
        self._labs = labs
        self._reader = CorpusReader(root, labs)

    async def delete(self) -> int:
        stored = await asyncio.to_thread(self._stored)
        if not stored:
            return 0
        async with self._database.session() as session:
            used = set(await session.scalars(select(AssetVersionRow.sha256)))
            used |= set(await session.scalars(select(TraceImportRow.sha256)))
        unused = [path for path in stored if path.stem not in used]
        texts = [text for path in unused if (text := await self._text_hash(path))]
        for path in unused:
            path.unlink(missing_ok=True)
        if texts:
            await self._forget(texts)
        return len(unused)

    def _stored(self) -> list[Path]:
        """Only files with the name of a stored upload, and not a new one."""
        before = time.time() - self.FRESH_S
        kinds = {f".{kind.value}" for kind in MediaType}
        return [
            path
            for path in self._root.glob("*.*")
            if path.suffix in kinds
            and len(path.stem) == 64
            and path.stat().st_mtime < before
        ]

    async def _text_hash(self, path: Path) -> str | None:
        """The lab knows a document by the hash of its text."""
        if path.suffix == f".{MediaType.TXT.value}":
            return path.stem
        if path.suffix != f".{MediaType.PDF.value}":
            return None
        try:
            text = await self._reader.text(path.stem)
        except (LabCallError, StudioError):
            return None
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    async def _forget(self, texts: list[str]) -> None:
        for start in range(0, len(texts), 1000):
            try:
                await self._labs.post(
                    CorpusReader.LAB, "/forget", {"texts": texts[start : start + 1000]}
                )
            except LabCallError as error:
                # Chunks without a use go later by their age.
                logger.warning("the RAG lab keeps some chunks for now: %s", error)
                return
