"""An agent with more than one step: rules, gate, try and live address."""

import asyncio
import json
from typing import Any

import pytest
from gate_setup import AGENT, GateStudio
from sqlalchemy import update

from evenbeam.agents import VersionSpec
from evenbeam.agents.spec_rules import SpecRules
from evenbeam.client.errors import LabCallError, NotAskedError
from evenbeam.client.models import ChatReply
from evenbeam.db.tables import AgentVersionRow, GateRunRow
from evenbeam.errors import InvalidInputError
from evenbeam.flow import AgentFlow, FlowRules, FlowRunner, StepResult
from evenbeam.gates.steps import StepReport
from evenbeam.nodes.payloads import Prediction, Predictions, Scores

SEARCH = {"kind": "search", "name": "search", "corpus_ref": "rules"}
SHORT = {
    "kind": "model",
    "name": "short",
    "model": "small",
    "template": "{question} {search}",
}
ANSWER = {"kind": "model", "name": "reply", "model": "big", "template": "{short}"}

COPY = {"kind": "model", "name": "copy", "model": "copy", "template": "{text}"}
TWO_STEPS = {
    "model": "good",
    "prompt": {"name": "label", "template": "Ticket: {copy}"},
    "steps": [COPY],
}
LIVE = "/api/v1/live/support/triage"
TRY = "/api/v1/projects/support/try-flow"


@pytest.fixture
def gates(tmp_path):
    with GateStudio.open(tmp_path) as setup:
        yield setup


class Steps:
    @staticmethod
    def flow(*steps: dict[str, Any]) -> AgentFlow:
        return AgentFlow.model_validate({"steps": list(steps)})

    @staticmethod
    def corpus(gates: GateStudio, text: str, version_of: int | None = None) -> int:
        """Upload the corpus "rules", or a new version of it."""
        files = {"file": ("rules.txt", text.encode())}
        if version_of is None:
            saved = gates.admin.post(
                "/api/v1/assets",
                params={"project": "support"},
                data={"kind": "corpus", "name": "rules"},
                files=files,
            )
        else:
            saved = gates.admin.post(
                f"/api/v1/assets/{version_of}/versions", files=files
            )
        assert saved.status_code == 201, saved.text
        return saved.json()["id"]

    @staticmethod
    def version(gates: GateStudio, spec: dict[str, Any]) -> int:
        saved = gates.admin.post(AGENT + "/versions", json=spec)
        assert saved.status_code == 201, saved.text
        return saved.json()["number"]


class EchoModel:
    def __init__(self, broken: str | None = None) -> None:
        self.asked: list[tuple[str, str]] = []
        self._broken = broken

    async def chat(self, model, messages, temperature, max_tokens) -> ChatReply:
        self.asked.append((model, messages[-1].content))
        if model == self._broken:
            raise ValueError("no answer")
        return ChatReply(
            output=f"<{messages[-1].content}>",
            latency_s=0.5,
            ttft_s=0.1,
            prompt_tokens=3,
            completion_tokens=2,
        )


class TwoPieces:
    async def find(self, step, query) -> list[str]:
        return ["14 days", "with receipt"]


class NoSearch:
    async def find(self, step, query) -> list[str]:
        raise LabCallError("rag", "/retrieve", "HTTP 500")


class TestRules:
    def test_a_flow_from_question_to_answer_has_no_problem(self):
        flow = Steps.flow(SEARCH, SHORT, ANSWER)

        assert FlowRules.problem(flow) is None
        assert flow.inputs() == ["question"]
        assert flow.models() == ["small", "big"]

    @pytest.mark.parametrize(
        ("steps", "problem"),
        [
            ([SHORT, SEARCH, ANSWER], "comes after it"),
            ([SEARCH, SEARCH, ANSWER], "two steps have the name"),
            ([SHORT | {"template": "{question}"}, SEARCH], "must be a model"),
            ([SEARCH, ANSWER | {"template": "{question}"}], "has no effect"),
            ([ANSWER | {"template": "Hello"}], "no step uses a field"),
            ([ANSWER | {"template": "{expected_source}"}], "is for the gate"),
        ],
    )
    def test_a_mistake_is_named(self, steps, problem):
        assert problem in FlowRules.problem(Steps.flow(*steps))

    def test_the_answer_can_have_the_name_of_a_field(self):
        spec = VersionSpec.model_validate(
            {"model": "m", "prompt": {"name": "question", "template": "{question}"}}
        )

        assert FlowRules.problem(spec.flow()) is None


