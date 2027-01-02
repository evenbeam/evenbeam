"""A new name for a dataset or a corpus."""

import pytest
from studio_client import StudioTestClient
from team_world import Team

SUPPORT = {"project": "support"}
NAMES = "/api/v1/asset-names"
SETTINGS = "/api/v1/agents/bot/gate-settings"
ROWS = b"".join(b'{"question": "q%d", "label": "yes"}\n' % n for n in range(80))


class TestRename:
    @pytest.fixture
    def team(self, tmp_path):
        with StudioTestClient.admin(tmp_path, uploads_dir=str(tmp_path / "up")) as (
            admin,
            _,
        ):
            yield Team(admin)

    @staticmethod
    def upload(team: Team, name: str, kind: str = "dataset") -> dict:
        file = ("a.jsonl", ROWS) if kind == "dataset" else ("a.txt", b"14 days")
        made = team["lena"].post(
            "/api/v1/assets",
            params=SUPPORT,
            data={"kind": kind, "name": name},
            files={"file": file},
        )
        assert made.status_code == 201, made.text
        return made.json()

    @staticmethod
    def rename(team: Team, asset: dict, name: str, user: str = "lena"):
        body = {"key": str(asset["id"]), "name": name}
        return team[user].put(NAMES, json=body)

    def test_the_gate_of_an_agent_follows_the_name(self, team: Team) -> None:
        asset = self.upload(team, "golden")
        saved = team["lena"].put(SETTINGS, params=SUPPORT, json={"dataset": "golden"})
        assert saved.status_code == 200, saved.text

        assert self.rename(team, asset, "refunds").status_code == 200

        shown = team["lena"].get(f"/api/v1/assets/{asset['id']}").json()
        assert (shown["name"], shown["versions"]) == ("refunds", 1)
        view = team["lena"].get(SETTINGS, params=SUPPORT).json()
        assert view["settings"]["dataset"] == "refunds"
        assert view["dataset"].startswith("refunds@1")

    def test_a_name_in_use_and_a_wrong_name(self, team: Team) -> None:
        asset = self.upload(team, "golden")
        self.upload(team, "other")

        refused = self.rename(team, asset, "other")
        assert refused.status_code == 409
        assert "the name 'other' is in use" in refused.text
        assert self.rename(team, asset, "Not a name").status_code == 422
        assert self.rename(team, asset, "golden").status_code == 200
        assert self.rename(team, asset, "mine", "burak").status_code == 404

    def test_a_corpus_that_a_version_reads_keeps_its_name(self, team: Team) -> None:
        used, free = (
            self.upload(team, "rules", "corpus"),
            self.upload(team, "faq", "corpus"),
        )
        spec = {
            "model": "llama3.2:3b",
            "prompt": {"name": "p", "template": "{rules} {question}"},
            "steps": [
                {
                    "kind": "search",
                    "name": "rules",
                    "corpus_ref": "rules",
                    "query": "{question}",
                }
            ],
        }
        made = team["lena"].post(
            "/api/v1/agents/bot/versions", params=SUPPORT, json=spec
        )
        assert made.status_code in (200, 201), made.text

        refused = self.rename(team, used, "policy")
        assert refused.status_code == 409
        assert "bot reads 'rules' by its name" in refused.text
        assert self.rename(team, free, "help").status_code == 200
