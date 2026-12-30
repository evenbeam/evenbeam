"""Rules that need no server: each one closes a finding of the v1.1 audit."""

import asyncio
import json
from pathlib import Path

import httpx
import pytest
from sqlalchemy.exc import DataError, IntegrityError, OperationalError

from evenbeam.assets.checks import UploadRules
from evenbeam.assets.models import AssetKind
from evenbeam.auth.throttle import LoginThrottle
from evenbeam.client.errors import NotAskedError
from evenbeam.client.models import ChatReply
from evenbeam.client.patient import PatientChat
from evenbeam.database_errors import DatabaseErrors
from evenbeam.engine import Workflow
from evenbeam.errors import ConflictError, InvalidInputError, TooManyAttemptsError
from evenbeam.gates.models import Suite
from evenbeam.gates.questions import QuestionCheck
from evenbeam.gates.suites import SuiteStore
from evenbeam.imports.personal_data import PersonalData
from evenbeam.messages.texts import MessageTexts
from evenbeam.prompt_text import PromptText
from evenbeam.runs.model_names import ModelNames
from evenbeam.save_order import SaveOrder

ROOT = Path(__file__).resolve().parent.parent


class TestDatabaseErrors:
    def test_two_saves_at_the_same_moment_are_a_conflict(self):
        error = IntegrityError("insert", {}, Exception("duplicate"))
        assert DatabaseErrors.answer(error).status == 409

    def test_a_value_that_does_not_fit_is_the_callers_error(self):
        error = DataError("select", {}, Exception("out of range"))
        assert DatabaseErrors.answer(error).status == 422

    def test_a_lost_connection_asks_to_try_again(self):
        class InterfaceError(Exception):
            pass

        answer = DatabaseErrors.answer(OperationalError("s", {}, InterfaceError()))
        assert answer.status == 503
        assert answer.headers["Retry-After"] == "3"


class TestSaveOrder:
    def test_a_newer_version_of_somebody_else_is_not_hidden(self):
        with pytest.raises(ConflictError, match="version 4 while you worked"):
            SaveOrder.check(latest=4, known=3)

    @pytest.mark.parametrize("known", [None, 4, 5])
    def test_other_saves_go_on(self, known):
        SaveOrder.check(latest=4, known=known)


class TestLoginThrottle:
    def test_one_name_does_not_close_the_office(self):
        throttle = LoginThrottle(max_failures=3)
        for _ in range(3):
            throttle.failed("10.0.0.1", "ece")
        with pytest.raises(TooManyAttemptsError):
            throttle.check("10.0.0.1", "ece")
        throttle.check("10.0.0.1", "deniz")

    def test_many_names_from_one_address_stop(self):
        throttle = LoginThrottle(max_failures=1)
        for number in range(throttle.WIDE):
            throttle.failed("10.0.0.1", f"user{number}")
        with pytest.raises(TooManyAttemptsError):
            throttle.check("10.0.0.1", "deniz")

    def test_a_new_password_forgets_every_failure_of_the_name(self):
        throttle = LoginThrottle(max_failures=1)
        throttle.failed("10.0.0.1", "ece")
        throttle.forget("Ece")
        throttle.check("10.0.0.1", "ece")


class TestPersonalData:
    @pytest.mark.parametrize(
        ("text", "kind"),
        [
            ("write to ece@example.com", "e-mail"),
            ("TR33 0006 1005 1978 6457 8413 26", "IBAN"),
            ("my number is 10000000146", "identity number"),
            ("card 4111 1111 1111 1111", "card number"),
            ("call 0532 000 00 00", "phone number"),
            ("gsk_abcdefghijklmnop1234", "secret key"),
        ],
    )
    def test_common_forms(self, text, kind):
        assert PersonalData.kinds(text) == {kind}

    @pytest.mark.parametrize(
        "text", ["order 88213", "it costs 1,250.00", "2026-12-29 10:20", "v1.2.3"]
    )
    def test_ordinary_numbers_are_not_reported(self, text):
        assert PersonalData.kinds(text) == set()

    def test_counts_the_texts(self):
        assert PersonalData.count(["a@b.co and c@d.co", "none", "e@f.co"]) == {
            "e-mail": 2
        }


