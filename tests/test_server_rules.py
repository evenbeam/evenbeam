"""Rules of the API that close a finding of the v1.1 audit."""

import pytest
from gate_setup import AGENT, GateStudio
from studio_client import StudioTestClient
from team_world import Team

SETTINGS = f"{AGENT}/gate-settings"


@pytest.fixture
def team(tmp_path):
    with StudioTestClient.admin(tmp_path) as (admin, _studio):
        yield Team(admin)


@pytest.fixture
def gates(tmp_path):
    with GateStudio.open(tmp_path) as setup:
        yield setup


class TestAuditor:
    """Reads every team and changes nothing."""

    @pytest.fixture
    def auditor(self, team):
        given = team.admin.patch("/api/v1/users/burak", json={"is_auditor": True})
        assert given.status_code == 200, given.text
        return team["burak"]

    def test_reads_a_team_of_other_people_and_the_audit_log(self, auditor):
        params = {"project": "support"}
        assert auditor.get("/api/v1/me").json()["is_auditor"] is True
        assert auditor.get("/api/v1/agents", params=params).status_code == 200
        assert auditor.get("/api/v1/audit").status_code == 200

    def test_changes_nothing_there(self, auditor):
        made = auditor.post(
            "/api/v1/agents",
            params={"project": "support"},
            json={"slug": "x", "type": "chat"},
        )
        assert made.status_code == 403
        assert auditor.post("/api/v1/users", json={}).status_code in (403, 422)

    def test_the_right_goes_away_at_once(self, team, auditor):
        team.admin.patch("/api/v1/users/burak", json={"is_auditor": False})
        params = {"project": "support"}
        assert auditor.get("/api/v1/agents", params=params).status_code == 404
        assert auditor.get("/api/v1/audit").status_code == 403


class TestWhomToAsk:
    def test_a_closed_project_names_its_lead(self, team):
        project = team["ali"].get("/api/v1/projects/support").json()
        assert (project["member"], project["ask"]) == (False, ["lena"])
        assert team["lena"].get("/api/v1/projects/support").json()["ask"] == []

    def test_a_user_without_a_team_sees_the_admins(self, team):
        body = {"username": "yeni", "password": "a-long-password-1"}
        team.admin.post("/api/v1/users", json=body)
        client = type(team.admin)(team.admin.app)
        StudioTestClient.sign_in(client, "yeni", body["password"])
        assert client.get("/api/v1/me").json()["admins"] == ["admin"]
        assert team["can"].get("/api/v1/me").json()["admins"] == []


class TestNewVersion:
    @staticmethod
    def save(gates, **extra):
        spec = {
            "model": "good",
            "prompt": {"name": "p", "template": "Ticket: {text}"},
            **extra,
        }
        return gates.admin.post(f"{AGENT}/versions", json=spec)

    @pytest.mark.parametrize(
        ("extra", "message"),
        [
            ({"model": "gone"}, "the gateway has no model 'gone'"),
            ({"tools": [{"name": "search"}]}, "cannot call tools yet"),
            ({"params": {"temprature": 1}}, "has no effect here"),
            ({"params": {"temperature": 9}}, "from 0.0 to 2.0"),
            ({"prompt": {"name": "p", "template": "Answer."}}, ""),
        ],
    )
    def test_what_can_only_fail_is_refused(self, gates, extra, message):
        gates.studio.gates.resolver.gateway.served = ["good"]
        refused = self.save(gates, **extra)
        assert refused.status_code == 422
        assert message in refused.json()["error"]["message"]

    def test_a_save_on_an_older_version_does_not_hide_the_newer_one(self, gates):
        assert self.save(gates, known_version=0).status_code == 201
        params = {"temperature": 0.5}
        late = self.save(gates, params=params, known_version=0)
        assert late.status_code == 409
        assert self.save(gates, params=params, known_version=1).status_code == 201


