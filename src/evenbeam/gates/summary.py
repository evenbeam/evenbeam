"""Reads the figures of a finished gate workflow for the gate record."""

from typing import Any, TypeVar

from evenbeam_sdk.stats.gate_models import CheckResult
from pydantic import BaseModel

from evenbeam.engine import NodeRunStatus, RunResult
from evenbeam.nodes.payloads import GateVerdict, Latency, Predictions, Rate, Scores

from .models import CheckSummary, GateSummary, LatencySummary, RateSummary, StepSummary
from .steps import StepReport

ModelT = TypeVar("ModelT", bound=BaseModel)


class GateSummarizer:
    """Collects the candidate's rates, its latency and the gate checks.

    The node ids come from ``SuiteCompiler``: the candidate branch has no
    ``baseline_`` prefix, the gate node is ``gate``, latency is ``latency``.
    """

    GATE_NODE = "gate"
    LATENCY_NODE = "latency"
    ANSWERS_NODE = "candidate_generate"
    SCORES_NODE = "candidate_match"
    BASELINE_PREFIX = "baseline_"

    def summarize(self, result: RunResult | None) -> GateSummary | None:
        if result is None:
            return None
        gate = result.nodes.get(self.GATE_NODE)
        if gate is None or gate.status is not NodeRunStatus.SUCCEEDED:
            return None
        verdict = self._as(GateVerdict, gate.outputs.get("verdict"))
        return GateSummary(
            rates=self._rates(result),
            latency=self._latency(result),
            checks=[self.check(check) for check in (verdict.checks if verdict else [])],
            cut_answers=self._cut(result),
            steps=self._steps(result),
        )

    @staticmethod
    def check(result: CheckResult) -> CheckSummary:
        return CheckSummary(
            **result.model_dump(include=set(CheckSummary.model_fields)),
            difference=result.details.get("difference"),
            n_needed=result.details.get("n_needed"),
        )

    def _steps(self, result: RunResult) -> list[StepSummary]:
        answers = self._answers(result)
        if answers is None:
            return []
        node = result.nodes.get(self.SCORES_NODE)
        scores = self._as(Scores, node.outputs.get("scores")) if node else None
        return StepReport(answers, scores).summaries()

    def _answers(self, result: RunResult) -> Predictions | None:
        node = result.nodes.get(self.ANSWERS_NODE)
        return self._as(Predictions, node.outputs.get("predictions")) if node else None

    def _cut(self, result: RunResult) -> int:
        answers = self._answers(result)
        return sum(row.cut for row in answers.rows) if answers else 0

    def _rates(self, result: RunResult) -> list[RateSummary]:
        rates: list[RateSummary] = []
        for node_id, node in sorted(result.nodes.items()):
            if node_id.startswith(self.BASELINE_PREFIX):
                continue
            for value in node.outputs.values():
                rate = self._as(Rate, value)
                if rate is not None:
                    rates.append(
                        RateSummary(
                            **rate.model_dump(include=set(RateSummary.model_fields))
                        )
                    )
        return rates

    def _latency(self, result: RunResult) -> LatencySummary | None:
        node = result.nodes.get(self.LATENCY_NODE)
        latency = self._as(Latency, node.outputs.get("latency")) if node else None
        if latency is None:
            return None
        return LatencySummary(
            n=latency.n,
            p50=latency.p50,
            p95=latency.p95,
            tokens_per_s=latency.tokens_per_s,
            ttft_n=latency.ttft_n,
            ttft_p50=latency.ttft_p50,
            ttft_p95=latency.ttft_p95,
            load_s=latency.load_s,
        )

    @staticmethod
    def _as(model: type[ModelT], value: Any) -> ModelT | None:
        """Outputs are models in the executor and dicts after a reload."""
        if isinstance(value, model):
            return value
        if isinstance(value, dict):
            try:
                return model.model_validate(value)
            except ValueError:
                return None
        return None
