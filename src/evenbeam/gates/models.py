"""Suites (gate profiles as code) and gate run records."""

import hashlib
import json
import math
from datetime import datetime
from enum import Enum
from statistics import NormalDist
from typing import Any, ClassVar

from evenbeam_sdk.eval.scorer_models import ScorerConfig
from evenbeam_sdk.stats.percentiles import Percentiles
from pydantic import BaseModel, Field, model_validator

from evenbeam.runs.models import MetricPair, RunUsage


class SuiteDataset(BaseModel):
    path: str
    # An uploaded dataset version: the gate reads this file, not ``path``.
    sha256: str | None = None
    expected_field: str | None = None
    fields: list[str] = Field(default_factory=list)
    # What the agent of a gate reads from a question, in place of ``fields``:
    # an agent that searches documents finds the context itself. The gate
    # sets it; a suite file does not.
    asks: list[str] | None = None

    @property
    def inputs(self) -> list[str]:
        return self.fields if self.asks is None else self.asks


class RateThreshold(BaseModel):
    min_ci_lower: float = Field(ge=0.0, le=1.0)


class LatencyThreshold(BaseModel):
    p95_max_s: float = Field(gt=0)


class PairedSettings(BaseModel):
    """Non-inferiority against the baseline: the candidate may be at most
    ``margin`` worse (one-sided lower bound at level 1 - alpha)."""

    margin: float = Field(default=0.05, ge=0.0, lt=1.0)
    alpha: float = Field(default=0.025, gt=0.0, lt=0.5)


class SuiteChecks(BaseModel):
    """Each check that is set here runs; each needs a threshold."""

    RATES: ClassVar[tuple[str, ...]] = (
        "json_valid",
        "schema_valid",
        "enum_valid",
        "match",
        "determinism",
        "security_recall",
        "finding_precision",
    )

    json_valid: RateThreshold | None = None
    schema_valid: RateThreshold | None = None
    enum_valid: RateThreshold | None = None
    match: RateThreshold | None = None
    determinism: RateThreshold | None = None
    # Review suites: expected security lines that a finding names, and
    # security findings that name an expected line.
    security_recall: RateThreshold | None = None
    finding_precision: RateThreshold | None = None
    latency: LatencyThreshold | None = None
    vs_baseline: PairedSettings | None = None


class JudgeCheck(BaseModel):
    """A second model reads each answer and says good or bad."""

    model: str = Field(min_length=1, max_length=200)
    # Its answer is yes for a good answer.
    question: str = Field(min_length=5, max_length=2000)
    min_ci_lower: float = Field(ge=0.5, le=1.0)


class ServiceCheck(BaseModel):
    """A web service of the project says good or bad for each answer."""

    name: str = Field(min_length=1, max_length=64)
    min_ci_lower: float = Field(ge=0.5, le=1.0)


class MinimumSamples(BaseModel):
    rate: int = Field(default=30, ge=1)
    latency: int = Field(default=20, ge=1)
    paired: int = Field(default=30, ge=1)