class TestUploads:
    rules = UploadRules()

    def rows(self, content: bytes, name: str = "q.csv") -> list[dict]:
        checked = self.rules.check(AssetKind.DATASET, name, content)
        return [json.loads(line) for line in checked.content.splitlines()]

    @pytest.mark.parametrize("mark", [",", ";", "\t"])
    def test_a_csv_becomes_rows(self, mark):
        content = f"question{mark}expected\nIzmir?{mark}yes\n".encode()
        assert self.rows(content) == [{"question": "Izmir?", "expected": "yes"}]

    def test_a_quoted_cell_keeps_its_comma_and_line(self):
        content = b'question,expected\n"one, two\nthree",yes\n'
        assert self.rows(content)[0]["question"] == "one, two\nthree"

    def test_the_mark_of_windows_is_not_a_part_of_the_name(self):
        assert list(self.rows(b"\xef\xbb\xbfquestion,expected\na,b\n")[0]) == [
            "question",
            "expected",
        ]
        content = b'\xef\xbb\xbf{"question": "a"}\n'
        checked = self.rules.check(AssetKind.DATASET, "q.jsonl", content)
        assert checked.fields == ["question"]

    @pytest.mark.parametrize(
        "content", [b"a,a\n1,2\n", b"a,\n1,2\n", b"a,b\n1\n", b"a,b\n1,2,3\n"]
    )
    def test_a_broken_table_is_refused(self, content):
        with pytest.raises(InvalidInputError):
            self.rows(content)

    def test_half_a_pdf_is_refused(self):
        with pytest.raises(InvalidInputError, match="its end is missing"):
            self.rules.check(AssetKind.CORPUS, "a.pdf", b"%PDF-1.7\nhalf")

    def test_two_rows_with_one_id_are_refused(self):
        with pytest.raises(InvalidInputError, match="rows 1 and 2 have the same id"):
            self.rows(b"id,question\n7,a\n7,b\n")


class TestQuestions:
    suite = Suite.model_validate(
        {
            "name": "chat",
            "dataset": {"path": "x", "expected_field": "expected", "fields": ["q"]},
            "scorer": {"name": "exact"},
            "checks": {"match": {"min_ci_lower": 0.7}},
        }
    )

    def check(self, *rows: tuple[str, str]) -> QuestionCheck:
        return QuestionCheck(self.suite, [{"q": q, "expected": e} for q, e in rows])

    def test_a_copy_is_not_a_second_question(self):
        assert self.check(*[("a", "yes")] * 40).samples() == 1

    def test_says_how_many_are_missing(self):
        least = self.suite.least_samples()
        few = self.check(*[(str(n), "yes") for n in range(least - 2)])
        assert few.too_few().endswith("Add 2 more")
        assert self.check(*[(str(n), "yes") for n in range(least)]).too_few() is None

    def test_one_question_with_two_answers(self):
        problem = self.check(("a", "yes"), ("b", "no"), ("a", "no")).wrong()
        assert problem.startswith("rows 1 and 3 ask the same")

    def test_an_empty_answer(self):
        assert (
            self.check(("a", " ")).wrong() == "row 1 has no expected answer (expected)"
        )

    def test_a_field_of_some_rows_only(self):
        rows = [{"q": "a", "expected": "x", "note": "n"}, {"q": "b", "expected": "y"}]
        assert QuestionCheck(self.suite, rows).uneven() == [
            "only 1 of 2 rows have the field note"
        ]


class TestLinesAndCalls:
    """A review gate counts marked lines for its rates and calls for its time."""

    @staticmethod
    def check(rows: int) -> QuestionCheck:
        suites = SuiteStore(ROOT / "suites", ROOT / "datasets")
        marked = [{"code": f"a = {n}", "security_lines": "1,2,3"} for n in range(rows)]
        return QuestionCheck(suites.load("code"), marked)

    def test_many_lines_in_few_pieces_are_not_enough(self):
        assert self.check(50).samples() == 150
        assert "50 pieces of code and this gate needs 59" in self.check(50).too_few()
        assert self.check(59).too_few() is None

    @pytest.mark.parametrize("name", ["chat", "code", "extraction", "rag"])
    def test_the_samples_are_enough_for_their_gate(self, name):
        suites = SuiteStore(ROOT / "suites", ROOT / "datasets")
        suite = suites.load(name)
        lines = (ROOT / "datasets" / suite.dataset.path).read_text().splitlines()
        check = QuestionCheck(suite, [json.loads(line) for line in lines])
        assert (check.too_few(), check.wrong()) == (None, None)


