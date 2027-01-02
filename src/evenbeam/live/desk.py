"""Asks an agent one question and counts what that used."""

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from evenbeam.assets.documents import FlowDocuments
from evenbeam.auth import Principal
from evenbeam.client.errors import SpentError
from evenbeam.client.hurried import HurriedChat
from evenbeam.client.lab_directory import LabDirectory
from evenbeam.client.lab_space import LabSpace
from evenbeam.client.labs import LabClient
from evenbeam.client.patient import ChatClient
from evenbeam.client.spending import Spender, Spending
from evenbeam.errors import InvalidInputError, QuotaExceededError
from evenbeam.flow import (
    AgentFlow,
    CorpusReader,
    DocumentSearch,
    FlowAnswer,
    FlowRules,
    FlowRunner,
)
from evenbeam.providers import ProviderService
from evenbeam.quotas import QuotaService


class QuestionDesk:
    """The way of every question outside a gate: the rules of the flow, the
    providers that the project may use, its daily limit, then the steps."""

    # Characters of one field: a longer text is a document, not a question.
    LONGEST = 50_000

    def __init__(
        self,
        chat: ChatClient,
        lab_client: LabClient,
        labs: LabDirectory,
        uploads_dir: str,
        providers: ProviderService,
        quotas: QuotaService,
    ) -> None:
        self._uploads_dir = uploads_dir
        self._labs = labs
        self.use(chat, lab_client)
        self._providers = providers
        self._quotas = quotas

    def use(self, chat: ChatClient, lab_client: LabClient) -> None:
        """The models and the document search that answer."""
        self._chat = chat
        self._search = DocumentSearch(self._uploads_dir, lab_client)

    @property
    def search(self) -> DocumentSearch:
        return self._search

    async def documents(
        self, session: AsyncSession, project_id: int, flow: AgentFlow
    ) -> dict[str, str]:
        return await FlowDocuments.now(session, project_id, flow)

    async def ask(
        self,
        principal: Principal,
        project_id: int,
        flow: AgentFlow,
        fields: dict[str, Any],
        for_person: bool = True,
    ) -> FlowAnswer:
        """``flow`` names each corpus by its sha256. ``for_person`` False: a
        question of an app, which the project pays and not the owner of the
        key. Raises NotAskedError when a service does not answer."""
        self._check(flow, fields)
        await self._check_search(flow)
        await self._providers.check(principal, project_id, set(flow.models()))
        payer = principal if for_person else None
        await self._quotas.check(payer, project_id)
        LabSpace.enter(project_id, LabSpace.user(principal.user_id))
        spender = Spender(
            project_id=project_id, user_id=payer.user_id if payer else None
        )
        Spending.enter(spender, self._quotas.ledger, may_swap=for_person)
        try:
            return await FlowRunner(HurriedChat(self._chat), self._search).answer(
                flow, fields
            )
        except SpentError as error:
            raise QuotaExceededError(str(error)) from error

    @classmethod
    def _check(cls, flow: AgentFlow, fields: dict[str, Any]) -> None:
        if problem := FlowRules.problem(flow):
            raise InvalidInputError(problem)
        for name in flow.inputs():
            value = fields.get(name)
            if not isinstance(value, str) or not value.strip():
                raise InvalidInputError(f"the agent needs the field '{name}' as text")
            if len(value) > cls.LONGEST:
                raise InvalidInputError(
                    f"the field '{name}' is longer than {cls.LONGEST} characters"
                )

    async def _check_search(self, flow: AgentFlow) -> None:
        if flow.searches():
            await self.check_lab()

    async def check_lab(self) -> None:
        """The document search runs in this installation."""
        needed = {CorpusReader.LAB}
        if off := await self._labs.turned_off(needed):
            raise InvalidInputError(LabDirectory.off_message(off))
        if missing := await self._labs.missing(needed):
            raise InvalidInputError(LabDirectory.not_installed_message(missing))