class Suite(BaseModel):
    """A gate profile: data, scoring and thresholds. Versioned in git."""

    name: str
    version: str = "1"
    description: str = ""
    dataset: SuiteDataset
    scorer: ScorerConfig | None = None
    json_schema: dict[str, Any] | None = None
    # True: the review lab reviews each item (dataset field "code") with
    # the model and prompt of the version, instead of a generate step.
    review: bool = False
    reruns: int = Field(default=1, ge=1, le=10)
    concurrency: int = Field(default=4, ge=1, le=64)
    checks: SuiteChecks
    judge: JudgeCheck | None = None
    service: ServiceCheck | None = None
    min_n: MinimumSamples = MinimumSamples()

    # Newer fields: they stay out of the hash when they are empty, so the
    # hash of an older suite does not change.
    OPTIONAL: ClassVar[tuple[str, ...]] = ("judge", "service")

    def rate_limits(self) -> dict[str, float]:
        """Rate check -> the least low end that passes."""
        limits = {
            name: threshold.min_ci_lower
            for name in self.checks.RATES
            if (threshold := getattr(self.checks, name)) is not None
        }
        if self.judge is not None:
            limits["judge"] = self.judge.min_ci_lower
        if self.service is not None:
            limits["service"] = self.service.min_ci_lower
        return limits

    def least_samples(self) -> int:
        """With fewer samples no answer can give a PASS, not even when all are
        right: the low end of n out of n is n / (n + z²)."""
        strictest = min(max(self.rate_limits().values(), default=0.0), 0.999)
        z2 = NormalDist().inv_cdf(0.975) ** 2
        needed = math.ceil(z2 * strictest / (1 - strictest))
        lines = max(needed, self.min_n.rate, self._least_pairs())
        # A review gate counts lines here, and its calls apart.
        return lines if self.review else max(lines, self.least_questions())

    def least_questions(self) -> int:
        """The questions that the check of the answer time needs."""
        calls = self.min_n.latency
        if self.checks.latency is not None:
            calls = max(calls, Percentiles.needed_n(95))
        return math.ceil(calls / self.reruns)

    def _least_pairs(self) -> int:
        """The comparison with the live version when both are always right."""
        paired = self.checks.vs_baseline
        if paired is None:
            return 0
        if paired.margin <= 0:
            return self.min_n.paired
        z2 = NormalDist().inv_cdf(1 - paired.alpha) ** 2
        return max(
            self.min_n.paired, math.ceil(z2 * (1 - paired.margin) / paired.margin)
        )

    @model_validator(mode="after")
    def _check_consistency(self) -> "Suite":
        checks = self.checks
        schema_checks = (checks.json_valid, checks.schema_valid, checks.enum_valid)
        if any(schema_checks) and self.json_schema is None:
            raise ValueError("json/schema/enum checks need json_schema")
        if checks.match is not None and self.scorer is None:
            raise ValueError("the match check needs a scorer")
        if checks.match is not None and not self.dataset.expected_field:
            raise ValueError("the match check needs dataset.expected_field")
        if checks.vs_baseline is not None and checks.match is None:
            raise ValueError("vs_baseline compares the match scores. Set match")
        if checks.determinism is not None and self.reruns < 2:
            raise ValueError("the determinism check needs reruns of 2 or more")
        review_checks = (checks.security_recall, checks.finding_precision)
        if any(review_checks) and not self.review:
            raise ValueError("security_recall and finding_precision need review: true")
        if self.review and (
            self.scorer is not None
            or self.json_schema is not None
            or checks.match is not None
            or checks.determinism is not None
            or checks.vs_baseline is not None
        ):
            raise ValueError(
                "a review suite has no scorer, json_schema, match, determinism "
                "or vs_baseline: its checks are security_recall, "
                "finding_precision and latency"
            )
        if self.review and not self.dataset.expected_field:
            raise ValueError(
                "a review suite needs dataset.expected_field (the security lines)"
            )
        return self

    @property
    def ref(self) -> str:
        return f"{self.name}@{self.version}"

    @property
    def needs_expected(self) -> bool:
        """The scorer compares with the expected output of each question. A
        fixed pattern does not, and in a review no line means no issue."""
        return self.scorer is not None and not (
            self.scorer.name == "regex" and self.scorer.pattern
        )

    def open_checks(self) -> list[str]:
        """The rate checks that every agent passes: their limit is 0."""
        return [name for name, limit in self.rate_limits().items() if limit <= 0]


class GateRequest(BaseModel):
    # Suite name; empty: the suite named like the agent type.
    suite: str = ""
    # "production", a version number, or None for no baseline.
    baseline: str | int | None = "production"
    # Run even when the same version, suite and data already have a result.
    force: bool = False


class RateSummary(BaseModel):
    """A proportion with its Wilson interval."""

    name: str
    k: int
    n: int
    proportion: float
    lower: float
    upper: float


class LatencySummary(BaseModel):
    n: int
    p50: float
    p95: float
    tokens_per_s: float | None = None
    # Time to the first token, of the calls that report it.
    ttft_n: int = 0
    ttft_p50: float | None = None
    ttft_p95: float | None = None
    # The longest wait for a model that was not in memory; not in the times.
    load_s: float = 0.0