class TestGoingLive:
    """Only a PASS for the questions and the live version of today counts."""

    @staticmethod
    def stage(gates, number: int, stage: str):
        lead = gates.users["lead"]
        url = f"{AGENT}/versions/{number}/stage"
        return lead.post(url, json={"stage": stage})

    def test_new_questions_need_a_new_gate(self, gates, tmp_path):
        number = gates.version("good")
        assert gates.gate(number)["verdict"] == "PASS"
        gates.models.truth["ticket #75"] = "refund"
        gates.add_question(tmp_path, "ticket #75", "refund")
        self.stage(gates, number, "candidate")
        refused = self.stage(gates, number, "production")
        assert refused.status_code == 403
        assert "changed after the last result" in refused.text
        assert gates.gate(number)["verdict"] == "PASS"
        assert self.stage(gates, number, "production").status_code == 200

    def test_a_gate_without_the_live_version_is_not_enough(self, gates):
        first = gates.version("good")
        gates.gate(first)
        assert gates.promote(first) == 200
        second = gates.version("other")
        gates.gate(second, baseline=None)
        self.stage(gates, second, "candidate")
        refused = self.stage(gates, second, "production")
        assert refused.status_code == 403
        assert "no gate compares it with the live version v1" in refused.text

    def test_the_last_result_decides(self, gates):
        number = gates.version("good")
        gates.gate(number)
        gates.models.truth = dict.fromkeys(gates.models.truth, "nothing")
        assert gates.gate(number, force=True)["verdict"] == "FAIL"
        self.stage(gates, number, "candidate")
        assert "is FAIL" in self.stage(gates, number, "production").text


class TestQuestionsOfAGate:
    @staticmethod
    def use(gates, rows: list[str]):
        made = gates.admin.post(
            "/api/v1/assets",
            params={"project": "support"},
            data={"kind": "dataset", "name": "mine"},
            files={"file": ("mine.jsonl", "\n".join(rows).encode())},
        )
        assert made.status_code == 201, made.text
        body = {"suite": "tickets", "dataset": "mine"}
        return gates.users["lead"].put(SETTINGS, json=body)

    def test_too_few_questions_are_refused_before_a_call(self, gates):
        row = '{"text": "ticket #%d", "label": "refund"}'
        saved = self.use(gates, [row % number for number in range(8)])
        assert (saved.json()["dataset_samples"], saved.json()["min_rows"]) == (8, 73)
        url = f"{AGENT}/versions/{gates.version('good')}/gates"
        refused = gates.admin.post(url, json={})
        assert refused.status_code == 422
        assert "has 8 different questions and this gate needs 73" in refused.text
        assert gates.models.calls == 0

    def test_two_answers_for_one_question_are_refused(self, gates):
        row = '{"text": "ticket #%d", "label": "refund"}'
        rows = [row % number for number in range(75)]
        refused = self.use(gates, [*rows, '{"text": "ticket #0", "label": "no"}'])
        assert refused.status_code == 422
        assert "ask the same and expect different answers" in refused.text


class TestNotesAndFiles:
    @pytest.mark.parametrize("target", ["nope", "triage@v9", "triage@vx"])
    def test_a_note_needs_a_thing(self, gates, target):
        note = {"target_kind": "version", "target": target, "body": "look"}
        url, params = "/api/v1/notes", {"project": "support"}
        assert gates.admin.post(url, params=params, json=note).status_code == 404

    def test_a_csv_file_is_a_dataset(self, gates):
        made = gates.admin.post(
            "/api/v1/assets",
            params={"project": "support"},
            data={"kind": "dataset", "name": "sheet"},
            files={"file": ("s.csv", b'text,label\n"a, b",refund\n')},
        )
        assert made.status_code == 201, made.text
        rows = gates.admin.get(f"/api/v1/assets/{made.json()['id']}/versions/1/rows")
        assert rows.json()["rows"] == [{"text": "a, b", "label": "refund"}]
