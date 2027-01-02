"""The code of an app at the sign-in, and the password again before
sensitive actions."""

from datetime import UTC, datetime, timedelta
from typing import ClassVar
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update
from studio_client import StudioTestClient
from team_world import PASSWORD, Team

from evenbeam.auth.totp import Totp
from evenbeam.db.tables import SessionRow

LOGIN = "/api/v1/auth/login"
ADMIN = {"username": "admin", "password": StudioTestClient.ADMIN_PASSWORD}


class Phone:
    """An authenticator app. Each code is newer than the one before."""

    def __init__(self, client: TestClient, monkeypatch) -> None:
        self._steps = Totp.now()
        monkeypatch.setattr(Totp, "now", lambda: self._steps)
        self.client = client
        self.secret = ""

    def code(self) -> str:
        self._steps += 1
        return Totp.code(self.secret, self._steps)

    def turn_on(self) -> list[str]:
        started = self.client.post("/api/v1/me/two-step/start")
        assert started.status_code == 200, started.text
        self.secret = started.json()["secret"]
        on = self.client.post("/api/v1/me/two-step/on", json={"code": self.code()})
        assert on.status_code == 200, on.text
        return on.json()["codes"]


@pytest.fixture
def studio(tmp_path):
    with StudioTestClient.admin(tmp_path, uploads_dir=str(tmp_path / "up")) as both:
        yield both


@pytest.fixture
def phone(studio, monkeypatch) -> Phone:
    return Phone(studio[0], monkeypatch)


