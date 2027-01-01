"""The right to write comes before the file is read."""

import pytest
from studio_client import StudioTestClient
from team_world import Team


class TestUploadRights:
    @pytest.fixture
    def team(self, tmp_path):
        with StudioTestClient.admin(tmp_path) as (admin, _):
            yield Team(admin)

    @pytest.mark.parametrize("path", ["/api/v1/assets", "/api/v1/assets/check"])
    def test_a_viewer_gets_no_answer_about_the_file(self, team, path):
        team.give("support", "can", "viewer")
        answer = team["can"].post(
            path,
            params={"project": "support"},
            data={"kind": "dataset", "name": "rows"},
            files={"file": ("rows.jsonl", b"not json")},
        )
        assert answer.status_code == 403