class CheckSummary(BaseModel):
    name: str
    kind: str
    verdict: str
    n: int
    observed: float | None = None
    threshold: float | None = None
    # Paired check: the observed difference p_candidate - p_baseline, and
    # about how many items would decide a NOT_ENOUGH_DATA result.
    difference: float | None = None
    n_needed: int | None = None


class StepSummary(BaseModel):
    """What one step did in all questions of a gate."""

    name: str
    kind: str
    model: str | None = None
    # Questions that reached the step, and those that failed in it.
    n: int
    errors: int
    p95_s: float | None = None
    # The questions with a wrong answer, and how many of them this step
    # explains: a search that did not find the right document, or an answer
    # that is wrong with the right document. None: the dataset does not have
    # ``expected_source``, or nobody can tell for this step.
    wrong_answers: int = 0
    wrong_here: int | None = None


class GateSummary(BaseModel):
    """The figures of a finished gate run, kept with the run for list views."""

    rates: list[RateSummary]
    latency: LatencySummary | None
    checks: list[CheckSummary]
    # Answers of the candidate that ``max_tokens`` cut off.
    cut_answers: int = 0
    # The steps of an agent with more than one; they explain the result and
    # do not decide it.
    steps: list[StepSummary] = Field(default_factory=list)


class ResolvedModel(BaseModel):
    """What a model name meant when a gate ran."""

    name: str
    provider: str | None = None
    # The provider's model name behind an alias; the name itself otherwise.
    upstream: str | None = None
    # Ollama's digest of the weights: it changes with `ollama pull`.
    digest: str | None = None


class ResolvedInputs(BaseModel):
    """The inputs of a gate as they were when it ran.

    Two gates with the same version, suite and resolved inputs give the same
    result, so the later one may reuse the earlier one. A new digest of the
    same model name is a new input.
    """

    candidate: ResolvedModel
    baseline: ResolvedModel | None = None
    judge: ResolvedModel | None = None
    dataset_sha256: str | None = None
    corpus_sha256: str | None = None
    prompt_ref: int | None = None
    # The models of the steps before the answer, in order.
    steps: list[ResolvedModel] = Field(default_factory=list)
    # Corpus name -> the sha256 that the gate searched. The live address uses
    # the same ones. ``corpus_sha256`` changes with them.
    documents: dict[str, str] = Field(default_factory=dict)

    def content_hash(self) -> str:
        data = self.model_dump(mode="json")
        # The hash of a gate without steps and documents stays as it was. An
        # older gate of a RAG agent did not search, so it is another gate.
        for name in ("steps", "documents"):
            if not data[name]:
                del data[name]
        canonical = json.dumps(data, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class GateTrigger(str, Enum):
    """Who started a gate."""

    MANUAL = "manual"
    CI = "ci"
    NIGHTLY = "nightly"


class InputChange(BaseModel):
    """One input of a gate that differs from the last gate of the version."""

    field: str
    before: str | None
    after: str | None


class GateFilter(BaseModel):
    """Which gate runs a list shows; None: every value."""

    trigger: GateTrigger | None = None
    # PASS, FAIL, ERROR, STOPPED or "running" (no verdict yet).
    verdict: str | None = None
    # A part of the agent slug.
    agent: str | None = None


class GatePage(BaseModel):
    """One page of gate runs and the count of all that match."""

    gates: list["GateRunRecord"]
    total: int


class GateRunRecord(BaseModel):
    id: int
    version: str
    baseline: str | None
    suite: str
    suite_hash: str
    run_id: str | None
    verdict: str | None
    created_by: str | None
    created_at: datetime
    # True when a result for the same inputs was reused (change detection).
    reused: bool = False
    # None for gates from before the inputs were recorded.
    resolved: ResolvedInputs | None = None
    # The uploaded questions of the gate: "name@version".
    dataset: str | None = None
    # None while the gate runs, or when it stopped before the gate node.
    summary: GateSummary | None = None
    # Tokens and cost of the model calls of the gate run (one gate only).
    usage: RunUsage | None = None
    trigger: GateTrigger = GateTrigger.MANUAL
    # Inputs that differ from the last gate of the same version and suite;
    # None: there was no earlier gate.
    changes: list[InputChange] | None = None
    # True: the gate stopped or broke, and its answers are kept.
    can_continue: bool = False
    # False: it asked the sample questions of the suite, as gates did before
    # v1.1. It says nothing about the agent and does not count as a result.
    own_data: bool = True
    # How many different versions of the agent were tested with these
    # questions up to this gate (one gate only). A dataset that chose many
    # versions says less about new questions (Dwork, C. et al. (2015). The
    # reusable holdout. Science 349, 636-638).
    tries: int | None = None


class GateSettings(BaseModel):
    """What an agent changes in the suite of its type. It can only make
    the gate stricter: a threshold that loosens the suite is refused."""

    # The suite of the agent's gates; empty: the suite named like its type.
    suite: str = ""
    # The agent's own questions: a dataset version of its project. A gate
    # does not start without them.
    dataset_version_id: int | None = None
    # Or a dataset by name: each gate reads its official version, else its
    # latest, so a new official golden set reaches the nightly gate.
    dataset: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9._-]{0,99}$")
    # Rate check -> min_ci_lower, at least the suite's value.
    rates: dict[str, float] = Field(default_factory=dict)
    # At most the suite's value.
    p95_max_s: float | None = Field(default=None, gt=0)
    # How much worse than the baseline the candidate may be; at most the
    # suite's margin (0.03: a drop of 4 points does not pass).
    margin: float | None = Field(default=None, ge=0.0, lt=1.0)
    # Checks that the agent adds to its suite. A judge or a service that is
    # in the suite itself stays; here it can only get a higher limit.
    judge: JudgeCheck | None = None
    service: ServiceCheck | None = None
    # How often the judge said the same as the lead who chose it.
    judge_agreement: "JudgeAgreement | None" = None


