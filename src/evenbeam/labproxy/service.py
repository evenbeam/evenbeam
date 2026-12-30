"""Forwards a lab call of the UI after the checks of its project."""

import json
import logging
from typing import Any, ClassVar

import httpx

from evenbeam.auth import AccessPolicy, Principal
from evenbeam.client.lab_space import LabSpace
from evenbeam.db import Database
from evenbeam.errors import ForbiddenError, NotFoundError
from evenbeam.projects import ProjectScope
from evenbeam.runs import RunService
from evenbeam.runs.model_names import ModelNames
from evenbeam.runs.store import RunStore
from evenbeam.runs.usage import ProviderGuard, QuotaGuard

from .models import LabReply

logger = logging.getLogger(__name__)


class LabProxyService:
    # A lab call that changes nothing (lists, health): any project role.
    READ: ClassVar[str] = "agent.read"
    # A lab call that runs a model or stores a file: engineer or more.
    USE: ClassVar[str] = "lab.use"
    SAFE_METHODS: ClassVar[frozenset[str]] = frozenset({"GET", "HEAD", "OPTIONS"})
    INSIDE: ClassVar[frozenset[str]] = frozenset(
        {"docs", "redoc", "openapi.json", "metrics"}
    )
    # The lab says in its answer how many model calls the request cost.
    CALLS: ClassVar[str] = "X-Evenbeam-Model-Calls"
    TOKENS: ClassVar[str] = "X-Evenbeam-Model-Tokens"
    # Long lab calls: Prompt lab runs a prompt 5 times on a local model.
    TIMEOUT_S: ClassVar[float] = 900.0
    # Request headers that go to the lab.
    FORWARD_HEADERS: ClassVar[tuple[str, ...]] = ("content-type", "accept")

    def __init__(
        self,
        database: Database,
        policy: AccessPolicy,
        urls: dict[str, str],
        store: RunStore,
        guard: ProviderGuard | None = None,
        quota: QuotaGuard | None = None,
    ) -> None:
        self._database = database
        self._scope = ProjectScope(policy)
        self._urls = {lab: url.rstrip("/") for lab, url in urls.items()}
        self._store = store
        self.guard = guard
        self.quota = quota
        self._client = httpx.AsyncClient(timeout=self.TIMEOUT_S)

    async def forward(
        self,
        principal: Principal,
        project: str | None,
        lab: str,
        method: str,
        path: str,
        query: str,
        headers: dict[str, str],
        body: bytes,
    ) -> LabReply:
        base = self._urls.get(lab)
        if base is None:
            raise NotFoundError(f"lab '{lab}' does not exist")
        # The pages for developers of a lab show its inside.
        if path.strip("/").split("/")[0] in self.INSIDE:
            raise NotFoundError(f"lab '{lab}' has no '{path}'")
        safe = method.upper() in self.SAFE_METHODS
        async with self._database.session() as session:
            row = await self._scope.require(
                session,
                principal,
                project,
                self.READ if safe else self.USE,
                write=False,
            )
            project_id = row.id
        payload = self._json(headers, body)
        if payload is not None:
            await self._check(principal, project_id, payload)
        if self.quota is not None and not safe:
            await self.quota.check(principal, project_id)
        url = f"{base}/{path.lstrip('/')}" + (f"?{query}" if query else "")
        sent = {
            name: value
            for name, value in headers.items()
            if name.lower() in self.FORWARD_HEADERS
        }
        # The lab keeps what it learns apart for each project.
        sent |= LabSpace.of(project_id)
        try:
            response = await self._client.request(
                method, url, headers=sent, content=body
            )
        except httpx.HTTPError as error:
            logger.warning("lab %s does not answer: %r", lab, error)
            text = f"the {lab} lab does not answer. Try again in a minute"
            return LabReply(
                status=502,
                content=json.dumps({"detail": text}).encode(),
                media_type="application/json",
            )
        if self.quota is not None and not safe:
            await self.quota.add(
                project_id,
                self._number(response, self.CALLS, 1),
                self._number(response, self.TOKENS, 0),
            )
        return LabReply(
            status=response.status_code,
            content=response.content,
            media_type=response.headers.get("content-type", "application/json"),
        )

    @staticmethod
    def _number(response: httpx.Response, name: str, without: int) -> int:
        """``without``: for an older lab that does not count its calls."""
        text = response.headers.get(name, "")
        return int(text) if text.isdecimal() else without

    async def close(self) -> None:
        await self._client.aclose()

    async def _check(self, principal: Principal, project_id: int, payload: Any) -> None:
        """The models and the files of the call: providers that the project
        may use, files of the project's assets only."""
        models = ModelNames.of_value(payload)
        files: set[str] = set()
        self._collect(payload, files)
        if self.guard is not None and models:
            await self.guard.check(principal, project_id, models)
        foreign = await self._store.foreign_files(project_id, files)
        if foreign:
            raise ForbiddenError(
                f"file {foreign[0][:12]}… is not an asset of the selected project"
            )

    @classmethod
    def _collect(cls, value: Any, files: set[str]) -> None:
        if isinstance(value, dict):
            for name, item in value.items():
                if isinstance(item, str) and item:
                    if name in RunService.FILE_FIELDS:
                        files.add(item)
                else:
                    cls._collect(item, files)
        elif isinstance(value, list):
            for item in value:
                cls._collect(item, files)

    @staticmethod
    def _json(headers: dict[str, str], body: bytes) -> Any:
        content_type = next(
            (
                value
                for name, value in headers.items()
                if name.lower() == "content-type"
            ),
            "",
        )
        if not body or "json" not in content_type:
            return None
        try:
            return json.loads(body)
        except ValueError:
            return None
