"""Sign-in and the signed-in user: ``/api/v1/auth``, ``/api/v1/me``."""

from fastapi import APIRouter, Request, Response

from evenbeam.auth import (
    AccessPolicy,
    AccountService,
    ApiKeyCreate,
    ApiKeyCreated,
    ApiKeyRecord,
    Authenticator,
    AuthService,
    Device,
    LinkToken,
    LoginRequest,
    MeResponse,
    OpenSession,
    PasswordChange,
    PasswordConfirm,
    PasswordLinkPreview,
    PasswordLinkRecord,
    PasswordLinkService,
    PasswordLinkUse,
    Principal,
    ProfileUpdate,
    RecoveryCodes,
    SessionService,
    TwoStepCode,
    TwoStepService,
    TwoStepStart,
)
from evenbeam.errors import ForbiddenError


class AuthRoutes:
    def __init__(
        self,
        service: AuthService,
        accounts: AccountService,
        links: PasswordLinkService,
        two_step: TwoStepService,
        sessions: SessionService,
        authenticator: Authenticator,
        policy: AccessPolicy,
    ) -> None:
        self._service = service
        self._accounts = accounts
        self._links = links
        self._two_step = two_step
        self._sessions = sessions
        self._auth = authenticator
        self._policy = policy
        self.router = APIRouter(prefix="/api/v1", tags=["auth"])
        routes = [
            ("/auth/login", self.login, "POST", MeResponse, 200),
            ("/auth/logout", self.logout, "POST", None, 204),
            ("/me", self.me, "GET", MeResponse, 200),
            ("/me", self.change_profile, "PATCH", MeResponse, 200),
            ("/me/tour-seen", self.tour_seen, "POST", None, 204),
            ("/me/password", self.change_password, "PUT", None, 204),
            ("/me/confirm", self.confirm, "POST", None, 204),
            ("/me/sessions", self.sessions, "GET", list[OpenSession], 200),
            ("/me/sessions/{session_id}", self.end_session, "DELETE", None, 204),
            ("/me/two-step/start", self.two_step_start, "POST", TwoStepStart, 200),
            ("/me/two-step/on", self.two_step_on, "POST", RecoveryCodes, 200),
            ("/me/two-step/off", self.two_step_off, "POST", None, 204),
            ("/me/password-links", self.my_links, "GET", list[PasswordLinkRecord], 200),
            ("/me/password-links/cancel", self.cancel_link, "POST", None, 204),
            ("/me/password-links/seen", self.links_seen, "POST", None, 204),
            ("/password-links/preview", self.link, "POST", PasswordLinkPreview, 200),
            ("/password-links/use", self.use_link, "POST", MeResponse, 200),
            ("/me/api-keys", self.list_keys, "GET", list[ApiKeyRecord], 200),
            ("/me/api-keys", self.create_key, "POST", ApiKeyCreated, 201),
            ("/me/api-keys/{prefix}", self.revoke_key, "DELETE", None, 204),
        ]
        for path, endpoint, method, model, status in routes:
            self.router.add_api_route(
                path,
                endpoint,
                methods=[method],
                response_model=model,
                status_code=status,
            )

    async def login(
        self, body: LoginRequest, request: Request, response: Response
    ) -> MeResponse:
        grant = await self._service.login(
            body.username,
            body.password,
            self._auth.address(request),
            body.code,
            self._device(request),
        )
        self._auth.set_cookies(response, grant)
        return self._policy.describe(grant.principal)

    async def logout(self, request: Request, response: Response) -> None:
        principal = await self._auth.principal(request)  # CSRF check too
        if principal.via != "session":
            raise ForbiddenError("an API key has no session to end")
        await self._service.logout(request.cookies[Authenticator.SESSION_COOKIE])
        self._auth.clear_cookies(response)

    async def me(self, request: Request) -> MeResponse:
        return self._policy.describe(await self._auth.principal(request))

    async def change_profile(self, body: ProfileUpdate, request: Request) -> MeResponse:
        principal = await self._auth.principal(request)
        return self._policy.describe(
            await self._accounts.change_profile(principal, body)
        )

    async def tour_seen(self, request: Request) -> None:
        """The tour of the menus opened: it opens one time for each user."""
        await self._accounts.tour_seen(await self._auth.principal(request))

    async def change_password(self, body: PasswordChange, request: Request) -> None:
        """The other sessions of the user end; this one stays."""
        await self._accounts.change_password(
            await self._auth.principal(request),
            body,
            request.cookies.get(Authenticator.SESSION_COOKIE),
            self._auth.address(request),
        )

    async def confirm(self, body: PasswordConfirm, request: Request) -> None:
        """Type the password again; sensitive actions then work for 15 minutes."""
        principal, token = await self._session(request)
        await self._two_step.confirm(
            principal, body.password, token, self._auth.address(request)
        )

    async def two_step_start(self, request: Request) -> TwoStepStart:
        """The secret for an authenticator app; it works after the first code."""
        return await self._two_step.start(await self._auth.confirmed(request))

    async def two_step_on(self, body: TwoStepCode, request: Request) -> RecoveryCodes:
        """Turn the two-step sign-in on with the first code of the app."""
        principal = await self._auth.confirmed(request)
        return await self._two_step.turn_on(
            principal, body.code, request.cookies[Authenticator.SESSION_COOKIE]
        )

    async def two_step_off(self, body: TwoStepCode, request: Request) -> None:
        await self._two_step.turn_off(
            await self._auth.confirmed(request),
            body.code,
            self._auth.address(request),
        )

    async def _session(self, request: Request) -> tuple[Principal, str]:
        principal = await self._auth.principal(request)
        if principal.via != "session":
            raise ForbiddenError("sign in with the browser first")
        return principal, request.cookies[Authenticator.SESSION_COOKIE]

    async def sessions(self, request: Request) -> list[OpenSession]:
        """The browsers where you are signed in, this one first."""
        principal, token = await self._session(request)
        return await self._sessions.mine(principal, token)

    async def end_session(self, session_id: str, request: Request) -> None:
        """Sign one of your browsers out."""
        principal, _ = await self._session(request)
        await self._sessions.end(principal, session_id)

    @staticmethod
    def _device(request: Request) -> str:
        return Device.of(request.headers.get("user-agent"))

    async def my_links(self, request: Request) -> list[PasswordLinkRecord]:
        """The password links that an admin made for you, newest first."""
        return await self._links.mine(await self._auth.principal(request))

    async def cancel_link(self, request: Request) -> None:
        """Stop the open link; your password stays."""
        await self._links.cancel(await self._auth.principal(request))

    async def links_seen(self, request: Request) -> None:
        """You read that a link changed your password."""
        await self._links.seen(await self._auth.principal(request))

    async def link(self, body: LinkToken) -> PasswordLinkPreview:
        return await self._links.preview(body.token)

    async def use_link(
        self, body: PasswordLinkUse, request: Request, response: Response
    ) -> MeResponse:
        """Set the own password with a link, then sign in with it."""
        address = self._auth.address(request)
        username = await self._links.use(body.token, body.password, address)
        grant = await self._service.login(
            username, body.password, address, device=self._device(request)
        )
        self._auth.set_cookies(response, grant)
        return self._policy.describe(grant.principal)

    async def list_keys(self, request: Request) -> list[ApiKeyRecord]:
        return await self._service.list_api_keys(await self._auth.principal(request))

    async def create_key(self, body: ApiKeyCreate, request: Request) -> ApiKeyCreated:
        return await self._service.create_api_key(
            await self._auth.confirmed(request), body
        )

    async def revoke_key(self, prefix: str, request: Request) -> None:
        await self._service.revoke_api_key(await self._auth.principal(request), prefix)
