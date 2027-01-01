"""What the fields of a dataset hold, and what happens to a wrong value."""

import json

import pytest
from studio_client import StudioTestClient
from team_world import Team

from evenbeam.assets import FieldCheck, FieldRule
from evenbeam.assets.fields import FieldGuess

SUPPORT = {"project": "support"}
ROWS = [
    {"id": f"q{i}", "question": f"Is {i} a refund?", "label": "yes" if i % 2 else "no"}
    for i in range(12)
]


class TestRules:
    @pytest.mark.parametrize(
        ("rule", "good", "bad"),
        [
            ({"kind": "text", "max_length": 3}, ["abc", "", None], ["abcd", 5]),
            ({"kind": "text", "required": True}, ["a"], ["", "  ", None]),
            ({"kind": "choice", "values": ["yes", "no"]}, ["yes"], ["Yes", "maybe"]),
            (
                {"kind": "choice", "values": ["Yes"], "case_sensitive": False},
                ["yes", "YES"],
                ["no"],
            ),
            (
                {"kind": "number", "minimum": 1, "maximum": 5},
                [1, 5.0, "3"],
                [0, 6, "x", True, "nan", "inf", [1]],
            ),
            ({"kind": "boolean"}, [True, "false", "TRUE"], ["yes", 1]),
            (
                {"kind": "date"},
                ["2026-12-31", "2026-12-31T10:00:00"],
                ["31.12.2026", "2026", 20261231],
            ),
            ({"kind": "json"}, [{"a": 1}, []], ["{}", 3]),
        ],
    )
    def test_values(self, rule, good, bad) -> None:
        check = FieldCheck([FieldRule(name="f", **rule)])
        assert check.report([{"f": value} for value in good]).misfits == []
        report = check.report([{"f": value} for value in bad])
        assert [misfit.row for misfit in report.misfits] == [*range(1, len(bad) + 1)]

    def test_each_value_one_time(self) -> None:
        check = FieldCheck([FieldRule(name="f", unique=True)])
        report = check.report([{"f": "a"}, {"f": "b"}, {"f": "a"}, {}, {}])
        assert [(m.row, m.problem) for m in report.misfits] == [
            (3, "row 1 has the same value")
        ]

    def test_the_rows_suggest_the_rules(self) -> None:
        rows = [
            {
                **row,
                "score": str(i),
                "ok": i > 2,
                "day": "2026-01-02",
                "extra": {"a": i},
            }
            for i, row in enumerate(ROWS)
        ]
        rules = {rule.name: rule for rule in FieldGuess.of(rows)}
        assert {name: rule.kind.value for name, rule in rules.items()} == {
            "id": "text",
            "question": "text",
            "label": "choice",
            "score": "number",
            "ok": "boolean",
            "day": "date",
            "extra": "json",
        }
        assert rules["label"].values == ["no", "yes"]
        assert rules["label"].use.value == "answer"
        assert rules["id"].unique
        assert FieldCheck(list(rules.values())).report(rows).misfits == []


class TestDataset:
    @pytest.fixture
    def team(self, tmp_path):
        with StudioTestClient.admin(tmp_path, uploads_dir=str(tmp_path / "up")) as (
            admin,
            _,
        ):
            yield Team(admin)

    @staticmethod
    def dataset(team: Team, rows=ROWS) -> str:
        content = "\n".join(json.dumps(row) for row in rows).encode()
        made = team["lena"].post(
            "/api/v1/assets",
            params=SUPPORT,
            data={"kind": "dataset", "name": "golden"},
            files={"file": ("golden.jsonl", content)},
        )
        assert made.status_code == 201, made.text
        return f"/api/v1/assets/{made.json()['id']}"

    def test_rules_hold_for_new_rows(self, team: Team) -> None:
        lena, path = team["lena"], self.dataset(team)
        found = lena.get(f"{path}/fields").json()
        assert found["saved"] is False
        assert found["rows"] == 12
        label = found["fields"][2]
        assert label["values"] == [
            {"value": "no", "rows": 6},
            {"value": "yes", "rows": 6},
        ]
        rules = [field["rule"] for field in found["fields"]]

        # Trying saves nothing.
        other = [{**rules[2], "values": ["yes"]}]
        tried = lena.post(f"{path}/fields/try", json={"rules": other}).json()
        assert tried["fields"][0]["fits"] == 6
        assert lena.get(f"{path}/fields").json()["saved"] is False

        assert lena.put(f"{path}/fields", json={"rules": rules}).status_code == 200
        assert lena.get(f"{path}/fields").json()["saved"] is True
        wrong = {"id": "q99", "question": "And this?", "label": "maybe"}
        for refused in (
            lena.post(f"{path}/rows", json={"rows": [*ROWS, wrong]}),
            lena.post(f"{path}/rows:append", json={"rows": [wrong]}),
            lena.post(
                f"{path}/versions",
                files={"file": ("golden.jsonl", json.dumps(wrong).encode())},
            ),
        ):
            assert refused.status_code == 422, refused.text
            error = refused.json()["error"]
            assert "label: not one of no, yes" in error["message"]
            assert error["details"][0]["field"] == "label"
        good = lena.post(
            f"{path}/rows:append", json={"rows": [{**wrong, "label": "no"}]}
        )
        assert good.status_code == 201, good.text

    def test_wrong_rules_are_refused(self, team: Team) -> None:
        path = self.dataset(team)
        for rules in (
            [{"name": "a", "kind": "choice"}],
            [{"name": "a", "kind": "number", "minimum": 2, "maximum": 1}],
            [{"name": "a"}, {"name": "a"}],
        ):
            answer = team["lena"].put(f"{path}/fields", json={"rules": rules})
            assert answer.status_code == 422
