"""Which step of an agent spoils its wrong answers?"""

from evenbeam_sdk.stats.percentiles import Percentiles

from evenbeam.flow import StepResult
from evenbeam.nodes.payloads import Prediction, Predictions, Scores

from .models import StepSummary


class StepReport:
    """The verdict of a gate comes from the last answer only. This table says
    where to look: errors and time of each step, and, for questions that name
    their document (``expected_source``), whether the search or the answer
    was wrong."""

    def __init__(self, answers: Predictions, scores: Scores | None) -> None:
        self._rows = answers.rows
        passed = scores.passed if scores else {}
        self._wrong = [
            row for row in answers.first_run() if passed.get(row.item_id) is False
        ]

    def summaries(self) -> list[StepSummary]:
        """Empty for an agent with one step."""
        order: dict[str, StepResult] = {}
        for row in self._rows:
            for step in row.steps:
                order.setdefault(step.name, step)
        if len(order) < 2:
            return []
        last = list(order)[-1]
        return [self._summary(step, step.name == last) for step in order.values()]

    def _summary(self, step: StepResult, last: bool) -> StepSummary:
        results = [
            result
            for row in self._rows
            for result in row.steps
            if result.name == step.name
        ]
        times = [result.latency_s for result in results if result.error is None]
        return StepSummary(
            name=step.name,
            kind=step.kind,
            model=step.model,
            n=len(results),
            errors=sum(result.error is not None for result in results),
            p95_s=Percentiles.of(times, 95) if times else None,
            wrong_answers=len(self._wrong),
            wrong_here=self._wrong_here(step, last),
        )

    def _wrong_here(self, step: StepResult, last: bool) -> int | None:
        if step.kind == "search":
            found = [self._found(row, step.name) for row in self._wrong]
            known = [value for value in found if value is not None]
            return sum(not value for value in known) if known else None
        if not last:
            return None
        checked = [self._found(row) for row in self._wrong]
        known = [value for value in checked if value is not None]
        return sum(known) if known else None

    @staticmethod
    def _found(row: Prediction, name: str | None = None) -> bool | None:
        """Did the search find the right document? Without ``name``: did
        every search of the question? None: the question does not say."""
        found = [
            step.source_found
            for step in row.steps
            if step.source_found is not None and name in (None, step.name)
        ]
        return all(found) if found else None
