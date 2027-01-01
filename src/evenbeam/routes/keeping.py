"""How long data stays: ``/api/v1/admin/keeping``, and deletion at once."""

from fastapi import APIRouter, Request

from evenbeam.auth import Authenticator
from evenbeam.keeping import (
    KeepingChange,
    KeepingService,
    KeepingSettings,
    RemoveThing,
)


class KeepingRoutes:
    def __init__(self, service: KeepingService, authenticator: Authenticator) -> None:
        self._service = service
        self._auth = authenticator
        self.router = APIRouter(prefix="/api/v1", tags=["admin"])
        self.router.add_api_route(
            "/admin/keeping", self.get, methods=["GET"], response_model=KeepingSettings
        )
        self.router.add_api_route(
            "/admin/keeping", self.set, methods=["PUT"], response_model=KeepingSettings
        )
        self.router.add_api_route(
            "/archive/delete", self.remove, methods=["POST"], status_code=204
        )
        self.router.add_api_route(
            "/users/{username}/erase", self.erase, methods=["POST"], status_code=204
        )

    async def get(self, request: Request) -> KeepingSettings:
        """The days that archived things, runs and the audit log stay."""
        return await self._service.get(await self._auth.principal(request))

    async def set(self, body: KeepingChange, request: Request) -> KeepingSettings:
        """Change them; the next night uses them (audit: keeping.settings)."""
        return await self._service.set(await self._auth.principal(request), body)

    async def remove(self, body: RemoveThing, request: Request) -> None:
        """Delete one archived thing for good. It cannot come back."""
        await self._service.remove(await self._auth.principal(request), body)

    async def erase(self, username: str, request: Request) -> None:
        """Delete the data of a deactivated user for good."""
        await self._service.erase_person(await self._auth.principal(request), username)
