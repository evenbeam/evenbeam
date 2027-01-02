"""Finds the pieces of a corpus that fit a text (RAG lab)."""

import asyncio
from collections import OrderedDict
from typing import ClassVar

from evenbeam.assets.models import MediaType
from evenbeam.assets.storage import UploadStorage
from evenbeam.client.labs import LabClient

from .models import SearchStep


class CorpusReader:
    """The text of an uploaded corpus version: a TXT file as it is, the text
    of a PDF from the RAG lab's ``/extract-document``."""

    LAB = "rag"

    def __init__(self, uploads_dir: str, client: LabClient) -> None:
        self._storage = UploadStorage(uploads_dir)
        self._client = client

    async def text(self, sha: str) -> str:
        media_type = self._storage.media_type(sha, (MediaType.TXT, MediaType.PDF))
        content = self._storage.read(sha, media_type)
        return await self.read(media_type, content, sha[:12])

    async def read(self, media_type: MediaType, content: bytes, name: str) -> str:
        """The text of a file that is perhaps not stored."""
        if media_type is MediaType.TXT:
            return content.decode("utf-8")
        answer = await self._client.upload(
            self.LAB, "/extract-document", f"{name}.pdf", content
        )
        return str(answer.get("text", ""))


class DocumentSearch:
    """Keeps the text of the last documents: a gate asks many questions about
    the same one. The lab keeps their chunks by the hash of the text."""

    KEEP: ClassVar[int] = 8

    def __init__(self, uploads_dir: str, client: LabClient) -> None:
        self._reader = CorpusReader(uploads_dir, client)
        self._client = client
        self._texts: OrderedDict[str, str] = OrderedDict()
        self._lock = asyncio.Lock()

    async def read(self, media_type: MediaType, content: bytes) -> str:
        return await self._reader.read(media_type, content, "upload")

    async def find(self, step: SearchStep, query: str) -> list[str]:
        """``step.corpus_ref`` is a sha256 here (``AgentFlow.pinned``)."""
        return (await self.find_scored(step, query))[0]

    async def find_scored(
        self, step: SearchStep, query: str
    ) -> tuple[list[str], list[float]]:
        """The pieces and how near each one is, from 0 to 1. A lab from
        before v1.1 gives no scores."""
        answer = await self._client.post(
            CorpusReader.LAB,
            "/retrieve",
            {
                "raw_text": await self.text(step.corpus_ref),
                "queries": [query],
                "chunk_size": step.chunk_size,
                "chunk_overlap": step.chunk_overlap,
                "top_k": step.top_k,
            },
        )
        results = answer.get("results") or []
        if len(results) != 1:
            raise ValueError(f"the RAG lab gave {len(results)} results for 1 query")
        pieces = [str(piece) for piece in results[0]["chunks"]]
        scores = [float(score) for score in results[0].get("scores") or []]
        return pieces, scores if len(scores) == len(pieces) else []

    async def text(self, sha: str) -> str:
        async with self._lock:
            if sha not in self._texts:
                self._texts[sha] = await self._reader.text(sha)
                if len(self._texts) > self.KEEP:
                    self._texts.popitem(last=False)
            self._texts.move_to_end(sha)
            return self._texts[sha]