class TestSpec:
    def test_corpus_of_an_older_version_is_a_search_step(self):
        spec = VersionSpec.model_validate(
            {
                "model": "m",
                "prompt": {"name": "a", "template": "{context} {question}"},
                "corpus_ref": "rules",
                "rag": {"chunk_size": 200, "chunk_overlap": 10, "top_k": 3},
            }
        )
        [search, answer] = spec.flow().steps

        assert (search.name, search.chunk_size, search.top_k) == ("context", 200, 3)
        assert answer.model == "m"

    def test_documents_without_use_are_refused(self):
        spec = VersionSpec.model_validate(
            {
                "model": "m",
                "prompt": {"name": "a", "template": "{question}"},
                "corpus_ref": "rules",
            }
        )

        with pytest.raises(InvalidInputError, match="does not use the documents"):
            SpecRules.check(spec, None, "rag")

    def test_the_model_of_every_step_must_exist(self):
        spec = VersionSpec.model_validate(TWO_STEPS)

        with pytest.raises(InvalidInputError, match="no model 'copy'"):
            SpecRules.check(spec, {"good"}, "chat")

    def test_steps_change_the_hash(self):
        plain = {key: value for key, value in TWO_STEPS.items() if key != "steps"}

        hashes = {
            VersionSpec.model_validate(spec).content_hash()
            for spec in (TWO_STEPS, plain, plain | {"steps": []})
        }
        assert len(hashes) == 2


class TestRunner:
    def test_each_step_gets_the_outputs_before_it(self):
        models = EchoModel()
        runner = FlowRunner(models, TwoPieces())

        answer = asyncio.run(
            runner.answer(Steps.flow(SEARCH, SHORT, ANSWER), {"question": "Return?"})
        )

        assert models.asked == [
            ("small", "Return? 14 days\n\nwith receipt"),
            ("big", "<Return? 14 days\n\nwith receipt>"),
        ]
        assert answer.output == "<<Return? 14 days\n\nwith receipt>>"
        assert answer.latency_s == pytest.approx(1.0, abs=0.1)
        assert answer.ttft_s == pytest.approx(0.6, abs=0.1)
        assert (answer.calls, answer.tokens) == (2, 10)

    def test_a_failed_step_ends_the_question(self):
        models = EchoModel(broken="small")

        answer = asyncio.run(
            FlowRunner(models, TwoPieces()).answer(
                Steps.flow(SEARCH, SHORT, ANSWER), {"question": "Return?"}
            )
        )

        assert answer.output is None
        assert answer.error == "step 'short': ValueError: no answer"
        assert [step.name for step in answer.steps] == ["search", "short"]

    def test_a_search_that_does_not_answer_is_no_wrong_answer(self):
        with pytest.raises(NotAskedError):
            asyncio.run(
                FlowRunner(EchoModel(), NoSearch()).answer(
                    Steps.flow(SEARCH, SHORT, ANSWER), {"question": "Return?"}
                )
            )


