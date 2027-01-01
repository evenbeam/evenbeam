"""The audit log only grows, and says what an admin should look at."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.exc import DBAPIError
from studio_client import StudioTestClient
from team_world import Team

from evenbeam.db.tables import AuditRow

ALERTS = "/api/v1/audit/alerts"


@pytest.fixture
def studio(tmp_path):
    with StudioTestClient.admin(tmp_path) as both:
        yield both


class TestOnlyGrows:
    @staticmethod
    def run(studio, statement) -> None:
        async def work() -> None:
            async with studio[1].database.session() as session, session.begin():
                assert await session.scalar(select(AuditRow.id)) is not None
                await session.execute(statement)

        studio[0].portal.call(work)

    @pytest.mark.parametrize(
        "statement",
        [
            delete(AuditRow),
            update(AuditRow).values(action="auth.logout"),
            update(AuditRow).values(target="user:other"),
            update(AuditRow).values(at=datetime(2020, 1, 1, tzinfo=UTC)),
            update(AuditRow).values(actor_id=99),
        ],
    )
    def test_no_entry_changes_or_goes(self, studio, statement) -> None:
        with pytest.raises(DBAPIError, match="cannot change"):
            self.run(studio, statement)

    def test_a_deleted_project_leaves_its_entries(self, studio) -> None:
        self.run(studio, update(AuditRow).values(project_id=None, actor_id=None))


class TestRefused:
    def test_one_entry_for_many_refusals(self, studio) -> None:
        team = Team(studio[0])
        for _ in range(3):
            assert team["can"].get("/api/v1/users").status_code == 403
        log = team.admin.get(
            "/api/v1/audit", params={"action": "access.refused"}
        ).json()
        assert [(one["actor"], one["target"]) for one in log] == [
            ("can", "GET /api/v1/users")
        ]


class TestFind:
    @staticmethod
    def find(studio, **params) -> set[str]:
        log = studio[0].post("/api/v1/audit/search", json=params)
        assert log.status_code == 200
        return {entry["action"].split(".")[0] for entry in log.json()}

    def test_area_and_text(self, studio) -> None:
        Team(studio[0])
        assert "team" in self.find(studio)
        assert self.find(studio, area="access") >= {"user", "team"}
        assert self.find(studio, area="providers") == set()
        assert self.find(studio, search="USER:CAN") == {"auth", "user"}
        # A sign that SQL uses for "any text" is only a sign here.
        assert self.find(studio, search="%") == set()


class TestAlerts:
    def test_only_for_who_reads_the_log(self, studio) -> None:
        assert Team(studio[0])["lena"].get(ALERTS).status_code == 403

    def test_new_rights_and_many_failures(self, studio) -> None:
        admin = studio[0]
        team = Team(admin)
        assert admin.get(ALERTS).json() == []
        admin.patch("/api/v1/users/lena", json={"is_admin": True})
        hour = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)

        async def failures() -> None:
            async with studio[1].database.session() as session, session.begin():
                session.add_all(
                    AuditRow(
                        at=hour - timedelta(hours=ago, seconds=-number),
                        action="auth.login_failed",
                        target="user:lena",
                        detail={},
                    )
                    for ago, many in ((1, 25), (2, 19))
                    for number in range(many)
                )

        admin.portal.call(failures)
        found = admin.get(ALERTS).json()
        assert [(one["kind"], one["count"]) for one in found] == [
            ("rights", 1),
            ("burst", 25),
        ]
        assert found[0]["target"] == "user:lena"
        assert team["lena"].get(ALERTS).status_code == 200
