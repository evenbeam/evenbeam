"""Forwards a lab call of the UI after the checks of its project."""

import asyncio
import json
import logging
from typing import Any, ClassVar

import httpx

from evenbeam.auth import AccessPolicy, Principal
from evenbeam.client.errors import SpentError
from evenbeam.client.lab_cost import LabCalls, LabCost
from evenbeam.client.lab_space import LabSpace
from evenbeam.client.labs import LabClient
from evenbeam.client.spending import Spender
from evenbeam.db import Database
from evenbeam.errors import (
    ForbiddenError,
    NotFoundError,
    QuotaExceededError,
    UnsafeFileError,
)
from evenbeam.projects import ProjectScope
from evenbeam.quotas import QuotaService
from evenbeam.runs import RunService
from evenbeam.runs.model_names import ModelNames
from evenbeam.runs.store import RunStore
from evenbeam.runs.usage import ProviderGuard
from evenbeam.uploads import RejectedUploads, UploadGuard

from .models import LabBody, LabFile, LabReply
from .paths import LabPaths

logger = logging.getLogger(__name__)


class LabProxyService:
    # A lab call that changes nothing (lists, health): any project role.
    READ: ClassVar[str] = "agent.read"
    # A lab call that runs a model or stores a file: engineer or more.
    USE: ClassVar[str] = "lab.use"
    SAFE_METHODS: ClassVar[frozenset[str]] = frozenset({"GET", "HEAD", "OPTIONS"})
    # Long lab calls: Prompt lab runs a prompt 5 times on a local model.
    TIMEOUT_S: ClassVar[float] = 900.0

    def __init__(
        self,
        database: Database,
        policy: AccessPolicy,
        urls: dict[str, str],
        store: RunStore,
        guard: ProviderGuard | None = None,
        quota: QuotaService | None = None,
    ) -> None:
        self._database = database
        self._scope = ProjectScope(policy)
        self._urls = {lab: url.rstrip("/") for lab, url in urls.items()}
        self._store = store
        self.guard = guard
        self.quota = quota
        self._uploads = UploadGuard()
        self._client = httpx.AsyncClient(timeout=self.TIMEOUT_S)

    async def forward(
        self,
        principal: Principal,
        project: str | None,
        lab: str,
        method: str,
        path: str,
        query: list[tuple[str, str]],
        body: LabBody,
    ) -> LabReply:
        path = LabPaths.check(lab, method, path)
        base = self._urls.get(lab)
        if base is None:
            raise NotFoundError(f"lab '{lab}' does not exist")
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
        asked: dict[str, list[str]] = {}
        for name, value in query:
            asked.setdefault(name, []).append(value)
        await self._check(principal, project_id, [body.payload, asked])
        if body.file is not None:
            await self._check_file(principal, project_id, lab, body.file)
        cost = LabCost.NONE if safe else LabCost.of(lab, path, body.payload)
        spender = Spender(project_id=project_id, user_id=principal.user_id)
        held = await self._room(principal, spender, cost)
        calls = tokens = 0
        try:
            response = await self._client.request(
                method,
                f"{base}/{path}",
                params=query,
                # The lab keeps what it learns apart for each project.
                headers=LabSpace.of(project_id, LabSpace.user(principal.user_id)),
                **self._content(body),
            )
            if not safe:
                calls = LabClient.number(
                    response, LabClient.CALLS, 1 if cost.calls else 0
                )
                tokens = LabClient.number(response, LabClient.TOKENS, 0)
        except httpx.HTTPError as error:
            logger.warning("lab %s does not answer: %r", lab, error)
            text = f"the {lab} lab does not answer. Try again in a minute"
            return LabReply(
                status=502,
                content=json.dumps({"detail": text}).encode(),
                media_type="application/json",
            )
        finally:
            if self.quota is not None:
                await self.quota.ledger.settle(held, spender, calls, tokens)
        return LabReply(
            status=response.status_code,
            content=response.content,
            media_type=response.headers.get("content-type", "application/json"),
        )

    async def _room(
        self, principal: Principal, spender: Spender, cost: LabCalls
    ) -> int | None:
        """Room for the request in the limits of the day, else 429."""
        if self.quota is None or cost.calls == 0:
            return None
        await self.quota.check(principal, spender.project_id)
        try:
            return await self.quota.ledger.hold(spender, cost.calls, cost.tokens)
        except SpentError as error:
            raise QuotaExceededError(str(error)) from error

    @staticmethod
    def _content(body: LabBody) -> dict[str, Any]:
        if body.file is not None:
            return {"files": {"file": (body.file.name, body.file.content)}}
        return {} if body.payload is None else {"json": body.payload}

    async def _check_file(
        self, principal: Principal, project_id: int, lab: str, file: LabFile
    ) -> None:
        """The same checks as for a document that the studio stores."""
        try:
            await asyncio.to_thread(self._uploads.check, file.content, file.media_type)
        except UnsafeFileError as error:
            async with self._database.session() as session, session.begin():
                RejectedUploads.record(
                    session,
                    principal,
                    project_id,
                    f"lab:{lab}",
                    file.name,
                    file.content,
                    error,
                )
            raise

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