class TestStepReport:
    @staticmethod
    def _row(number: int, found: bool | None) -> Prediction:
        return Prediction(
            item_id=str(number),
            rerun=0,
            output="x",
            expected="y",
            latency_s=1.1,
            steps=[
                StepResult(
                    name="search", kind="search", latency_s=0.1, source_found=found
                ),
                StepResult(name="reply", kind="model", latency_s=1.0),
            ],
        )

    def _report(self, found: list[bool | None]) -> list:
        rows = [self._row(number, value) for number, value in enumerate(found)]
        answers = Predictions(
            model="m", prompt="p", dataset_hash="h", reruns=1, rows=rows
        )
        passed = {str(number): number == 0 for number in range(len(rows))}
        return StepReport(
            answers, Scores(name="match", model="m", passed=passed)
        ).summaries()

    def test_wrong_answers_are_split_between_search_and_answer(self):
        [search, reply] = self._report([True, False, False, True])

        assert (search.wrong_answers, search.wrong_here) == (3, 2)
        assert (reply.wrong_answers, reply.wrong_here) == (3, 1)

    def test_without_the_document_of_a_question_nobody_can_tell(self):
        assert [step.wrong_here for step in self._report([None] * 4)] == [None, None]


class TestGate:
    def test_every_question_goes_through_all_steps(self, gates):
        gate = gates.gate(Steps.version(gates, TWO_STEPS))

        assert gate["verdict"] == "PASS"
        [copy, label] = gate["summary"]["steps"]
        assert (copy["name"], copy["model"], copy["n"]) == ("copy", "copy", 75)
        assert (label["errors"], label["wrong_answers"]) == (0, 0)
        # Both steps count in the time of an answer and in the daily limit.
        assert gate["summary"]["latency"]["p95"] == pytest.approx(0.5)
        quota = gates.admin.get("/api/v1/projects/support/quota").json()
        assert quota["requests_today"] == gates.models.calls == 150

    def test_a_missing_field_is_told_before_the_first_call(self, gates):
        spec = TWO_STEPS | {"steps": [COPY | {"template": "{text} {customer}"}]}
        number = Steps.version(gates, spec)

        refused = gates.admin.post(
            f"{AGENT}/versions/{number}/gates", json={"suite": "tickets"}
        )

        assert refused.status_code == 422
        assert "no field customer" in refused.json()["error"]["message"]
        assert gates.models.calls == 0

    def test_the_questions_need_only_what_the_agent_reads(self, gates):
        """The suite names the field "text"; this agent reads "message"."""
        rows = [{"message": f"ticket {n}", "label": "refund"} for n in range(75)]
        content = "".join(json.dumps(row) + "\n" for row in rows).encode()
        saved = gates.admin.post(
            "/api/v1/assets",
            params={"project": "support"},
            data={"kind": "dataset", "name": "own", "fields": ["message", "label"]},
            files={"file": ("own.jsonl", content)},
        )
        assert saved.status_code == 201, saved.text
        Steps.version(gates, TWO_STEPS | {"steps": [COPY | {"template": "{message}"}]})
        gates.settings(dataset="own")

        view = gates.admin.get(AGENT + "/gate-settings").json()

        assert view["required_fields"] == ["message", "label"]
        assert (view["dataset_samples"], view["dataset_warnings"]) == (75, [])

        # The next version reads another field: the page opens and says so.
        Steps.version(gates, TWO_STEPS)
        view = gates.admin.get(AGENT + "/gate-settings").json()
        assert "own@1 has no field text" in view["dataset_warnings"][0]

    def test_a_run_of_a_flow_becomes_a_version_again(self, gates):
        gate = gates.gate(Steps.version(gates, TWO_STEPS))

        draft = gates.admin.get(f"/api/v1/runs/{gate['run_id']}/version-spec").json()

        assert [step["name"] for step in draft["spec"]["steps"]] == ["copy"]
        assert draft["spec"]["prompt"]["name"] == "label"


