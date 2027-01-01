"""Daily limits of a project: ``/api/v1/admin/projects/{slug}/quota`` to
set them, ``/api/v1/projects/{slug}/quota`` to read them with today's use."""

from fastapi import APIRouter, Request

from evenbeam.auth import Authenticator
from evenbeam.quotas import (
    EverybodyTokens,
    OwnTokens,
    PersonLimits,
    ProjectQuota,
    QuotaService,
    QuotaSettings,
)


class QuotaRoutes:
    def __init__(self, service: QuotaService, authenticator: Authenticator) -> None:
        self._service = service
        self._auth = authenticator
        self.router = APIRouter(prefix="/api/v1", tags=["quotas"])
        self.router.add_api_route(
            "/admin/projects/{slug}/quota",
            self.set_quota,
            methods=["PUT"],
            response_model=ProjectQuota,
        )
        self.router.add_api_route(
            "/projects/{slug}/quota",
            self.quota,
            methods=["GET"],
            response_model=ProjectQuota,
        )

        self.router.add_api_route(
            "/admin/person-tokens",
            self.people,
            methods=["GET"],
            response_model=PersonLimits,
        )
        self.router.add_api_route(
            "/admin/person-tokens",
            self.set_everybody,
            methods=["PUT"],
            response_model=PersonLimits,
        )
        self.router.add_api_route(
            "/admin/person-tokens/{username}",
            self.set_person,
            methods=["PUT"],
            response_model=PersonLimits,
        )

    async def people(self, request: Request) -> PersonLimits:
        """The daily tokens of every person and their use today. Platform
        admin only."""
        return await self._service.people(await self._auth.principal(request))

    async def set_everybody(
        self, body: EverybodyTokens, request: Request
    ) -> PersonLimits:
        """The daily tokens of each person without a number of their own;
        null: no limit. Platform admin only (audit: quota.set)."""
        return await self._service.set_everybody(
            await self._auth.principal(request), body
        )

    async def set_person(
        self, username: str, body: OwnTokens, request: Request
    ) -> PersonLimits:
        """The daily tokens of one person; null: the number for everybody.
        Platform admin only (audit: quota.set)."""
        return await self._service.set_person(
            await self._auth.principal(request), username, body
        )

    async def set_quota(
        self, slug: str, body: QuotaSettings, request: Request
    ) -> ProjectQuota:
        """Set the daily model requests and tokens of a project; null: no
        limit. Platform admin only (audit: quota.set)."""
        return await self._service.set(await self._auth.principal(request), slug, body)

    async def quota(self, slug: str, request: Request) -> ProjectQuota:
        """The limits of a project and its use today (UTC)."""
        return await self._service.get(await self._auth.principal(request), slug)
