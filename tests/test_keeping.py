"""Old data is deleted for good, and only old data."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from studio_client import StudioTestClient
from team_world import PASSWORD, Team

from evenbeam.archive import ArchiveService
from evenbeam.client.errors import LabCallError
from evenbeam.db.tables import (
    AgentVersionRow,
    AppSettingRow,
    AssetVersionRow,
    AuditRow,
    GateRunRow,
    NoteRow,
    ProjectRow,
    RunRow,
    UserRow,
)
from evenbeam.server import StudioApp

SUPPORT = {"project": "support"}
SPEC = {"model": "llama3.2:3b", "prompt": {"name": "p", "template": "T: {text}"}}
TIMES = {"archived_days": 30, "run_days": 90, "audit_days": 365}


class FakeLabs:
    """Keeps the calls; ``off``: no lab answers."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.off = False

    async def post(self, lab: str, path: str, body: dict) -> dict:
        if self.off:
            raise LabCallError(lab, path, "the lab is off")
        assert path == "/forget"
        self.calls.append((lab, body))
        return {}


class World(Team):
    def __init__(self, admin: TestClient, studio: StudioApp) -> None:
        super().__init__(admin)
        StudioTestClient.join(admin, "support")
        self.studio = studio
        self.labs = FakeLabs()
        studio.keeping._labs = studio.keeping._files._labs = self.labs
        studio.keeping._files.FRESH_S = -1.0
        self.call(self._start_now)

    def call(self, work, *args):
        return self.admin.portal.call(work, *args)

    async def _start_now(self) -> None:
        async with self.studio.database.session() as session, session.begin():
            await session.execute(update(AppSettingRow).values(value={}))

    def count(self, table) -> int:
        return self.call(self._count, table)

    async def _count(self, table) -> int:
        async with self.studio.database.session() as session:
            return await session.scalar(select(func.count()).select_from(table))

    def put_row(self, row) -> int | str:
        return self.call(self._put_row, row)

    async def _put_row(self, row) -> int | str:
        async with self.studio.database.session() as session, session.begin():
            if isinstance(row, RunRow):
                row.project_id = await session.scalar(
                    select(ProjectRow.id).where(ProjectRow.slug == "support")
                )
            session.add(row)
            await session.flush()
            return row.id

    def night(self, in_days: int = 0):
        """The pass of a later night."""
        keeping = self.studio.keeping
        keeping._now = lambda: datetime.now(UTC) + timedelta(days=in_days)
        return self.call(keeping.night)

    def upload(self, kind: str, name: str, content: bytes) -> int:
        made = self["lena"].post(
            "/api/v1/assets",
            params=SUPPORT,
            data={"kind": kind, "name": name},
            files={
                "file": (f"{name}.{'jsonl' if kind == 'dataset' else 'txt'}", content)
            },
        )
        assert made.status_code == 201, made.text
        return made.json()["id"]

    def archive(self, kind: str, key: object) -> None:
        body = {"kind": kind, "key": str(key), "archived": True, **SUPPORT}
        put = self["lena"].put("/api/v1/archive", json=body)
        assert put.status_code == 200, put.text

    def version(self, stage: str = "draft") -> int:
        made = self["lena"].post(
            "/api/v1/agents/bot/versions", params=SUPPORT, json=SPEC
        )
        assert made.status_code == 201, made.text
        return self.call(self._stage, stage)

    async def _stage(self, stage: str) -> int:
        async with self.studio.database.session() as session, session.begin():
            version = await session.scalar(select(AgentVersionRow))
            version.stage = stage
            return version.id

    def run(self, run_id: str, status: str = "succeeded", gate_of: int | None = None):
        now = datetime.now(UTC)
        self.put_row(
            RunRow(
                id=run_id,
                workflow_name="w",
                workflow={},
                params={},
                status=status,
                created_at=now,
                lost=0,
            )
        )
        if gate_of is not None:
            return self.put_row(
                GateRunRow(
                    agent_version_id=gate_of,
                    suite="s",
                    suite_hash="h",
                    run_id=run_id,
                    verdict="PASS",
                    created_at=now,
                    trigger="manual",
                )
            )


