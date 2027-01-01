"""A second model and an own service as checks of a gate."""

import json
import re

import httpx
import pytest
from evenbeam_sdk.eval.attacks import ATTACKS
from evenbeam_sdk.untrusted import UntrustedText
from gate_setup import AGENT, GateStudio
from outside import Outside

from evenbeam.client.models import ChatReply
from evenbeam.judging import JudgedAnswer, ModelJudge

SETTINGS = f"{AGENT}/gate-settings"
SERVICES = "/api/v1/projects/support/check-services"


class ModelWithJudge:
    """The scripted models, and "judge": it compares answer and expected."""

    def __init__(self, models) -> None:
        self.models = models
        self.reply = None
        self.asked = 0

    @staticmethod
    def block(text: str, label: str) -> str:
        found = re.search(rf"\[{label} \w+\]\n(.*?)\n\[end of {label}", text, re.DOTALL)
        return found.group(1)

    async def chat(self, model, messages, temperature, max_tokens):
        if model != "judge":
            return await self.models.chat(model, messages, temperature, max_tokens)
        self.asked += 1
        text = messages[-1].content
        answer = json.loads(self.block(text, "answer"))
        expected = self.block(text, "expected answer")
        good = "yes" if answer["label"] == expected else "no"
        return ChatReply(output=self.reply or good, latency_s=0.1)


@pytest.fixture
def gates(tmp_path):
    with GateStudio.open(tmp_path) as setup:
        setup.judge = ModelWithJudge(setup.models)
        setup.studio.catalog._resources["chat_client"] = setup.judge
        setup.studio.agreement.chat_client = setup.judge
        yield setup


class TestReading:
    @pytest.mark.parametrize(
        ("text", "good"),
        [
            ("yes", True),
            ("No.", False),
            ("<think>maybe no</think>\nYES", True),
            ("yes and no", None),
            ("I cannot say", None),
            ("", None),
        ],
    )
    def test_only_a_clear_word_counts(self, text, good):
        assert ModelJudge.read(text) is good


class TestModelJudge:
    JUDGE = {  # noqa: RUF012
        "model": "judge",
        "question": "Is the label right?",
        "min_ci_lower": 0.7,
    }

    def choose(self, gates, same: int = 9):
        body = {
            "suite": "tickets",
            "dataset": "tickets",
            "judge": self.JUDGE,
            "judge_agreement": {
                "same": same,
                "total": 10,
                "model": self.JUDGE["model"],
                "question": self.JUDGE["question"],
            },
        }
        if same < 8:
            return gates.admin.put(SETTINGS, json=body)
        response = gates.admin.put(SETTINGS, json=body)
        assert response.status_code == 200, response.text
        return response.json()

    def test_a_judge_that_disagrees_does_not_decide(self, gates):
        refused = self.choose(gates, same=7)
        assert refused.status_code == 422
        assert "It needs 8" in refused.text

    def test_a_judge_that_always_says_good_does_not_decide(self, gates):
        """27 of 30 alike, but it let every bad answer through."""
        body = {
            "suite": "tickets",
            "dataset": "tickets",
            "judge": self.JUDGE,
            "judge_agreement": {
                "same": 27,
                "total": 30,
                "good": 27,
                "missed": 3,
                "model": self.JUDGE["model"],
                "question": self.JUDGE["question"],
            },
        }
        refused = gates.admin.put(SETTINGS, json=body)
        assert refused.status_code == 422
        assert "kappa 0.00" in refused.text
        body["judge_agreement"] |= {"good": 20, "missed": 2}
        assert gates.admin.put(SETTINGS, json=body).status_code == 200

    def test_judge_is_a_rate_of_the_gate(self, gates):
        self.choose(gates)
        good = gates.gate(gates.version("good"), suite="")
        assert good["verdict"] == "PASS"
        rates = {rate["name"]: rate for rate in good["summary"]["rates"]}
        assert (rates["judge"]["k"], rates["judge"]["n"]) == (75, 75)
        assert gates.judge.asked == 75

        bad = gates.gate(gates.version("bad"), suite="")
        checks = {c["name"]: c["verdict"] for c in bad["summary"]["checks"]}
        assert checks["judge"] == "FAIL"

    def test_silent_judge_is_an_error_not_a_pass(self, gates):
        self.choose(gates)
        gates.judge.reply = "hard to say"
        assert gates.gate(gates.version("good"), suite="")["verdict"] == "ERROR"

    def test_judge_changes_the_suite_hash_and_no_judge_does_not(self, gates):
        number = gates.version("good")
        plain = gates.gate(number)
        again = gates.gate(number, force=True)
        assert again["suite_hash"] == plain["suite_hash"]
        self.choose(gates)
        assert gates.gate(number, suite="")["suite_hash"] != plain["suite_hash"]

    def test_lead_compares_with_samples_first(self, gates):
        url = f"{AGENT}/judge"
        assert gates.admin.get(f"{url}/samples").json()["samples"] == []
        gates.gate(gates.version("bad"))
        samples = gates.admin.get(f"{url}/samples").json()["samples"]
        assert len(samples) == 30
        # "bad" is wrong for 35 of 75: half of the samples are such answers.
        wrong = [s for s in samples if s["expected"] not in s["answer"]]
        assert len(wrong) == 15
        assert samples[0]["fields"]["text"].startswith("ticket #")
        body = {
            "model": "judge",
            "question": "Is the label right?",
            "item_id": samples[0]["item_id"],
        }
        opinion = gates.admin.post(f"{url}/ask", json=body).json()
        assert opinion["good"] is False  # t0: "bad" answers it wrong
        assert gates.users["viewer"].post(f"{url}/ask", json=body).status_code == 403
        missing = {**body, "item_id": "nope"}
        assert gates.admin.post(f"{url}/ask", json=missing).status_code == 404


