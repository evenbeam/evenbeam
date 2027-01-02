"""Can a gate say something with these questions?"""

import json
from typing import Any

from .models import Suite
from .suites import SuiteStore


class QuestionCheck:
    """Reads the rows as a gate reads them: the fields that the suite needs."""

    def __init__(self, suite: Suite, rows: list[dict[str, Any]]) -> None:
        self._suite = suite
        self._rows = rows
        self._names = SuiteStore.required_fields(suite)
        self._expected = suite.dataset.expected_field

    def samples(self) -> int:
        """The different questions: a gate counts a copy only once. A review
        gate counts the lines with an issue."""
        if self._suite.review:
            marks = [str(row.get(self._expected) or "") for row in self._rows]
            return sum(1 for mark in marks for part in mark.split(",") if part.strip())
        return len({self._text(row, self._names) for row in self._rows})

    def too_few(self) -> str | None:
        """Why no answers could give a PASS, however good they are."""
        if not self._suite.review:
            return self._missing(
                self.samples(), self._suite.least_samples(), "different questions"
            )
        return self._missing(
            self.samples(), self._suite.least_samples(), "marked lines"
        ) or self._missing(
            len(self._rows), self._suite.least_questions(), "pieces of code"
        )

    @staticmethod
    def _missing(found: int, needed: int, kind: str) -> str | None:
        if found >= needed:
            return None
        return (
            f"the dataset has {found} {kind} and this gate needs {needed}. With"
            f" fewer, even perfect answers prove nothing. Add {needed - found} more"
        )

    def wrong(self) -> str | None:
        """An error in the questions that would count against the agent."""
        if not self._suite.needs_expected or not self._expected:
            return None
        inputs = [name for name in self._names if name != self._expected]
        first: dict[str, tuple[int, str]] = {}
        for number, row in enumerate(self._rows, start=1):
            answer = str(row.get(self._expected) or "").strip()
            if not answer:
                return f"row {number} has no expected answer ({self._expected})"
            question = self._text(row, inputs)
            before, said = first.setdefault(question, (number, answer))
            if said != answer:
                return (
                    f"rows {before} and {number} ask the same and expect different"
                    f" answers: '{said[:60]}' and '{answer[:60]}'"
                )
        return None

    def lacks(self, fields: set[str]) -> str | None:
        """The answer of the agent needs ``fields`` in every question."""
        for name in sorted(fields):
            without = [n for n, row in enumerate(self._rows, 1) if name not in row]
            if without:
                return (
                    f"a prompt of the agent uses {{{name}}}, but {len(without)} of"
                    f" {len(self._rows)} questions do not have that field, for"
                    f" example row {without[0]}"
                )
        return None

    def uneven(self) -> list[str]:
        """Fields that only some rows have: a prompt cannot use them."""
        names = {name for row in self._rows for name in row}
        counts = {name: sum(name in row for row in self._rows) for name in names}
        return [
            f"only {count} of {len(self._rows)} rows have the field {name}"
            for name, count in sorted(counts.items())
            if count < len(self._rows)
        ]

    @staticmethod
    def _text(row: dict[str, Any], names: list[str]) -> str:
        return json.dumps([row.get(name) for name in names], sort_keys=True)
