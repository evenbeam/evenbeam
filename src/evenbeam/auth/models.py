"""Models of sign-in, sessions, keys and roles."""

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, Field, field_validator


class Role(str, Enum):
    """A role in a team. A team lead is a lead in every project of the team."""

    VIEWER = "viewer"
    ENGINEER = "engineer"
    LEAD = "lead"


class ProjectRole(str, Enum):
    """A role in one team project. A team member without one sees the
    project's name only. Each role may do all that the roles before it may."""

    VIEWER = "viewer"
    # Reads, runs gates and writes notes; changes no agent, version or asset.
    REVIEWER = "reviewer"
    ENGINEER = "engineer"
    LEAD = "lead"

    @property
    def rank(self) -> int:
        return list(ProjectRole).index(self)

    def at_most(self, cap: "ProjectRole | None") -> "ProjectRole":
        """This role, lowered to ``cap``."""
        return self if cap is None or self.rank <= cap.rank else cap


class Principal(BaseModel):
    """The signed-in user of one request, or the system scheduler."""

    # None only for the system principal of scheduled jobs.
    user_id: int | None
    username: str
    display_name: str
    is_admin: bool
    # Reads every team project and the audit log.
    is_auditor: bool = False
    # team slug -> role
    roles: dict[str, Role]
    # team project slug -> role in that project
    project_roles: dict[str, ProjectRole] = {}
    # A project API key: the only project of the request, and its most role.
    key_project: str | None = None
    key_role: ProjectRole | None = None
    # "session" (browser cookie) or "api_key" (bearer)
    via: str
    csrf_token: str | None = None
    # The slug of the user's own project.
    personal_project: str | None = None
    # Every project that the user owns without a team, the personal one too.
    own_projects: list[str] = []
    # Who can give access: the admins (for a user without a team).
    admins: list[str] = []
    # The tour of the menus opened already.
    tour_seen: bool = True
    # The two-step sign-in of the user is on.
    two_step: bool = False
    # An admin without the two-step sign-in that this installation asks for:
    # the admin rights wait until it is on.
    two_step_needed: bool = False
    # When the user typed the password in this session.
    confirmed_at: datetime | None = None

    @classmethod
    def system(cls) -> "Principal":
        """Scheduled jobs (nightly gates). Audit entries have no actor."""
        return cls(
            user_id=None,
            username="system",
            display_name="System scheduler",
            is_admin=True,
            roles={},
            via="system",
        )


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=1024)
    # With the two-step sign-in: the code of the app, or a recovery code.
    code: str | None = Field(default=None, max_length=20)


class PasswordConfirm(BaseModel):
    password: str = Field(min_length=1, max_length=1024)


class TwoStepCode(BaseModel):
    code: str = Field(min_length=6, max_length=20)


class TwoStepStart(BaseModel):
    """For the authenticator app: the QR code shows ``address``."""

    secret: str
    address: str


class RecoveryCodes(BaseModel):
    """Each code replaces the phone one time. They are shown one time."""

    codes: list[str]


class SessionGrant(BaseModel):
    """A new session. ``token`` goes only into the httpOnly cookie."""

    token: str
    csrf_token: str
    expires_at: datetime
    principal: Principal


class MeResponse(BaseModel):
    user_id: int
    username: str
    display_name: str
    is_admin: bool
    is_auditor: bool = False
    roles: dict[str, Role]
    # team slug -> permissions, so the UI hides what the user cannot do
    permissions: dict[str, list[str]]
    # team project slug -> role and permissions in that project
    project_roles: dict[str, ProjectRole] = {}
    project_permissions: dict[str, list[str]] = {}
    admin_permissions: list[str]
    personal_project: str | None = None
    # The user may do everything in these projects.
    own_projects: list[str] = []
    # Usernames of the admins, for a user without a team: whom to ask.
    admins: list[str] = []
    # False: the UI shows the tour of the menus, one time.
    tour_seen: bool = True
    two_step: bool = False
    # True: the admin rights wait until the two-step sign-in is on.
    two_step_needed: bool = False


class UserCreate(BaseModel):
    username: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]{0,62}[a-z0-9]$")
    display_name: str = Field(default="", max_length=200)
    # None: a service account that uses API keys only.
    password: str | None = Field(default=None, min_length=12, max_length=1024)
    is_admin: bool = False
    is_auditor: bool = False


class UserRecord(BaseModel):
    id: int
    username: str
    display_name: str
    is_admin: bool
    is_auditor: bool = False
    is_active: bool
    # Signs in with a code of the phone too.
    two_step: bool = False
    last_seen_at: datetime | None = None


class UserUpdate(BaseModel):
    """What an admin changes of another user; only the fields that change."""

    is_active: bool | None = None
    is_admin: bool | None = None
    is_auditor: bool | None = None


class ProfileUpdate(BaseModel):
    """What a user changes of the own account. The username stays: records
    and API clients name the user with it."""

    display_name: str = Field(max_length=200)

    @field_validator("display_name")
    @classmethod
    def _one_line(cls, value: str) -> str:
        name = " ".join(value.split())
        if not name or not name.isprintable():
            raise ValueError("give a name of visible characters")
        return name


class LinkToken(BaseModel):
    """The secret of an invite or a password link. It travels in the body: an
    address stays in logs and in the history of the browser."""

    token: str = Field(min_length=1, max_length=200)


class PasswordLinkUse(LinkToken):
    password: str = Field(min_length=12, max_length=1024)


class PasswordReset(BaseModel):
    """A new password without the old one: with a link, or from the command
    line of the server."""

    password: str = Field(min_length=12, max_length=1024)


class PasswordChange(BaseModel):
    """A new password that the user sets."""

    current: str = Field(min_length=1, max_length=1024)
    password: str = Field(min_length=12, max_length=1024)


class PasswordLinkCreated(BaseModel):
    """The token is shown once. The page of the link is ``/password/<token>``."""

    token: str
    expires_at: datetime


class PasswordLinkPreview(BaseModel):
    username: str
    # The account has no password yet.
    first: bool
    expires_at: datetime


class PasswordLinkRecord(BaseModel):
    """What a user sees of the links that an admin made for them."""

    id: int
    created_by: str | None
    created_at: datetime
    expires_at: datetime
    used_at: datetime | None
    cancelled_at: datetime | None
    seen_at: datetime | None
    # True: the link still works.
    open: bool


class OpenSession(BaseModel):
    """A browser where the user is signed in."""

    id: str
    # For example "Chrome, Windows"; empty: not known.
    device: str
    created_at: datetime
    # True: the session that asks.
    here: bool


class ApiKeyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    expires_in_days: int | None = Field(default=90, ge=1, le=365)
    # A key of one project (for CI): it works only there. None: like the user.
    project: str | None = None
    # The most the key may do in the project; at most the user's own role.
    # None: the user's role.
    role: ProjectRole | None = None


class ApiKeyRecord(BaseModel):
    prefix: str
    name: str
    project: str | None = None
    role: ProjectRole | None = None
    created_at: datetime
    expires_at: datetime | None
    revoked_at: datetime | None
    last_used_at: datetime | None


class ApiKeyCreated(ApiKeyRecord):
    # Shown once; only its hash is stored.
    key: str
