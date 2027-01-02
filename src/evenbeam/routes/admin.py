"""Platform administration: ``/api/v1/users``, ``/api/v1/audit``."""

from fastapi import APIRouter, Query, Request
from pydantic import AwareDatetime

from evenbeam.audit import AuditEntry, AuditLog, AuditSearch
from evenbeam.audit.alerts import SecurityAlerts
from evenbeam.audit.models import SecurityAlert
from evenbeam.auth import (
    AccessPolicy,
    AccountService,
    Authenticator,
    AuthService,
    PasswordLinkCreated,
    PasswordLinkService,
    TwoStepService,
    UserCreate,
    UserRecord,
    UserUpdate,
)
from evenbeam.errors import InvalidInputError


class AdminRoutes:
    def __init__(
        self,
        service: AuthService,
        accounts: AccountService,
        links: PasswordLinkService,
        two_step: TwoStepService,
        audit: AuditLog,
        alerts: SecurityAlerts,
        authenticator: Authenticator,
        policy: AccessPolicy,
    ) -> None:
        self._service = service
        self._accounts = accounts
        self._links = links
        self._two_step = two_step
        self._audit = audit
        self._alerts = alerts
        self._auth = authenticator
        self._policy = policy
        self.router = APIRouter(prefix="/api/v1", tags=["admin"])
        self.router.add_api_route(
            "/users", self.list_users, methods=["GET"], response_model=list[UserRecord]
        )
        self.router.add_api_route(
            "/users",
            self.create_user,
            methods=["POST"],
            response_model=UserRecord,
            status_code=201,
        )
        self.router.add_api_route(
            "/users/{username}",
            self.update_user,
            methods=["PATCH"],
            response_model=UserRecord,
        )
        self.router.add_api_route(
            "/users/{username}/password-link",
            self.password_link,
            methods=["POST"],
            response_model=PasswordLinkCreated,
            status_code=201,
        )
        self.router.add_api_route(
            "/users/{username}/sign-out",
            self.sign_out,
            methods=["POST"],
            status_code=204,
        )
        self.router.add_api_route(
            "/users/{username}/two-step-off",
            self.two_step_off,
            methods=["POST"],
            status_code=204,
        )
        self.router.add_api_route(
            "/audit/alerts",
            self.list_alerts,
            methods=["GET"],
            response_model=list[SecurityAlert],
        )
        self.router.add_api_route(
            "/audit", self.list_audit, methods=["GET"], response_model=list[AuditEntry]
        )
        self.router.add_api_route(
            "/audit/search",
            self.search_audit,
            methods=["POST"],
            response_model=list[AuditEntry],
        )

    async def list_users(self, request: Request) -> list[UserRecord]:
        self._policy.require(await self._auth.principal(request), "user.manage")
        return await self._service.list_users()

    async def create_user(self, body: UserCreate, request: Request) -> UserRecord:
        principal = await self._auth.confirmed(request)
        self._policy.require(principal, "user.manage")
        return await self._service.create_user(body, principal.user_id)

    async def update_user(
        self, username: str, body: UserUpdate, request: Request
    ) -> UserRecord:
        """Deactivate or activate a user, or give and take admin or auditor rights.
        Deactivation ends the sessions and revokes the API keys."""
        principal = await self._auth.confirmed(request)
        self._policy.require(principal, "user.manage")
        user = None
        if body.is_admin is not None:
            user = await self._accounts.set_admin(principal, username, body.is_admin)
        if body.is_auditor is not None:
            user = await self._accounts.set_auditor(
                principal, username, body.is_auditor
            )
        if body.is_active is not None:
            user = await self._accounts.set_active(principal, username, body.is_active)
        if user is None:
            raise InvalidInputError("nothing to change")
        return user

    async def password_link(
        self, username: str, request: Request
    ) -> PasswordLinkCreated:
        """A link with which the user sets the own password. It works one
        time, for 24 hours. The old password works until then."""
        principal = await self._auth.confirmed(request)
        self._policy.require(principal, "user.manage")
        return await self._links.create(principal, username)

    async def sign_out(self, username: str, request: Request) -> None:
        """End every session of a user. The password stays."""
        principal = await self._auth.principal(request)
        self._policy.require(principal, "user.manage")
        await self._accounts.sign_out(principal, username)

    async def two_step_off(self, username: str, request: Request) -> None:
        """For a user without the phone and the recovery codes."""
        principal = await self._auth.confirmed(request)
        self._policy.require(principal, "user.manage")
        await self._two_step.remove(principal, username)

    async def list_alerts(self, request: Request) -> list[SecurityAlert]:
        """What to look at in the audit log of the last seven days."""
        return await self._alerts.recent(await self._auth.principal(request))

    async def list_audit(
        self,
        request: Request,
        limit: int = Query(default=100, ge=1, le=1000),
        action: str | None = None,
        before: int | None = Query(default=None, ge=1),
        actor: str | None = None,
        since: AwareDatetime | None = None,
        until: AwareDatetime | None = None,
    ) -> list[AuditEntry]:
        """Newest first. ``before``: only entries older than this id, for
        the next page. ``actor``: a username. ``since`` and ``until``: a
        time with its zone; ``until`` itself is not in the list."""
        self._policy.require(await self._auth.principal(request), "audit.read")
        return await self._audit.list(
            limit,
            action,
            actor=actor,
            before=before,
            since=since,
            until=until,
        )

    async def search_audit(
        self, body: AuditSearch, request: Request
    ) -> list[AuditEntry]:
        """Newest first. ``search``: a part of the person, the action or the
        target."""
        self._policy.require(await self._auth.principal(request), "audit.read")
        return await self._audit.list(
            body.limit,
            kinds=body.area.kinds if body.area else (),
            search=body.search,
            before=body.before,
            since=body.since,
            until=body.until,
        )
