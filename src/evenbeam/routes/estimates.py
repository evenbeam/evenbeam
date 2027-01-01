"""The tokens and the cost of a piece of work: ``POST /api/v1/estimates``."""

from fastapi import APIRouter, Request

from evenbeam.auth import Authenticator
from evenbeam.estimates import Estimate, EstimateRequest, EstimateService


class EstimateRoutes:
    def __init__(self, service: EstimateService, authenticator: Authenticator) -> None:
        self._service = service
        self._auth = authenticator
        self.router = APIRouter(prefix="/api/v1", tags=["quotas"])
        self.router.add_api_route(
            "/estimates", self.estimate, methods=["POST"], response_model=Estimate
        )

    async def estimate(
        self, body: EstimateRequest, request: Request, project: str | None = None
    ) -> Estimate:
        """About how many tokens a gate, a run, a lab request or some
        questions use, and what the limits of today still give. Nothing
        starts."""
        return await self._service.of(
            await self._auth.principal(request), project, body
        )
