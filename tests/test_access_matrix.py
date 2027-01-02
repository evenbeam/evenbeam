"""Every route, called by each kind of person: who gets in, and who learns
nothing. ``access_rules`` has the expected answers."""

from collections import Counter
from collections.abc import Iterable
from typing import ClassVar

import pytest
from access_rules import AccessRules
from access_world import AccessWorld
from gate_setup import GateStudio

Expected = dict[str, set[int]]


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    """One world for all: a refused call changes nothing."""
    with GateStudio.open(tmp_path_factory.mktemp("access")) as gates:
        yield AccessWorld(gates)


class TestAccessMatrix:
    HIDDEN: ClassVar[set[int]] = {404}
    REFUSED: ClassVar[set[int]] = {403}
    STRANGERS: ClassVar[Expected] = {
        "anonymous": {401},
        "foreign_key": HIDDEN,
        "outsider": HIDDEN,
        "member": REFUSED,
        # An admin reads a project only as a member of its team.
        "sysadmin": {403, 404},
    }
    # From the fewest rights to the most.
    ROLES = ("viewer", "reviewer", "engineer", "lead")

    @staticmethod
    def wrong(world: AccessWorld, routes: Iterable[str], expected: Expected) -> list:
        found = []
        for route in routes:
            for who, statuses in expected.items():
                answer = world.ask(who, route)
                if answer.status_code not in statuses or "secret-" in answer.text:
                    found.append((route, who, answer.status_code))
        return found

    def test_every_route_has_a_rule(self, world):
        rules = Counter(AccessRules.every())
        assert len(world.routes()) > 150
        assert set(world.routes()) - set(rules) == set(), "add it to access_rules.py"
        assert set(rules) - set(world.routes()) == set(), "the route is gone"
        assert [route for route, count in rules.items() if count > 1] == []

    def test_nobody_gets_in_without_a_sign_in(self, world):
        public = AccessRules.routes(AccessRules.PUBLIC)
        closed = [route for route in world.routes() if route not in public]
        assert self.wrong(world, closed, {"anonymous": {401}}) == []

    @pytest.mark.parametrize("least", list(AccessRules.PROJECT))
    def test_a_project_is_closed_to_others_and_to_lower_roles(self, world, least):
        expected = dict(self.STRANGERS)
        if least == "asker":
            expected["auditor"] = self.REFUSED
        elif least != "viewer":
            lower = self.ROLES[: self.ROLES.index(least)]
            for who in ("viewer_key", *lower):
                expected[who] = self.REFUSED
            # An old address with the team hides a team that is not theirs.
            expected["auditor"] = {403, 404}
        assert self.wrong(world, AccessRules.project(least), expected) == []

    def test_only_a_lead_or_an_admin_changes_a_team(self, world):
        others = set(world.PEOPLE) - {"anonymous", "lead", "sysadmin"}
        routes = AccessRules.routes(AccessRules.TEAM_LEAD)
        assert self.wrong(world, routes, dict.fromkeys(others, self.REFUSED)) == []

    def test_only_an_admin_changes_the_platform(self, world):
        others = set(world.PEOPLE) - {"anonymous", "sysadmin"}
        routes = AccessRules.routes(AccessRules.ADMIN)
        assert self.wrong(world, routes, dict.fromkeys(others, self.REFUSED)) == []

    def test_a_key_does_not_change_an_account(self, world):
        keys = dict.fromkeys(("viewer_key", "foreign_key"), self.REFUSED)
        routes = AccessRules.routes(AccessRules.BROWSER_ONLY)
        assert self.wrong(world, routes, keys) == []

    def test_lists_hold_nothing_of_others(self, world):
        strangers = {who: {200, 204} for who in ("foreign_key", "outsider")}
        routes = AccessRules.routes(AccessRules.SIGNED_IN)
        assert self.wrong(world, routes, strangers) == []
        for path in ("projects", "teams"):
            shown = world.people["outsider"].get(f"/api/v1/{path}").text
            assert "support" not in shown

    def test_the_rules_of_their_own(self, world):
        few = {"auditor", "sysadmin"}
        others = set(world.PEOPLE) - few - {"anonymous"}
        audit = ["GET /api/v1/audit", "POST /api/v1/audit/search"]
        assert self.wrong(world, audit, dict.fromkeys(others, self.REFUSED)) == []
        for who in few:
            assert world.ask(who, audit[0]).status_code == 200
        hidden = dict.fromkeys(("foreign_key", "outsider"), self.HIDDEN)
        routes = ["GET /api/v1/projects/{slug}", "POST /api/v1/projects"]
        assert self.wrong(world, routes, hidden) == []
        channel = ["GET /api/v1/teams/{team}/messages"]
        refused = dict.fromkeys(("foreign_key", "outsider"), self.REFUSED)
        assert self.wrong(world, channel, refused) == []

    def test_a_lab_call_needs_the_project(self, world):
        """test_lab_proxy has the addresses and bodies that a lab takes."""
        for who, statuses in self.STRANGERS.items():
            answer = world.people[who].post(
                "/api/v1/labs/schema/extract",
                params={"project": "support"},
                json={"raw_text": "t"},
            )
            assert answer.status_code in statuses, (who, answer.text)

    def test_the_right_role_gets_in(self, world):
        """Last in this class: these calls change things. The body can be too
        old by now (409, 422); the call only may not be refused."""
        refused = []
        for least in AccessRules.PROJECT:
            start = 0 if least == "asker" else self.ROLES.index(least)
            # test_runs_api reads the event stream to its end.
            routes = [
                route
                for route in AccessRules.project(least)
                if not route.endswith("/events")
            ]
            for route in sorted(routes, key=self._removes):
                for who in self.ROLES[start:]:
                    status = world.ask(who, route).status_code
                    if status in (401, 403) or status == 500:
                        refused.append((route, who, status))
        for text in (AccessRules.ADMIN, AccessRules.TEAM_LEAD):
            for route in sorted(AccessRules.routes(text), key=self._removes):
                status = world.ask("sysadmin", route).status_code
                if status in (401, 403) or status == 500:
                    refused.append((route, "sysadmin", status))
        assert refused == []

    @staticmethod
    def _removes(route: str) -> bool:
        return route.startswith("DELETE")
