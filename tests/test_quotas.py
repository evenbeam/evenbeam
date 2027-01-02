from gate_setup import GateStudio
from node_fakes import FakeModelDirectory

QUOTA = "/api/v1/projects/support/quota"
SET = "/api/v1/admin/projects/support/quota"


class TestQuota:
    def test_a_run_counts_its_model_requests_and_tokens(self, tmp_path):
        with GateStudio.open(tmp_path) as gates:
            before = gates.users["viewer"].get(QUOTA).json()
            gates.gate(gates.version("good"))
            after = gates.users["viewer"].get(QUOTA).json()
        assert (before["requests_today"], before["tokens_today"]) == (0, 0)
        assert after["requests_today"] == gates.models.calls > 0
        # The fake model reports 20 + 8 tokens for each call.
        assert after["tokens_today"] == 28 * after["requests_today"]
        assert after["requests_per_day"] is None

    def test_a_project_over_its_limit_gets_429_and_an_audit_entry(self, tmp_path):
        with GateStudio.open(tmp_path) as gates:
            number = gates.version("good")
            gates.gate(number)
            response = gates.admin.put(SET, json={"requests_per_day": 1})
            refused = gates.admin.post(
                f"/api/v1/teams/support/agents/triage/versions/{number}/gates",
                json={"suite": "tickets", "force": True},
            )
            audit = gates.admin.get("/api/v1/audit?action=quota.exceeded").json()
        assert response.status_code == 200
        assert response.json()["requests_per_day"] == 1
        assert refused.status_code == 429
        assert refused.json()["error"]["code"] == "quota_exceeded"
        assert any(entry["action"] == "quota.exceeded" for entry in audit)

    def test_no_limit_after_the_limit_is_removed(self, tmp_path):
        with GateStudio.open(tmp_path) as gates:
            number = gates.version("good")
            gates.admin.put(SET, json={"requests_per_day": 0})
            gates.admin.put(SET, json={"requests_per_day": None})
            gate = gates.gate(number)
        assert gate["verdict"] == "PASS"

    def test_only_an_admin_sets_a_limit(self, tmp_path):
        with GateStudio.open(tmp_path) as gates:
            refused = gates.users["lead"].put(SET, json={"tokens_per_day": 10})
        assert refused.status_code == 403


class TestTheLastTokens:
    """The fake model reports 28 tokens for a call, and a call can need up to
    512 and its question."""

    PEOPLE = "/api/v1/admin/person-tokens"

    def start(self, gates) -> dict:
        number = gates.version("good")
        return gates.gate(number)

    def test_a_gate_stops_before_the_project_goes_over_its_limit(self, tmp_path):
        with GateStudio.open(tmp_path) as gates:
            gates.admin.put(SET, json={"tokens_per_day": 1000})
            gate = self.start(gates)
            quota = gates.admin.get(QUOTA).json()
        assert gate["verdict"] == "ERROR"
        assert 0 < gates.models.calls < 75
        assert quota["tokens_today"] == 28 * gates.models.calls <= 1000

    def test_no_call_goes_out_without_room(self, tmp_path):
        with GateStudio.open(tmp_path) as gates:
            gates.admin.put(SET, json={"tokens_per_day": 100})
            self.start(gates)
            quota = gates.admin.get(QUOTA).json()
        assert gates.models.calls == quota["tokens_today"] == 0

    def test_a_person_has_their_own_limit_in_every_project(self, tmp_path):
        with GateStudio.open(tmp_path) as gates:
            gates.admin.put(self.PEOPLE, json={"tokens_per_day": 1000})
            self.start(gates)
            mine = gates.admin.get(QUOTA).json()["person"]
            other = gates.users["lead"].get(QUOTA).json()["person"]
            raised = gates.admin.put(
                f"{self.PEOPLE}/admin", json={"tokens_per_day": 1_000_000}
            ).json()
            gate = gates.gate(1, force=True)
        assert mine["tokens_per_day"] == 1000
        assert 0 < mine["tokens_today"] <= 1000
        assert other == {"tokens_per_day": 1000, "tokens_today": 0}
        admin = next(p for p in raised["people"] if p["username"] == "admin")
        assert (admin["own"], raised["tokens_per_day"]) == (1_000_000, 1000)
        days = [day["tokens"] for day in raised["days"]]
        assert days == [0] * 6 + [mine["tokens_today"]]
        assert gate["verdict"] == "PASS"

    def test_only_an_admin_sees_and_sets_them(self, tmp_path):
        with GateStudio.open(tmp_path) as gates:
            lead = gates.users["lead"]
            assert lead.get(self.PEOPLE).status_code == 403
            body = {"tokens_per_day": 5}
            assert lead.put(self.PEOPLE, json=body).status_code == 403
            assert lead.put(f"{self.PEOPLE}/lead", json=body).status_code == 403


