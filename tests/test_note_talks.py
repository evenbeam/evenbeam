"""Answers to notes, and the people that a note names."""

import pytest
from studio_client import StudioTestClient
from team_world import Team

from evenbeam.notes.mentions import NoteMentions

NOTES = "/api/v1/notes"


class TestNoteTalks:
    @pytest.fixture
    def team(self, tmp_path):
        with StudioTestClient.admin(tmp_path) as (admin, _):
            world = Team(admin)
            world.give("support", "can", "engineer")
            world.give("support", "ali", "viewer")
            yield world

    @staticmethod
    def write(team, who: str, body: str, code: int = 201, **more) -> dict:
        response = team[who].post(
            NOTES,
            params={"project": "support"},
            json={"target_kind": "agent", "target": "bot", "body": body, **more},
        )
        assert response.status_code == code, response.text
        return response.json()

    @staticmethod
    def inbox(team, who: str) -> list[int]:
        answer = team[who].get(NOTES, params={"project": "*", "for_me": True})
        return [note["id"] for note in answer.json()]

    def test_an_answer_to_an_answer_joins_the_same_talk(self, team):
        first = self.write(team, "can", "why?")
        second = self.write(team, "lena", "because", answers=first["id"])
        third = self.write(team, "can", "thanks", answers=second["id"])
        assert first["answers"] is None
        assert second["answers"] == third["answers"] == first["id"]

    def test_an_answer_stays_on_the_thing_of_its_talk(self, team):
        first = self.write(team, "can", "why?")
        team["lena"].post(
            "/api/v1/agents",
            params={"project": "support"},
            json={"slug": "other", "type": "chat"},
        )
        self.write(team, "can", "x", 404, answers=first["id"], target="other")
        team["can"].delete(f"{NOTES}/{first['id']}")
        self.write(team, "can", "x", 404, answers=first["id"])

    def test_a_named_person_has_it_in_the_inbox_until_the_answer(self, team):
        note = self.write(team, "can", "@lena, can you look? @can too")
        assert note["mentions"] == ["lena"]  # nobody needs to name themselves
        assert self.inbox(team, "lena") == [note["id"]]
        assert self.inbox(team, "can") == []
        self.write(team, "lena", "done", answers=note["id"])
        assert self.inbox(team, "lena") == []

    def test_a_viewer_takes_it_out_without_an_answer(self, team):
        note = self.write(team, "can", "for @ali.")
        assert self.inbox(team, "ali") == [note["id"]]
        url = f"{NOTES}/{note['id']}"
        assert team["ali"].post(f"{url}/seen").status_code == 204
        assert self.inbox(team, "ali") == []
        assert team["burak"].post(f"{url}/seen").status_code == 404

    def test_a_name_that_does_not_read_the_project_stays_text(self, team):
        # murat is in the team without a role, burak in another team.
        note = self.write(team, "can", "@murat @burak @nobody")
        assert note["mentions"] == []
        assert self.inbox(team, "murat") == self.inbox(team, "burak") == []

    def test_a_changed_note_can_name_more_people(self, team):
        note = self.write(team, "can", "hello")
        url = f"{NOTES}/{note['id']}"
        changed = team["can"].patch(url, json={"body": "hello @lena"}).json()
        assert changed["mentions"] == ["lena"]
        team["lena"].post(f"{url}/seen")
        team["can"].patch(url, json={"body": "hello again @lena"})
        assert self.inbox(team, "lena") == []

    def test_a_deleted_first_note_keeps_the_answers_apart(self, team):
        first = self.write(team, "can", "why?")
        answer = self.write(team, "lena", "because", answers=first["id"])
        team["can"].delete(f"{NOTES}/{first['id']}")
        notes = team["can"].get(NOTES, params={"project": "support"}).json()
        assert [note["id"] for note in notes] == [answer["id"]]

    def test_an_email_address_names_nobody(self):
        found = NoteMentions.names("a@b.com, @can. (@lena) and @ali-")
        assert found == {"can", "lena", "ali"}