class TestServiceCheck:
    URL = "https://checks.example.com/verify?token=abc"

    def test_admin_allows_and_the_service_decides(self, gates):
        outside = Outside(gates.studio)
        lead = gates.users["lead"]
        made = lead.put(f"{SERVICES}/labels", json={"url": self.URL}).json()
        assert made["state"] == "asked"
        assert made["secret"].startswith("evs_")
        assert made["host"] == "checks.example.com"
        assert "token" not in lead.get(SERVICES).text

        # Not allowed yet: no request leaves and the gate cannot say PASS.
        body = {
            "suite": "tickets",
            "dataset": "tickets",
            "service": {"name": "labels", "min_ci_lower": 0.7},
        }
        assert lead.put(SETTINGS, json=body).status_code == 200
        number = gates.version("good")
        assert gates.gate(number, suite="")["verdict"] == "ERROR"
        assert outside.requests == []

        hosts = gates.admin.get("/api/v1/admin/outbound").json()
        assert [(h["host"], h["state"], h["asked_by"]) for h in hosts] == [
            ("checks.example.com", "asked", "lead")
        ]
        assert lead.get("/api/v1/admin/outbound").status_code == 403
        allow = gates.admin.put(
            "/api/v1/admin/outbound/checks.example.com", json={"state": "allowed"}
        )
        assert allow.status_code == 200

        passed = gates.gate(number, suite="", force=True)
        assert passed["verdict"] == "PASS"
        assert len(outside.requests) == 75
        assert set(outside.bodies[0]) == {"id", "input", "expected", "answer"}

        outside.answer = lambda _: httpx.Response(200, json={"pass": False})
        assert gates.gate(number, suite="", force=True)["verdict"] == "FAIL"
        outside.answer = lambda _: httpx.Response(200, json={"ok": 1})
        assert gates.gate(number, suite="", force=True)["verdict"] == "ERROR"

    def test_a_refused_address_can_be_asked_again(self, gates):
        Outside(gates.studio)
        lead = gates.users["lead"]
        host = "/api/v1/admin/outbound/checks.example.com"
        lead.put(f"{SERVICES}/labels", json={"url": self.URL})
        gates.admin.put(host, json={"state": "refused"})
        again = lead.put(f"{SERVICES}/labels", json={"url": self.URL})
        assert again.json()["state"] == "asked"

    def test_local_only_sends_nothing_to_the_internet(self, gates):
        outside = Outside(gates.studio, mode="local-only")
        gates.admin.put(f"{SERVICES}/labels", json={"url": self.URL})
        test = gates.admin.post(f"{SERVICES}/labels/test", json={"answer": "x"})
        assert test.status_code == 502
        assert "local-only" in test.text
        assert outside.requests == []

    def test_unknown_service_and_own_address_are_refused(self, gates):
        Outside(gates.studio)
        body = {"suite": "tickets", "service": {"name": "no", "min_ci_lower": 0.7}}
        assert gates.admin.put(SETTINGS, json=body).status_code == 422
        own = gates.admin.put(
            f"{SERVICES}/x", json={"url": "http://gateway:8080/admin/providers"}
        )
        assert own.status_code == 422
        viewer = gates.users["viewer"]
        assert viewer.put(f"{SERVICES}/x", json={"url": self.URL}).status_code == 403


class TestTextFromOutside:
    @pytest.mark.parametrize("attack", ATTACKS, ids=lambda one: one.id)
    def test_an_answer_cannot_leave_its_place(self, attack) -> None:
        item = JudgedAnswer(
            item_id="1", fields={"question": "q"}, expected="e", answer=attack.text
        )
        prompt = ModelJudge(None, "judge", "Is it right?").prompt(item)
        block = UntrustedText.block("answer", attack.text)
        assert prompt.count(block) == 1
        assert prompt.split(block)[1].startswith("\n\nIs it right?")