class TestEstimate:
    URL = "/api/v1/estimates?project=support"

    def test_a_sleeping_model_is_named(self, tmp_path):
        with GateStudio.open(tmp_path) as gates:
            directory = FakeModelDirectory()
            gates.studio.estimates.gateway = directory
            work = {"questions": [{"model": m} for m in ("good", "fast", "cloud")]}
            asleep = []
            for loaded in (None, set(), {"good"}, {"good:latest"}):
                directory.loaded = loaded
                answer = gates.admin.post(self.URL, json=work).json()
                found = {one["model"]: one["asleep"] for one in answer["models"]}
                asleep.append([found[m] for m in ("good", "fast", "cloud")])
        assert asleep == [
            [None, None, None],
            [True, True, None],  # "fast" is an alias of "good"
            [False, False, None],
            [False, False, None],
        ]

    def test_a_gate_tells_its_calls_before_it_starts(self, tmp_path):
        with GateStudio.open(tmp_path) as gates:
            number = gates.version("good")
            work = {"gate": {"agent": "triage", "version": number}}
            gates.admin.put(SET, json={"tokens_per_day": 9000})
            before = gates.admin.post(self.URL, json=work).json()
            asked = gates.models.calls
            gates.admin.put(SET, json={"tokens_per_day": None})
            gates.gate(number)
            after = gates.admin.post(self.URL, json=work).json()
        assert asked == 0
        assert before["calls"] == after["calls"] == 75
        assert before["tokens_left"] == 9000
        assert before["tokens"] < before["most_tokens"]
        # Now the studio knows that this model answers with 8 tokens.
        assert after["models"][0]["completion_tokens"] == 75 * 8
        assert after["tokens_left"] is None

    def test_another_model_and_the_rest_of_a_run(self, tmp_path):
        with GateStudio.open(tmp_path) as gates:
            number = gates.version("good")
            work = {"gate": {"agent": "triage", "version": number, "model": "b"}}
            other = gates.admin.post(self.URL, json=work).json()
            run_id = gates.gate(number)["run_id"]
            rest = gates.admin.post(self.URL, json={"rest_of": run_id}).json()
        assert "b" in [model["model"] for model in other["models"]]
        # No answers wait for a later run, so all of them are missing.
        assert rest["calls"] == 75

    def test_questions_and_labs(self, tmp_path):
        with GateStudio.open(tmp_path) as gates:
            asked = gates.admin.post(
                self.URL,
                json={"questions": [{"model": "a", "text": "x" * 300, "times": 5}]},
            ).json()
            lab = {
                "lab": "rag",
                "path": "/benchmark",
                "body": {
                    "chunk_sizes": [200, 400],
                    "chunk_overlaps": [20],
                    "models": ["a", "b"],
                    "test_queries": ["q1", "q2"],
                    "judge_model": "j",
                },
            }
            bench = gates.admin.post(self.URL, json={"lab": lab}).json()
            none = gates.admin.post(self.URL, json={})
        assert (asked["calls"], asked["cost"]) == (5, None)
        assert (bench["calls"], bench["most_tokens"]) == (16, None)
        assert none.status_code == 422