class JudgeAgreement(BaseModel):
    """A judge counts only when it says the same as a person: at least
    ``LEAST`` answers, ``SHARE`` of them alike, and a ``KAPPA`` that luck does
    not explain. A judge that always says good agrees often when most answers
    are good, but its kappa is 0."""

    LEAST: ClassVar[int] = 10
    SHARE: ClassVar[float] = 0.8
    # "Substantial" agreement: Landis and Koch, 1977.
    KAPPA: ClassVar[float] = 0.6

    same: int = Field(ge=0)
    total: int = Field(ge=1, le=100)
    # The answers that the person called good; None: a comparison before v1.1.
    good: int | None = Field(None, ge=0)
    # The answers that the person called bad and the judge called good.
    missed: int | None = Field(None, ge=0)
    # The judge that these answers are about: a new one needs a new test.
    model: str = ""
    question: str = ""

    @model_validator(mode="after")
    def _check_counts(self) -> "JudgeAgreement":
        if self.same > self.total:
            raise ValueError("same cannot be more than total")
        if self.good is not None and self.missed is not None:
            too_strict = self.total - self.same - self.missed
            if not 0 <= too_strict <= self.good or self.missed > self.total - self.good:
                raise ValueError("the counts of good and bad answers do not fit")
        return self

    @property
    def kappa(self) -> float | None:
        """Cohen's kappa: the agreement above luck. None: the person called
        every answer good, or every answer bad, so nothing tells."""
        if self.good is None or self.missed is None:
            return None
        if self.good in (0, self.total):
            return None
        too_strict = self.total - self.same - self.missed
        judge_good = self.good - too_strict + self.missed
        luck = (
            self.good * judge_good
            + (self.total - self.good) * (self.total - judge_good)
        ) / self.total**2
        return (self.same / self.total - luck) / (1 - luck)

    def problem(self, judge: JudgeCheck) -> str | None:
        """Why the judge may not decide yet; None: it may."""
        if (self.model, self.question) != (judge.model, judge.question):
            return "compare this judge and its question with your own opinion first"
        if self.total < self.LEAST:
            return f"compare at least {self.LEAST} answers. You compared {self.total}"
        if self.same < self.SHARE * self.total:
            return (
                f"the judge said the same as you for {self.same} of {self.total}"
                f" answers. It needs {math.ceil(self.SHARE * self.total)}"
            )
        if self.kappa is not None and self.kappa < self.KAPPA:
            return (
                "the judge does not tell good answers from bad ones well enough:"
                f" kappa {self.kappa:.2f}, it needs {self.KAPPA}"
            )
        return None


