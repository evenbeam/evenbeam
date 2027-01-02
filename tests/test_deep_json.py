"""JSON that is nested very deep: a clean refusal, and the server stays up."""

import pytest
from studio_client import StudioTestClient
from team_world import Team

from evenbeam.json_depth import JsonDepth

DEEP = "[" * 100_000 + "]" * 100_000
# Python reads this one, but pydantic or the YAML writer can give up on it.
HALF = '{"a":' * 900 + "1" + "}" * 900
SUPPORT = {"project": "support"}


@pytest.fixture
def world(tmp_path):
    with StudioTestClient.admin(tmp_path, uploads_dir=str(tmp_path / "up")) as (
        admin,
        _,
    ):
        yield Team(admin)


class TestDeepJson:
    @pytest.mark.parametrize("deep", [DEEP, HALF], ids=["too deep", "deep"])
    @pytest.mark.parametrize(
        "path",
        ["/workflows", "/agents/bot/versions", "/notes", "/suites", "/me/confirm"],
    )
    def test_a_request(self, world: Team, path: str, deep: str) -> None:
        for body in (
            deep,
            (
                '{"name":"x","workflow":{"name":"x","nodes":[{"id":"a","type":"prompt",'
                f'"params":{{"x":{deep}}}}}]}},"kind":"chat","model":"m","params":{deep}}}'
            ),
        ):
            answer = world["lena"].post(
                f"/api/v1{path}",
                params=SUPPORT,
                content=body,
                headers={"Content-Type": "application/json"},
            )
            assert answer.status_code == 422, answer.text[:300]
            assert "too many levels" in answer.text
        assert world["lena"].get("/api/v1/me").status_code == 200

    @pytest.mark.parametrize("deep", [DEEP, HALF], ids=["too deep", "deep"])
    def test_an_import_and_a_dataset(self, world: Team, deep: str) -> None:
        for path, name, data in (
            ("/imports", "traces.json", {"format": "langfuse"}),
            ("/imports", "traces.jsonl", {"format": "jsonl"}),
            ("/imports", "otel.json", {"format": "otel"}),
            ("/assets", "rows.jsonl", {"kind": "dataset", "name": "d"}),
        ):
            answer = world["lena"].post(
                f"/api/v1{path}",
                params=SUPPORT,
                data=data,
                files={"file": (name, f'{{"input":"x","b":{deep}}}'.encode())},
            )
            assert answer.status_code == 422, answer.text[:300]
            assert "too many levels" in answer.text

    def test_brackets_in_a_text_do_not_count(self) -> None:
        text = '{"a": "' + "[" * 500 + '\\"{", "b": [' + "{}," * 500 + "{}]}"
        assert not JsonDepth.is_deep(text)
        assert JsonDepth.loads(text)["a"].endswith('"{')
