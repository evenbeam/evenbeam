import pytest
from gate_setup import AGENT, GateStudio
from test_assets import Jsonl

DATASETS = AGENT + "/datasets"
SETTINGS = AGENT + "/gate-settings"


@pytest.fixture
def gates(tmp_path):
    with GateStudio.open(tmp_path) as setup:
        yield setup


class TestAgentDatasets:
    def upload(self, gates, content: bytes, name: str = "golden") -> dict:
        response = gates.admin.post(
            "/api/v1/assets",
            params={"project": "support"},
            data={"kind": "dataset", "name": name, "suite": "tickets"},
            files={"file": ("set.jsonl", content)},
        )
        assert response.status_code == 201, response.text
        return response.json()

    def use(self, gates, asset: dict) -> None:
        response = gates.users["lead"].put(
            SETTINGS,
            json={"suite": "tickets", "dataset_version_id": asset["latest"]["id"]},
        )
        assert response.status_code == 200, response.text

    def test_without_gates_the_own_questions_are_current(self, gates):
        response = gates.users["viewer"].get(DATASETS)

        assert response.status_code == 200, response.text
        body = response.json()
        assert (body["project"], body["suite"]) == ("support", "tickets")
        assert body["min_rows"] == 73
        [use] = body["versions"]
        assert (use["source"], use["label"]) == ("uploaded", "tickets@1")
        assert use["current"] is True
        assert use["gates"] == 0 and use["last_verdict"] is None

    def test_an_agent_without_questions_has_no_current_dataset(self, gates):
        gates.settings(dataset=None)

        assert gates.admin.get(DATASETS).json()["versions"] == []

    def test_each_dataset_version_lists_its_gates(self, gates):
        number = gates.version("good")
        gates.gate(number)
        asset = self.upload(gates, Jsonl.tickets(73))
        self.use(gates, asset)
        gates.gate(number)
        gates.gate(gates.version("bad"))

        versions = gates.admin.get(DATASETS).json()["versions"]

        assert [(v["label"], v["current"], v["gates"]) for v in versions] == [
            ("golden@1", True, 2),
            ("tickets@1", False, 1),
        ]
        uploaded = versions[0]
        assert uploaded["source"] == "uploaded"
        assert uploaded["asset_id"] == asset["id"] and uploaded["number"] == 1
        assert uploaded["rows"] == 73
        assert uploaded["sha256"] == asset["latest"]["sha256"]
        assert uploaded["last_verdict"] is not None
        assert uploaded["last_gate_id"] is not None

    def test_a_dataset_followed_by_name_names_its_agent(self, gates):
        """The list of datasets says who uses each one."""
        asset = self.upload(gates, Jsonl.tickets(73))
        body = {"suite": "tickets", "dataset": "golden"}
        assert gates.users["lead"].put(SETTINGS, json=body).status_code == 200

        detail = gates.admin.get(f"/api/v1/assets/{asset['id']}").json()

        assert detail["latest"]["used_by"] == ["support/triage"]
        listed = gates.admin.get("/api/v1/assets", params={"kind": "dataset"}).json()
        users = {item["name"]: item["used_by"] for item in listed}
        assert users["golden"] == ["support/triage"]

    def test_two_datasets_with_the_same_rows_keep_their_names(self, gates):
        """The agent shows the dataset that a person chose, not its twin."""
        self.upload(gates, Jsonl.tickets(73), "twin")
        self.upload(gates, Jsonl.tickets(73), "chosen")
        body = {"suite": "tickets", "dataset": "chosen"}
        assert gates.users["lead"].put(SETTINGS, json=body).status_code == 200

        [use] = gates.admin.get(DATASETS).json()["versions"]

        assert use["label"] == "chosen@1"