class TestTotp:
    # RFC 6238, appendix B, the last six digits of the SHA-1 codes.
    SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"

    @pytest.mark.parametrize(
        ("second", "code"),
        [(59, "287082"), (1111111109, "081804"), (20000000000, "353130")],
    )
    def test_the_codes_of_the_standard(self, second: int, code: str) -> None:
        assert Totp.code(self.SECRET, second // 30) == code

    def test_the_address_for_the_qr_code(self) -> None:
        address = urlsplit(Totp.address(self.SECRET, "lena"))
        assert address.scheme == "otpauth"
        assert parse_qs(address.query) == {
            "secret": [self.SECRET],
            "issuer": ["Evenbeam"],
        }


class TestSignIn:
    @staticmethod
    def login(client: TestClient, code: str | None = None):
        return TestClient(client.app).post(LOGIN, json={**ADMIN, "code": code})

    def test_the_password_alone_is_not_enough(self, phone: Phone) -> None:
        phone.turn_on()
        asked = self.login(phone.client)
        assert asked.status_code == 401
        assert asked.json()["error"]["code"] == "code_needed"
        assert "studio_session" not in asked.cookies
        assert self.login(phone.client, phone.code()).status_code == 200
        assert phone.client.get("/api/v1/me").json()["two_step"] is True

    def test_a_wrong_password_does_not_name_the_second_step(self, phone: Phone) -> None:
        phone.turn_on()
        body = {"username": "admin", "password": "wrong"}
        answer = TestClient(phone.client.app).post(LOGIN, json=body)
        assert answer.json()["error"]["code"] == "unauthenticated"

    def test_a_code_works_one_time(self, phone: Phone) -> None:
        phone.turn_on()
        code = phone.code()
        assert self.login(phone.client, code).status_code == 200
        assert self.login(phone.client, code).status_code == 401

    def test_a_recovery_code_works_one_time(self, phone: Phone) -> None:
        codes = phone.turn_on()
        assert len(set(codes)) == 10
        assert self.login(phone.client, codes[3]).status_code == 200
        assert self.login(phone.client, codes[3]).status_code == 401
        assert self.login(phone.client, codes[4]).status_code == 200

    def test_wrong_codes_meet_the_limit(self, phone: Phone) -> None:
        phone.turn_on()
        # A right password between the codes does not start the count again.
        answers = []
        for _ in range(12):
            self.login(phone.client)
            answers.append(self.login(phone.client, "000000").status_code)
        assert answers[0] == 401
        assert answers[-1] == 429

    def test_the_secret_is_encrypted(self, studio, phone: Phone) -> None:
        phone.turn_on()

        async def raw() -> str:
            async with studio[1].database.session() as session:
                return str(await session.scalar(text("SELECT two_step FROM users")))

        assert phone.secret not in phone.client.portal.call(raw)

    def test_turning_off_needs_a_code(self, phone: Phone) -> None:
        phone.turn_on()
        off = "/api/v1/me/two-step/off"
        assert phone.client.post(off, json={"code": "000000"}).status_code == 422
        assert phone.client.post(off, json={"code": phone.code()}).status_code == 204
        assert self.login(phone.client).status_code == 200

    def test_an_admin_helps_a_user_without_a_phone(self, studio, monkeypatch) -> None:
        team = Team(studio[0])
        Phone(team["lena"], monkeypatch).turn_on()
        path = "/api/v1/users/lena/two-step-off"
        assert team["can"].post(path).status_code == 403
        assert team.admin.post(path).status_code == 204
        assert team["lena"].get("/api/v1/me").status_code == 401
        StudioTestClient.sign_in(team["lena"], "lena", PASSWORD)


class TestAdminsNeedIt:
    @staticmethod
    def ask_it(client: TestClient, on: bool = True):
        now = client.get("/api/v1/admin/operation").json()
        return client.put("/api/v1/admin/operation", json={**now, "admin_two_step": on})

    def test_the_rights_wait(self, studio, phone: Phone) -> None:
        admin = studio[0]
        body = {"username": "second", "password": PASSWORD, "is_admin": True}
        assert admin.post("/api/v1/users", json=body).status_code == 201
        assert self.ask_it(admin).status_code == 409, "the own one comes first"
        phone.turn_on()
        assert self.ask_it(admin).status_code == 200
        second = TestClient(admin.app)
        StudioTestClient.sign_in(second, "second", PASSWORD)
        me = second.get("/api/v1/me").json()
        assert (me["is_admin"], me["two_step_needed"]) == (False, True)
        assert second.get("/api/v1/users").status_code == 403
        phone.client = second
        phone.turn_on()
        assert second.get("/api/v1/users").status_code == 200


class TestPasswordAgain:
    KEY: ClassVar[dict[str, str]] = {"name": "ci"}

    @staticmethod
    def age_sessions(studio) -> None:
        async def age() -> None:
            async with studio[1].database.session() as session, session.begin():
                old = datetime.now(UTC) - timedelta(minutes=16)
                await session.execute(update(SessionRow).values(confirmed_at=old))
                assert await session.scalar(select(SessionRow))

        studio[0].portal.call(age)

    def test_sensitive_actions_ask_again(self, studio) -> None:
        admin = studio[0]
        assert admin.post("/api/v1/me/api-keys", json=self.KEY).status_code == 201
        self.age_sessions(studio)
        keeping = {"archived_days": 1, "run_days": 1, "audit_days": 365}
        for method, path, body in (
            ("POST", "/me/api-keys", self.KEY),
            ("POST", "/users", {"username": "someone", "password": PASSWORD}),
            ("PATCH", "/users/admin", {"is_auditor": True}),
            ("PUT", "/admin/keeping", keeping),
            ("POST", "/archive/delete", {"kind": "asset", "key": "1"}),
            ("PUT", "/admin/providers/groq/key", {"key": "k" * 20}),
            ("POST", "/me/two-step/start", None),
        ):
            answer = admin.request(method, f"/api/v1{path}", json=body)
            assert answer.status_code == 403, path
            assert answer.json()["error"]["code"] == "confirm_password", path
        assert admin.get("/api/v1/users").status_code == 200
        confirm = "/api/v1/me/confirm"
        assert admin.post(confirm, json={"password": "wrong"}).status_code == 422
        body = {"password": StudioTestClient.ADMIN_PASSWORD}
        assert admin.post(confirm, json=body).status_code == 204
        assert admin.post("/api/v1/me/api-keys", json=self.KEY).status_code == 201

    def test_a_key_cannot_do_them(self, studio) -> None:
        key = studio[0].post("/api/v1/me/api-keys", json=self.KEY).json()["key"]
        client = TestClient(studio[0].app, headers={"Authorization": f"Bearer {key}"})
        assert client.get("/api/v1/users").status_code == 200
        body = {"username": "someone", "password": PASSWORD}
        assert client.post("/api/v1/users", json=body).status_code == 403
