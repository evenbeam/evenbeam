"""A gate asks the agent's own questions, or it does not start."""

import pytest
from gate_setup import AGENT, GateStudio

from evenbeam.db.tables import GateRunRow


@pytest.fixture
def gates(tmp_path):
    with GateStudio.open(tmp_path) as setup:
        yield setup


class TestOwnQuestions:
    async def _ask_samples(self, gates, gate_id: int) -> None:
        """Makes a gate like the ones before v1.1: it read another dataset."""
        async with gates.studio.database.session() as session, session.begin():
            row = await session.get(GateRunRow, gate_id)
            row.resolved = {**row.resolved, "dataset_sha256": "0" * 64}

    def sample_gate(self, gates, number: int) -> dict:
        gate = gates.gate(number)
        gates.admin.portal.call(self._ask_samples, gates, gate["id"])
        return gate

    @pytest.mark.parametrize("suite", ["", "tickets"])
    def test_no_questions_no_gate(self, gates, suite):
        number = gates.version("good")
        gates.settings(dataset=None)

        response = gates.admin.post(
            f"{AGENT}/versions/{number}/gates", json={"suite": suite}
        )

        assert response.status_code == 422
        assert "no questions of its own" in response.json()["error"]["message"]
        assert gates.admin.get("/api/v1/gates").json() == []
        assert gates.models.calls == 0
        view = gates.admin.get(f"{AGENT}/gate-settings").json()
        assert (view["dataset"], view["dataset_rows"]) == (None, None)

    def test_another_suite_asks_the_same_questions(self, gates, tmp_path):
        text = (tmp_path / "suites" / "tickets.yaml").read_text(encoding="utf-8")
        (tmp_path / "suites" / "other.yaml").write_text(
            text.replace("name: tickets", "name: other"), encoding="utf-8"
        )
        number = gates.version("good")

        own = gates.gate(number)
        other = gates.gate(number, suite="other")

        assert other["suite"] == "other@1"
        shas = [gate["resolved"]["dataset_sha256"] for gate in (own, other)]
        assert shas[0] == shas[1]
        assert own["own_data"] and other["own_data"]
        assert own["dataset"] == "tickets@1"

    def test_a_pass_on_sample_questions_is_not_a_result(self, gates):
        number = gates.version("good")
        gate = self.sample_gate(gates, number)
        assert gate["verdict"] == "PASS"

        shown = gates.admin.get(f"/api/v1/gates/{gate['id']}").json()
        assert (shown["verdict"], shown["own_data"]) == ("PASS", False)
        [version] = gates.admin.get(f"{AGENT}/versions").json()
        assert version["last_gate"] is None
        [entry] = gates.admin.get("/api/v1/fleet").json()
        assert entry["gate"] is None
        assert gates.promote(number) == 403

        gates.gate(number, force=True)
        assert gates.promote(number) == 200
