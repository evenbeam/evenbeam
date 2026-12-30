"""Questions to an agent: ``/api/v1/live/{project}/{agent}`` and the try of
the Studio, ``/api/v1/projects/{slug}/try-flow``."""

from fastapi import APIRouter, Request

from evenbeam.auth import Authenticator
from evenbeam.flow import FlowAnswer
from evenbeam.live import (
    FlowTrial,
    FlowTrialService,
    LiveAnswer,
    LiveQuestion,
    LiveService,
    LiveUse,
)


class LiveRoutes:
    def __init__(
        self,
        service: LiveService,
        trials: FlowTrialService,
        authenticator: Authenticator,
    ) -> None:
        self._service = service
        self._trials = trials
        self._auth = authenticator
        self.router = APIRouter(prefix="/api/v1", tags=["live"])
        for path, handler, method, model in (
            ("/live/{project}/{agent}", self.ask, "POST", LiveAnswer),
            ("/live/{project}/{agent}/use", self.use, "GET", LiveUse),
            ("/projects/{slug}/try-flow", self.try_flow, "POST", FlowAnswer),
        ):
            self.router.add_api_route(
                path, handler, methods=[method], response_model=model
            )

    async def ask(
        self, project: str, agent: str, body: LiveQuestion, request: Request
    ) -> LiveAnswer:
        """The live version of the agent answers. Use an API key of the
        project. 409: no version is live. 429: the project used its daily
        limit. 503: a provider does not answer now. The texts are not
        stored."""
        return await self._service.ask(
            await self._auth.principal(request), project, agent, body
        )

    async def use(self, project: str, agent: str, request: Request) -> LiveUse:
        """Answers, errors and time of the live address today (UTC)."""
        return await self._service.use(
            await self._auth.principal(request), project, agent
        )

    async def try_flow(
        self, slug: str, body: FlowTrial, request: Request
    ) -> FlowAnswer:
        """One question through a flow, with what every step gave. Nothing is
        stored; the model calls count in the daily limit of the project."""
        return await self._trials.ask(await self._auth.principal(request), slug, body)
