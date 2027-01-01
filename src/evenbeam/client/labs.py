"""Calls to the lab services over HTTP.

Studio does not import the labs: each lab runs as its own service, and
a lab node sends one request to its API.
"""

import os
from typing import Any, ClassVar

import httpx

from .errors import LabCallError
from .lab_cost import LabCost
from .lab_space import LabSpace
from .spending import Spending


class LabClient:
    # The lab says in its answer how many model calls the request cost.
    CALLS: ClassVar[str] = "X-Evenbeam-Model-Calls"
    TOKENS: ClassVar[str] = "X-Evenbeam-Model-Tokens"
    # lab -> (environment variable, default URL in the platform network)
    LABS: ClassVar[dict[str, tuple[str, str]]] = {
        "review": ("REVIEW_LAB_URL", "http://review-lab:8000"),
        "memory": ("MEMORY_LAB_URL", "http://memory-lab:8000"),
        "schema": ("SCHEMA_LAB_URL", "http://schema-lab:8000"),
        "prompt": ("PROMPT_LAB_URL", "http://promptops-lab:8000"),
        "rag": ("RAG_LAB_URL", "http://rag-lab:8000"),
    }

    def __init__(
        self,
        urls: dict[str, str],
        timeout_s: float = 600.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._urls = {lab: url.rstrip("/") for lab, url in urls.items()}
        self._client = httpx.AsyncClient(timeout=timeout_s, transport=transport)

    @property
    def urls(self) -> dict[str, str]:
        return dict(self._urls)

    @classmethod
    def from_env(cls) -> "LabClient":
        return cls(
            {lab: os.getenv(env, default) for lab, (env, default) in cls.LABS.items()}
        )

    async def post(self, lab: str, path: str, body: dict[str, Any]) -> dict[str, Any]:
        """One request. Its model calls count in the daily limits."""
        spending = Spending.now()
        cost = LabCost.of(lab, path, body)
        if spending is None or cost.calls == 0:
            return (await self._send(lab, path, json=body)).json()
        spender, meter = spending
        held = await meter.hold(spender, cost.calls, cost.tokens)
        calls = tokens = 0
        try:
            response = await self._send(lab, path, json=body)
            calls = self.number(response, self.CALLS, 1)
            tokens = self.number(response, self.TOKENS, 0)
            return response.json()
        finally:
            await meter.settle(held, spender, calls, tokens)

    @staticmethod
    def number(response: httpx.Response, name: str, without: int) -> int:
        """``without``: for an older lab that does not count its calls."""
        text = response.headers.get(name, "")
        return int(text) if text.isdecimal() else without

    async def _send(self, lab: str, path: str, **content: Any) -> httpx.Response:
        if lab not in self._urls:
            raise LabCallError(lab, path, "unknown lab")
        try:
            response = await self._client.post(
                self._urls[lab] + path, headers=LabSpace.headers(), **content
            )
        except httpx.HTTPError as error:
            raise LabCallError(lab, path, f"{type(error).__name__}: {error}") from error
        if response.is_error:
            raise LabCallError(
                lab, path, f"HTTP {response.status_code}: {response.text[:500]}"
            )
        return response

    async def upload(
        self, lab: str, path: str, filename: str, content: bytes
    ) -> dict[str, Any]:
        """Posts one file as multipart form field ``file``."""
        sent = await self._send(lab, path, files={"file": (filename, content)})
        return sent.json()

    async def close(self) -> None:
        await self._client.aclose()