@pytest.fixture
def world(tmp_path):
    with StudioTestClient.admin(tmp_path, uploads_dir=str(tmp_path / "up")) as (
        admin,
        studio,
    ):
        world = World(admin, studio)
        world.files = tmp_path / "up"
        yield world


class TestNight:
    def test_an_archived_thing_goes_after_its_days(self, world: World) -> None:
        asset = world.upload("dataset", "golden", b'{"text": "a"}\n')
        world.archive("asset", asset)
        [listed] = world["lena"].get("/api/v1/archive").json()
        gap = datetime.fromisoformat(listed["deleted_on"]) - datetime.fromisoformat(
            listed["archived_at"]
        )
        assert gap == timedelta(days=30)
        assert world.night(29).archived == 0
        assert world.night(31).archived == 1
        assert world.count(AssetVersionRow) == 0
        StudioTestClient.sign_in(world["lena"], "lena", PASSWORD)
        assert world["lena"].get("/api/v1/archive").json() == []
        assert list(world.files.glob("*.jsonl")) == []

    def test_what_is_in_use_stays(self, world: World) -> None:
        world.upload("dataset", "golden", b'{"text": "a"}\n')
        assert world.night(200).archived == 0
        assert world.count(AssetVersionRow) == 1
        assert len(list(world.files.glob("*.jsonl"))) == 1

    def test_a_shared_file_goes_with_its_last_owner(self, world: World) -> None:
        first = world.upload("corpus", "one", b"The same text.")
        second = world.upload("corpus", "two", b"The same text.")
        world.archive("asset", first)
        world.night(31)
        [file] = world.files.glob("*.txt")
        # The session ended in that month.
        StudioTestClient.sign_in(world["lena"], "lena", PASSWORD)
        world.archive("asset", second)
        world.night(31)
        assert not file.exists()
        assert ("rag", {"texts": [file.stem]}) in world.labs.calls

    def test_an_agent_goes_with_its_gates_runs_and_comments(self, world: World) -> None:
        gate = world.run("r1", gate_of=world.version())
        for kind, target in (
            ("agent", "bot"),
            ("version", "bot@1"),
            ("gate", str(gate)),
        ):
            made = world["lena"].post(
                "/api/v1/notes",
                params=SUPPORT,
                json={"target_kind": kind, "target": target, "body": "hello"},
            )
            assert made.status_code == 201, made.text
        world.archive("agent", "bot")
        assert world.night(31).archived == 1
        for table in (AgentVersionRow, GateRunRow, RunRow, NoteRow):
            assert world.count(table) == 0, table

    def test_a_document_that_an_agent_reads_stays(
        self, world: World, monkeypatch
    ) -> None:
        from evenbeam.keeping import Removal

        async def readers(session, row):
            return ["bot"]

        asset = world.upload("corpus", "rules", b"Text.")
        world.archive("asset", asset)
        monkeypatch.setattr(Removal, "users_of", readers)
        assert world.night(31).archived == 0

    def test_old_runs_go_but_not_the_proof_of_a_live_version(
        self, world: World
    ) -> None:
        world.run("live", gate_of=world.version("production"))
        world.run("old")
        world.run("paused", status="paused")
        assert world.night(89).runs == 0
        assert world.night(91).runs == 1
        assert world.count(RunRow) == 2

    def test_the_audit_log_goes_after_a_year(self, world: World) -> None:
        now = datetime.now(UTC)
        for days in (364, 366, 1000):
            world.put_row(
                AuditRow(
                    at=now - timedelta(days=days), action="old", target="t", detail={}
                )
            )
        assert world.night().audit == 2
        log = world.admin.get("/api/v1/audit").json()
        assert sum(entry["action"] == "old" for entry in log) == 1
        assert log[0]["action"] == "keeping.night"

    def test_zero_days_keep_for_ever(self, world: World) -> None:
        world.archive("asset", world.upload("dataset", "golden", b'{"a": 1}\n'))
        world.run("old")
        body = dict.fromkeys(TIMES, 0)
        assert world.admin.put("/api/v1/admin/keeping", json=body).status_code == 200
        assert world.night(400).model_dump() == dict.fromkeys(
            ("archived", "runs", "audit", "files"), 0
        )
        assert world["lena"].get("/api/v1/archive").json()[0]["deleted_on"] is None

    def test_an_update_gives_thirty_days(self, tmp_path) -> None:
        with StudioTestClient.admin(tmp_path) as (admin, studio):
            starts = admin.get("/api/v1/admin/keeping").json()["starts_at"]
            left = datetime.fromisoformat(starts) - datetime.now(UTC)
            assert timedelta(days=29) < left <= timedelta(days=30)
            studio.keeping._now = lambda: datetime.now(UTC) + timedelta(days=29)
            assert admin.portal.call(studio.keeping.night).audit == 0

    def test_a_lab_that_is_off_stops_nothing(self, world: World) -> None:
        world.archive("asset", world.upload("corpus", "rules", b"Text."))
        world.labs.off = True
        assert world.night(31).archived == 1


