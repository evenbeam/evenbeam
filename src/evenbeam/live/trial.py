"""One question through a flow of the Studio. Nothing of it is stored."""

from sqlalchemy.ext.asyncio import AsyncSession

from evenbeam.auth import AccessPolicy, Principal
from evenbeam.client.errors import NotAskedError
from evenbeam.db import Database
from evenbeam.errors import InvalidInputError
from evenbeam.flow import AgentFlow, FlowAnswer
from evenbeam.projects import ProjectScope
from evenbeam.providers import ProviderService

from .desk import QuestionDesk
from .errors import AgentBusyError
from .models import FlowTrial


class FlowTrialService:
    PERMISSION = "run.create"

    def __init__(
        self,
        database: Database,
        policy: AccessPolicy,
        desk: QuestionDesk,
        providers: ProviderService,
    ) -> None:
        self._database = database
        self._scope = ProjectScope(policy)
        self._desk = desk
        self._providers = providers

    async def ask(
        self, principal: Principal, project: str, body: FlowTrial
    ) -> FlowAnswer:
        """What every step gave, also when one of them failed."""
        async with self._database.session() as session:
            row = await self._scope.require(
                session, principal, project, self.PERMISSION
            )
            project_id = row.id
            flow = await self._pinned(session, project_id, body.flow)
        await self._check_models(flow)
        try:
            return await self._desk.ask(principal, project_id, flow, body.fields)
        except NotAskedError as error:
            raise AgentBusyError(str(error)) from error

    async def _pinned(
        self, session: AsyncSession, project_id: int, flow: AgentFlow
    ) -> AgentFlow:
        return flow.pinned(await self._desk.documents(session, project_id, flow))

    async def _check_models(self, flow: AgentFlow) -> None:
        served = await self._providers.model_names()
        for name in flow.models():
            if served is not None and name not in served:
                raise InvalidInputError(f"the gateway has no model '{name}'")