class TestTry:
    def test_a_flow_that_nobody_saved_answers_with_every_step(self, gates):
        flow = VersionSpec.model_validate(TWO_STEPS).flow().model_dump()

        answer = gates.admin.post(
            TRY, json={"flow": flow, "fields": {"text": "ticket #1"}}
        )

        assert answer.status_code == 200, answer.text
        assert [step["name"] for step in answer.json()["steps"]] == ["copy", "label"]
        assert "refund" in answer.json()["output"]

    def test_a_viewer_cannot_try(self, gates):
        flow = VersionSpec.model_validate(TWO_STEPS).flow().model_dump()

        refused = gates.users["viewer"].post(
            TRY, json={"flow": flow, "fields": {"text": "ticket #1"}}
        )

        assert refused.status_code == 403

    def test_a_run_cannot_read_a_document_of_another_project(self, gates):
        flow = Steps.flow(SEARCH | {"corpus_ref": "a" * 64}, SHORT, ANSWER)
        node = {
            "id": "agent",
            "type": "agent_flow",
            "config": {"flow": flow.model_dump(mode="json")},
        }

        refused = gates.admin.post(
            "/api/v1/runs",
            json={"workflow": {"name": "x", "nodes": [node], "edges": []}},
        )

        assert refused.status_code == 422


class TestLive:
    def test_the_live_version_answers_and_is_counted(self, gates):
        number = Steps.version(gates, TWO_STEPS)
        gates.gate(number)
        assert gates.promote(number) == 200

        answer = gates.users["viewer"].post(LIVE, json={"text": "ticket #1"})
        use = gates.users["viewer"].get(LIVE + "/use").json()

        assert answer.status_code == 200, answer.text
        assert answer.json()["version"] == f"support/triage@v{number}"
        assert "refund" in answer.json()["answer"]
        assert (use["answers"], use["errors"]) == (1, 0)
        assert use["p95_s"] == pytest.approx(0.5)
        assert use["project_requests"] == gates.models.calls

    def test_without_a_live_version_it_says_so(self, gates):
        Steps.version(gates, TWO_STEPS)

        answer = gates.admin.post(LIVE, json={"text": "ticket #1"})

        assert answer.status_code == 409
        assert "no live version" in answer.json()["error"]["message"]

    def test_a_missing_field_is_named(self, gates):
        number = Steps.version(gates, TWO_STEPS)
        gates.gate(number)
        gates.promote(number)

        answer = gates.admin.post(LIVE, json={"question": "Hello"})

        assert answer.status_code == 422
        assert "'text'" in answer.json()["error"]["message"]

    def test_the_daily_limit_of_the_project_stops_it(self, gates):
        number = Steps.version(gates, TWO_STEPS)
        gates.gate(number)
        gates.promote(number)
        gates.admin.put(
            "/api/v1/admin/projects/support/quota", json={"requests_per_day": 1}
        )

        assert gates.admin.post(LIVE, json={"text": "ticket #1"}).status_code == 429

    def test_new_documents_answer_only_after_a_gate(self, gates):
        """The search gives the first line of the document, and the answer
        is a copy of it: so the answer shows which version was read."""
        spec = {
            "model": "copy",
            "prompt": {"name": "reply", "template": "{rules}"},
            "steps": [
                SEARCH | {"name": "rules", "corpus_ref": "rules", "query": "{text}"}
            ],
        }
        corpus = Steps.corpus(gates, "14 days")
        number = Steps.version(gates, spec)
        gates.gate(number)
        gates.admin.portal.call(self._make_live, gates.studio, number)
        before = gates.admin.post(LIVE, json={"text": "ticket #1"}).json()
        Steps.corpus(gates, "30 days", corpus)
        after = gates.admin.post(LIVE, json={"text": "ticket #1"}).json()

        assert before["answer"] == after["answer"] == "14 days"

    @staticmethod
    async def _make_live(studio, number: int) -> None:
        """A copy of a rule is no ticket label, so its gate cannot pass: the
        test sets the PASS and the stage itself."""
        async with studio.database.session() as session, session.begin():
            await session.execute(update(GateRunRow).values(verdict="PASS"))
            await session.execute(
                update(AgentVersionRow)
                .where(AgentVersionRow.number == number)
                .values(stage="production")
            )
