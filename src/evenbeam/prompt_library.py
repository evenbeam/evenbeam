"""Puts each prompt that is in use into the prompts of its project."""

import hashlib
import json
from datetime import UTC, datetime
from typing import ClassVar

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from evenbeam.db.tables import ProjectRow, PromptRow, PromptVersionRow


class PromptLibrary:
    """A prompt can start in the version form, in an agent flow or in a test
    workflow. The Prompts page has all of them, so no text gets lost.

    The same text under the same name adds nothing. A number that is free
    stays, so ``answer@3`` of an agent is version 3 here too.
    """

    NAME_LENGTH: ClassVar[int] = 100
    # A longer number is a date or an id, not a count of versions.
    NUMBER_LENGTH: ClassVar[int] = 4

    def __init__(
        self, session: AsyncSession, project_id: int, user_id: int | None
    ) -> None:
        self._session = session
        self._project_id = project_id
        self._user_id = user_id

    @staticmethod
    def content_hash(system: str, template: str) -> str:
        text = json.dumps({"system": system, "template": template}, sort_keys=True)
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    async def keep(
        self, name: str, system: str, template: str, version: str = "", note: str = ""
    ) -> None:
        name = name.strip()[: self.NAME_LENGTH]
        if not name or not template:
            return
        prompt = await self._prompt(name)
        # A prompt that somebody uses again is not in the archive.
        prompt.archived_at = None
        texts = await self._session.execute(
            select(PromptVersionRow.number, PromptVersionRow.content_hash).where(
                PromptVersionRow.prompt_id == prompt.id
            )
        )
        saved = dict(texts.tuples().all())
        content_hash = self.content_hash(system, template)
        if content_hash in saved.values():
            return
        self._session.add(
            PromptVersionRow(
                prompt_id=prompt.id,
                number=self._number(version, set(saved)),
                system=system,
                template=template,
                content_hash=content_hash,
                note=note,
                created_by=self._user_id,
                created_at=datetime.now(UTC),
            )
        )
        await self._session.flush()

    async def _prompt(self, name: str) -> PromptRow:
        """The prompt of that name, new when there is none. One save at a time
        in a project, so two people do not make it twice."""
        await self._session.execute(
            select(ProjectRow.id)
            .where(ProjectRow.id == self._project_id)
            .with_for_update()
        )
        prompt = await self._session.scalar(
            select(PromptRow)
            .where(
                PromptRow.project_id == self._project_id,
                func.lower(PromptRow.name) == name.lower(),
            )
            .order_by(PromptRow.id)
            .limit(1)
        )
        if prompt is None:
            prompt = PromptRow(
                project_id=self._project_id, name=name, created_at=datetime.now(UTC)
            )
            self._session.add(prompt)
            await self._session.flush()
        return prompt

    @classmethod
    def _number(cls, version: str, taken: set[int]) -> int:
        if version.isdecimal() and len(version) <= cls.NUMBER_LENGTH:
            number = int(version)
            if number > 0 and number not in taken:
                return number
        return max(taken, default=0) + 1