class GateSettingsView(BaseModel):
    suite: str
    settings: GateSettings
    # The thresholds of the suite file, to show next to the settings.
    suite_rates: dict[str, float]
    suite_p95_max_s: float | None
    # The suite's margin against the baseline; None: no baseline check.
    suite_margin: float | None = None
    # The judge and the service in the suite itself.
    suite_judge: JudgeCheck | None = None
    suite_service: ServiceCheck | None = None
    # Fields that a dataset of this suite needs.
    required_fields: list[str]
    # "name@number" of the agent's own questions; None: it has none yet, so
    # no gate can start.
    dataset: str | None
    dataset_rows: int | None = None
    # What the gate counts: the rows, or the marked lines of a review suite.
    dataset_samples: int | None = None
    counts_lines: bool = False
    # What a person should look at in the questions.
    dataset_warnings: list[str] = Field(default_factory=list)
    # With fewer samples the gate cannot say PASS.
    min_rows: int
    # The highest limit of the gate: the reason for min_rows.
    strictest: float = 0.0


class SuiteDetail(BaseModel):
    name: str
    # Hash of the suite and its dataset: gate results are bound to it.
    suite_hash: str
    suite: Suite


class OwnSuiteState(str, Enum):
    DRAFT = "draft"
    # A lead has to read it.
    PROPOSED = "proposed"
    # The draft is the same as the last published version.
    PUBLISHED = "published"


class OwnSuiteSave(BaseModel):
    # The suite that the draft starts from, e.g. "extraction@1".
    base: str = Field(min_length=1, max_length=200)
    suite: Suite


class OwnSuiteReturn(BaseModel):
    reason: str = Field(min_length=1, max_length=5000)


class OwnSuiteVersion(BaseModel):
    number: int
    suite: Suite
    published_by: str | None
    published_at: datetime


class OwnSuite(BaseModel):
    """A gate that a project made itself."""

    project: str
    name: str
    base: str
    state: OwnSuiteState
    draft: Suite
    # The suite it started from as it is now; None: it is gone.
    base_suite: Suite | None
    # Newest first.
    versions: list[OwnSuiteVersion]
    # The agents whose gates use it.
    used_by: list[str]
    created_by: str | None
    changed_by: str | None
    changed_at: datetime


class SuiteTrialRow(BaseModel):
    """One version: its verdict, and the verdict with the changed gate."""

    version: str
    gate_id: int
    before: str
    # UNKNOWN: a new check has no figures of this version yet.
    after: str
    why: str


class JudgeSample(BaseModel):
    item_id: str
    fields: dict[str, Any]
    expected: str | None
    answer: str


class JudgeSamples(BaseModel):
    # None: the agent has no finished gate yet.
    gate_id: int | None
    samples: list[JudgeSample]


class JudgeQuestion(BaseModel):
    model: str = Field(min_length=1, max_length=200)
    question: str = Field(min_length=5, max_length=2000)
    item_id: str = Field(min_length=1)


class JudgeOpinion(BaseModel):
    item_id: str
    good: bool
    text: str


class SpecDiff(BaseModel):
    """A field of the version spec that differs between two gates."""

    field: str
    a: Any = None
    b: Any = None


class GateComparison(BaseModel):
    """Two gate runs side by side: their version specs and their results."""

    a: GateRunRecord
    b: GateRunRecord
    spec: list[SpecDiff]
    metrics: list[MetricPair]
    # Set when the gates ran different suites: the numbers are not comparable.
    warning: str | None = None
