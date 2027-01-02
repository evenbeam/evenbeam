"""What a copy of the database shows without the key file."""

import sqlite3
from datetime import UTC, datetime

import pytest
from sqlalchemy import select, text
from studio_client import StudioTestClient
from team_world import Team

from evenbeam.db import Sealer
from evenbeam.db.sealed import Seal
from evenbeam.db.tables import ProjectRow, RunRow

SUPPORT = {"project": "support"}


class TestSealed:
    @pytest.fixture
    def world(self, tmp_path):
        with StudioTestClient.admin(tmp_path, uploads_dir=str(tmp_path / "up")) as (
            admin,
            studio,
        ):
            yield Team(admin), studio, tmp_path

    @staticmethod
    def write(team: Team) -> None:
        team["lena"].patch("/api/v1/me", json={"display_name": "Lena Berg"})
        note = {"target_kind": "agent", "target": "bot", "body": "a secret remark"}
        made = team["lena"].post("/api/v1/notes", params=SUPPORT, json=note)
        assert made.status_code == 201, made.text

    @staticmethod
    async def write_run(studio) -> None:
        async with studio.database.session() as session, session.begin():
            project = select(ProjectRow.id).where(ProjectRow.slug == "support")
            session.add(
                RunRow(
                    id="r1",
                    project_id=await session.scalar(project),
                    workflow_name="try",
                    workflow={"name": "try", "nodes": []},
                    params={"question": "where is my parcel"},
                    status="succeeded",
                    created_at=datetime.now(UTC),
                    lost=0,
                )
            )

    @staticmethod
    def raw(studio) -> str:
        path = studio.config.database_url.split("///")[1]
        with sqlite3.connect(path) as connection:
            return "\n".join(connection.iterdump())

    def test_the_database_shows_no_name_and_no_text(self, world) -> None:
        team, studio, _ = world
        self.write(team)
        team.admin.portal.call(self.write_run, studio)
        dump = self.raw(studio)
        assert "Lena Berg" not in dump
        assert "a secret remark" not in dump
        assert "where is my parcel" not in dump
        assert team["lena"].get("/api/v1/me").json()["display_name"] == "Lena Berg"
        (note,) = team["lena"].get("/api/v1/notes", params=SUPPORT).json()
        assert note["body"] == "a secret remark"

    def test_rows_of_an_earlier_release(self, world) -> None:
        team, studio, _ = world
        self.write(team)
        portal = team.admin.portal
        portal.call(self.make_plain, studio)
        assert "Old Name" in self.raw(studio)
        assert portal.call(Sealer(studio.database).run) >= 2
        assert "Old Name" not in self.raw(studio)
        assert "old reason" not in self.raw(studio)
        assert team["lena"].get("/api/v1/me").json()["display_name"] == "Old Name"
        assert portal.call(Sealer(studio.database).run) == 0

    def test_without_the_key_the_pages_still_open(self, world) -> None:
        team, studio, tmp_path = world
        self.write(team)
        team.admin.portal.call(self.write_run, studio)
        (tmp_path / "up" / ".secrets" / "studio.key").unlink()
        studio.box._fernet = None
        assert team["lena"].get("/api/v1/me").json()["display_name"] == Seal.UNREADABLE
        assert team.admin.get("/api/v1/audit").status_code == 200
        assert len(team["lena"].get("/api/v1/runs", params=SUPPORT).json()) == 1
        one = team["lena"].get("/api/v1/runs/r1")
        assert one.status_code == 200, one.text

    @staticmethod
    async def make_plain(studio) -> None:
        """The rows as an earlier release wrote them. The rule that an audit
        entry cannot change is off only for this, and on for the Sealer."""
        rule = "SELECT sql FROM sqlite_master WHERE name = 'audit_log_no_change'"
        async with studio.database.session() as session, session.begin():
            create = await session.scalar(text(rule))
            for statement in (
                "DROP TRIGGER audit_log_no_change",
                "UPDATE users SET display_name = 'Old Name' WHERE username = 'lena'",
                "UPDATE audit_log SET reason = 'old reason', detail = '{\"a\": 1}'",
                "DELETE FROM app_settings",
                create,
            ):
                await session.execute(text(statement))