class TestPromptText:
    def test_a_json_example_stays(self):
        text = PromptText('{question} Answer like {"label": "yes"}')
        assert text.fields() == ["question"]
        assert text.fill({"question": "Q"}) == 'Q Answer like {"label": "yes"}'

    def test_a_value_with_braces_is_not_a_field(self):
        assert PromptText("{a}{b}").fill({"a": "{b}", "b": "2"}) == "{b}2"

    def test_double_braces_are_text(self):
        assert PromptText("{{question}}").fill({}) == "{question}"

    @pytest.mark.parametrize("template", ["", "  ", "Answer the question."])
    def test_a_prompt_that_asks_nothing(self, template):
        assert PromptText(template).problem()


class ScriptedChat:
    """Each call takes the next answer: a reply or an error."""

    def __init__(self, *answers) -> None:
        self.answers = list(answers)
        self.calls = 0

    async def chat(self, *_) -> ChatReply:
        self.calls += 1
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


class TestPatientChat:
    @staticmethod
    def refusal(status: int, **headers: str) -> httpx.HTTPStatusError:
        request = httpx.Request("POST", "http://gateway")
        response = httpx.Response(
            status,
            headers=headers,
            json={"error": {"message": "daily quota used"}},
            request=request,
        )
        return httpx.HTTPStatusError("refused", request=request, response=response)

    @staticmethod
    def ask(client: PatientChat) -> ChatReply:
        return asyncio.run(client.chat("m", [], 0.0, 10))

    @pytest.fixture(autouse=True)
    def no_wait(self, monkeypatch):
        monkeypatch.setattr(PatientChat, "FIRST_WAIT_S", 0.0)

    def test_a_busy_provider_is_asked_again(self):
        reply = ChatReply.model_construct(output="yes")
        script = ScriptedChat(self.refusal(503), httpx.ConnectError("x"), reply)
        assert self.ask(PatientChat(script)).output == "yes"
        assert script.calls == 3

    def test_a_quota_of_a_day_stops_every_later_call(self):
        script = ScriptedChat(self.refusal(429, **{"Retry-After": "40000"}))
        client = PatientChat(script)
        for _ in range(2):
            with pytest.raises(NotAskedError, match="daily quota used"):
                self.ask(client)
        assert script.calls == 1

    def test_a_slow_model_is_a_bad_answer(self):
        script = ScriptedChat(httpx.ReadTimeout("slow"))
        with pytest.raises(httpx.ReadTimeout):
            self.ask(PatientChat(script))

    def test_a_question_that_is_too_long_is_a_bad_answer(self):
        with pytest.raises(httpx.HTTPStatusError):
            self.ask(PatientChat(ScriptedChat(self.refusal(400))))


class TestModelNames:
    def test_finds_models_at_any_depth(self):
        workflow = Workflow.model_validate(
            {
                "name": "w",
                "nodes": [
                    {"id": "a", "type": "model_ref", "config": {"alias": "one"}},
                    {"id": "b", "type": "x", "config": {"judge_model": "two"}},
                    {
                        "id": "c",
                        "type": "x",
                        "config": {"grid": [{"models": ["three"]}]},
                    },
                ],
                "edges": [],
            }
        )
        assert ModelNames.of_workflow(workflow) == {"one", "two", "three"}


class TestMessageTexts:
    def test_turkish_and_english(self):
        text = "{ref} is live and its nightly gate says {verdict}."
        values = {"ref": "a@v1", "verdict": "FAIL"}
        assert MessageTexts("en").say(text, **values).startswith("a@v1 is live")
        assert MessageTexts("tr").say(text, **values).startswith("a@v1 canlıda")

    def test_every_translation_keeps_its_values(self):
        for english, turkish in MessageTexts.TURKISH.items():
            fields = {part.split("}")[0] for part in english.split("{")[1:]}
            assert all(f"{{{name}}}" in turkish for name in fields), english
