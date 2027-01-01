import httpx
from gate_setup import GateStudio

from evenbeam.client.lab_cost import LabCost
from evenbeam.client.labs import LabClient

MODELS = "/api/v1/admin/model-tokens"
MINE = "/api/v1/projects/support/model-tokens"
TRY = "/api/v1/projects/support/try"


class TestModelTokens:
    """The fake model reports 28 tokens for a call."""

    @staticmethod
    def report(gates) -> dict:
        answer = gates.admin.get(MODELS).json()
        return {one["model"]: one for one in answer["models"]}

    def model(self, gates) -> str:
        """One gate without a limit names the model and its use."""
        gate = gates.gate(gates.version("good"))
        assert gate["verdict"] == "PASS"
        return next(iter(self.report(gates)))

    def test_a_gate_counts_for_its_model_its_person_and_its_hour(self, tmp_path):
        with GateStudio.open(tmp_path) as gates:
            model = self.model(gates)
            report = gates.admin.get(MODELS).json()
            own = gates.admin.get(MINE).json()
        used = 28 * gates.models.calls
        assert [one["model"] for one in report["models"]] == [model]
        assert report["models"][0]["tokens_today"] == used > 0
        assert report["models"][0]["people"] == {"admin": used}
        assert sum(hour["tokens"] for hour in report["hours"]) == used
        assert own == [{"model": model, "tokens_today": used, "tokens_left": None}]

    def test_a_used_up_model_stops_and_another_does_not(self, tmp_path):
        for limit in (
            {"tokens_for_all": 100},
            {"tokens_per_person": 100},
            {"people": {"admin": 100}},
            {"projects": {"support": 100}},
        ):
            path = tmp_path / next(iter(limit))
            path.mkdir()
            with GateStudio.open(path) as gates:
                model = self.model(gates)
                asked = gates.models.calls
                changed = gates.admin.put(MODELS, json={"model": model, **limit})
                gate = gates.gate(1, force=True)
                left = gates.admin.get(MINE, params={"model": [model, "other"]}).json()
            assert changed.status_code == 200, changed.text
            assert gate["verdict"] == "ERROR", limit
            assert gates.models.calls == asked
            assert {x["model"]: x["tokens_left"] for x in left} == {
                model: 0,
                "other": None,
            }

    def test_a_person_with_more_goes_on(self, tmp_path):
        with GateStudio.open(tmp_path) as gates:
            model = self.model(gates)
            gates.admin.put(
                MODELS,
                json={
                    "model": model,
                    "tokens_per_person": 100,
                    "people": {"admin": 10_000_000},
                },
            )
            gate = gates.gate(1, force=True)
        assert gate["verdict"] == "PASS"

    def test_a_trial_goes_on_with_the_other_model_and_a_gate_does_not(self, tmp_path):
        with GateStudio.open(tmp_path) as gates:
            gates.studio.trials.chat_client = gates.models
            model = self.model(gates)
            body = {"model": model, "question": "ticket #1"}
            limit = {"model": model, "tokens_for_all": 0}
            gates.admin.put(MODELS, json=limit)
            refused = gates.admin.post(TRY, json=body)
            gates.admin.put(MODELS, json={**limit, "instead": "other"})
            answer = gates.admin.post(TRY, json=body)
            gate = gates.gate(1, force=True)
            report = self.report(gates)
        assert refused.status_code == 429
        assert model in refused.json()["error"]["message"]
        assert answer.status_code == 200, answer.text
        assert answer.json()["model"] == "other"
        assert report["other"]["tokens_today"] == 28
        assert gate["verdict"] == "ERROR"

    def test_bad_limits_and_other_roles_are_refused(self, tmp_path):
        with GateStudio.open(tmp_path) as gates:
            bad = [
                {"model": "m", "instead": "m"},
                {"model": "m", "people": {"nobody": 1}},
                {"model": "m", "projects": {"nothing": 1}},
                {"model": "m", "tokens_for_all": -1},
                {"model": "m", "people": {"admin": -1}},
            ]
            codes = [gates.admin.put(MODELS, json=one).status_code for one in bad]
            lead = gates.users["lead"]
            others = lead.get(MODELS), lead.put(MODELS, json={"model": "m"})
        assert codes == [422] * 5
        assert [answer.status_code for answer in others] == [403, 403]


class TestLabUse:
    COST = LabCost.of(
        "rag",
        "/benchmark",
        {"models": ["a", "b"], "judge_model": "j", "embedding_model": "e"},
    )

    @staticmethod
    def answer(**headers: str) -> httpx.Response:
        names = {"calls": LabClient.CALLS, "tokens": LabClient.TOKENS}
        names["models"] = LabClient.MODELS
        return httpx.Response(200, headers={names[k]: v for k, v in headers.items()})

    def test_the_models_of_a_request(self):
        assert self.COST.models == {"a", "b", "j"}
        assert set(self.COST.use.models) == {"a", "b", "j"}
        assert self.COST.use.tokens >= self.COST.tokens

    def test_the_lab_names_its_models(self):
        answer = self.answer(
            calls="3", tokens="30", models='{"a": [1, 10], "j": [2, 20]}'
        )
        use = LabClient.used(answer, self.COST)
        assert {m: each.tokens for m, each in use.models.items()} == {"a": 10, "j": 20}

    def test_a_lab_that_does_not_name_them(self):
        for models in ({}, {"models": "no json"}, {"models": "[1]"}):
            use = LabClient.used(
                self.answer(calls="3", tokens="30", **models), self.COST
            )
            assert (use.calls, use.tokens, len(use.models)) == (3, 30, 3)
