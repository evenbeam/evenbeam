"""Lab calls of the UI through the studio: ``/api/v1/labs/{lab}/...``."""

from typing import ClassVar

from fastapi import APIRouter, Request, Response

from evenbeam.auth import Authenticator
from evenbeam.labproxy import LabBody, LabBodyReader, LabPaths, LabProxyService


class LabProxyRoutes:
    METHODS: ClassVar[tuple[str, ...]] = ("GET", "POST", "PUT", "DELETE")

    def __init__(self, service: LabProxyService, authenticator: Authenticator) -> None:
        self._service = service
        self._auth = authenticator
        self._reader = LabBodyReader()
        self.router = APIRouter(prefix="/api/v1/labs", tags=["labs"])
        # Passed to the lab as it is; each lab documents its own API at
        # /docs, so the route stays out of the studio's OpenAPI document.
        self.router.add_api_route(
            "/{lab}/{path:path}",
            self.forward,
            methods=list(self.METHODS),
            include_in_schema=False,
        )

    async def forward(
        self, lab: str, path: str, request: Request, project: str | None = None
    ) -> Response:
        """Call ``path`` of the lab for ``?project=`` (default: the personal
        project). A call that runs a model or stores a file needs the
        engineer role; the model's provider and the files must be allowed
        in the project."""
        principal = await self._auth.principal(request)
        query = [
            (name, value)
            for name, value in request.query_params.multi_items()
            if name != "project"
        ]
        if request.method in LabProxyService.SAFE_METHODS:
            body = LabBody()
        elif LabPaths.takes_file(lab, path):
            body = await self._reader.file(request)
        else:
            body = await self._reader.json(request)
        reply = await self._service.forward(
            principal, project, lab, request.method, path, query, body
        )
        return Response(
            content=reply.content, status_code=reply.status, media_type=reply.media_type
        )