class TestAtOnce:
    PATH = "/api/v1/archive/delete"

    def test_only_an_archived_thing_and_only_an_admin(self, world: World) -> None:
        asset = world.upload("dataset", "golden", b'{"text": "a"}\n')
        body = {"kind": "asset", "key": str(asset)}
        assert world.admin.post(self.PATH, json=body).status_code == 409
        world.archive("asset", asset)
        assert world["lena"].post(self.PATH, json=body).status_code == 403
        assert world.admin.post(self.PATH, json=body).status_code == 204
        assert world.count(AssetVersionRow) == 0
        assert list(world.files.glob("*.jsonl")) == []
        actions = [one["action"] for one in world.admin.get("/api/v1/audit").json()]
        assert "asset.delete" in actions


class TestErasePerson:
    def test_a_person(self, world: World) -> None:
        can = world["can"]
        mine = can.get("/api/v1/me").json()["personal_project"]
        can.post(
            "/api/v1/agents",
            params={"project": mine},
            json={"slug": "own", "type": "chat"},
        )
        user_id = can.get("/api/v1/me").json()["user_id"]
        path = "/api/v1/users/can/erase"
        assert world["lena"].post(path).status_code == 403
        assert world.admin.post(path).status_code == 409
        world.admin.patch("/api/v1/users/can", json={"is_active": False})
        assert world.admin.post(path).status_code == 204
        names = [one["username"] for one in world.admin.get("/api/v1/users").json()]
        assert "can" not in names
        assert f"deleted-{user_id}" in names
        assert can.get("/api/v1/me").status_code == 401
        [(lab, body)] = world.labs.calls
        assert lab == "memory"
        assert all(one.endswith(f"/user-{user_id}") for one in body["owners"])
        assert self._projects(world, user_id) == 0
        members = world["lena"].get("/api/v1/teams/support/members").json()
        assert "can" not in str(members)

    @staticmethod
    def _projects(world: World, user_id: int) -> int:
        async def count() -> int:
            async with world.studio.database.session() as session:
                return await session.scalar(
                    select(func.count())
                    .select_from(ProjectRow)
                    .where(ProjectRow.owner_user_id == user_id)
                )

        return world.call(count)


def test_every_archived_kind_has_a_remover() -> None:
    from evenbeam.keeping import Removal

    assert set(Removal.CONTENT) == set(ArchiveService.ROWS.values())
    assert UserRow not in Removal.CONTENT
