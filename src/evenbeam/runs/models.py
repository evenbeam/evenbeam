"""API models of workflow runs."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from evenbeam.engine import NodeRunStatus, RunStatus, Workflow


class RunRequest(BaseModel):
    workflow: Workflow
    params: dict[str, Any] = {}
    # A saved workflow version that ``workflow`` is equal to. The run then
    # shows in the history of that workflow.
    workflow_version_id: int | None = None
    # The agent version that the workflow came from, e.g. "support/triage@v2".
    started_from: str | None = Field(default=None, max_length=300)


class RunAccepted(BaseModel):
    run_id: str
    status: RunStatus


class NodeRunRecord(BaseModel):
    node_id: str
    node_type: str
    status: NodeRunStatus
    attempts: int
    started_at: datetime | None
    finished_at: datetime | None
    duration_s: float | None
    outputs: dict[str, Any] | None
    error_type: str | None
    error_message: str | None
    # A node that asks for answers, in a run that did not succeed (yet): how
    # many it wants, how many it has and when the last one came.
    total: int | None = None
    answered: int | None = None
    last_answer_at: datetime | None = None


class NodeAnswer(BaseModel):
    """One answer of a node that still works: what the model said to one item."""

    id: int
    item_id: str
    rerun: int
    row: dict[str, Any]


class RunFigure(BaseModel):
    """The first rate that the gate node of a run checked."""

    name: str
    verdict: str
    proportion: float
    lower: float
    upper: float
    threshold: float | None = None


class RunSummary(BaseModel):
    id: str
    # The project slug of the run.
    project: str | None = None
    workflow_name: str
    status: RunStatus
    created_at: datetime
    finished_at: datetime | None
    # The saved workflow and version of the run, e.g. 3 and "triage@v2";
    # None for an unsaved workflow and for a gate.
    workflow_id: int | None = None
    workflow_version: str | None = None
    # What the gate node of the run decided, e.g. "FAIL"; None: no gate node,
    # or it has not decided.
    verdict: str | None = None
    # The gate of an agent that this run belongs to; None: a try in Studio.
    gate_id: int | None = None
    # The agent version that a try in Studio came from.
    started_from: str | None = None
    # The answers of all model nodes of a run that did not succeed (yet), and
    # how many they want; None: no model node has started.
    answered: int | None = None
    total: int | None = None
    # Who started it; None: the night check, or the account is gone.
    started_by: str | None = None
    figure: RunFigure | None = None
    # Why a run failed, in one line.
    problem: str | None = None


class RunPage(BaseModel):
    """One page of runs and the count of all that match."""

    runs: list[RunSummary]
    total: int


class ModelUsage(BaseModel):
    """The tokens of one model in a run, and their cost."""

    model: str
    # The gateway provider of the model; empty when the gateway does not say.
    provider: str = ""
    calls: int
    prompt_tokens: int
    completion_tokens: int
    # None: no price is set for the provider (the price is then 0).
    cost: float | None = None


class RunUsage(BaseModel):
    """Tokens of the model calls of a run: the generate nodes and the judge
    of the RAG lab. Calls that report no tokens are not counted."""

    models: list[ModelUsage]
    prompt_tokens: int
    completion_tokens: int
    # The sum of the priced models; None when no model has a price.
    cost: float | None = None


class RunRecord(RunSummary):
    error: str | None
    workflow: Workflow
    params: dict[str, Any]
    nodes: list[NodeRunRecord]
    # None when the run has no counted call.
    usage: RunUsage | None = None
    # A stopped or failed run with kept answers: a new run can use them. A
    # gate has its own continue, so this is false for the run of a gate.
    can_continue: bool = False


class MetricValue(BaseModel):
    """One number of a node output, with its interval and sample size when
    the output has them; ``text`` for a value that is not a number."""

    value: float | None = None
    lower: float | None = None
    upper: float | None = None
    n: int | None = None
    text: str | None = None


class MetricPair(BaseModel):
    node_id: str
    metric: str
    a: MetricValue | None
    b: MetricValue | None


class SettingDiff(BaseModel):
    """A config field of a node with other values in the two runs."""

    node_id: str
    field: str
    a: Any = None
    b: Any = None


class RunComparison(BaseModel):
    a: RunSummary
    b: RunSummary
    duration_s: tuple[float | None, float | None]
    settings: list[SettingDiff]
    # Node ids in one run only.
    only_a: list[str]
    only_b: list[str]
    metrics: list[MetricPair]


class VersionSpecDraft(BaseModel):
    """An agent version spec filled from the nodes of a run.

    ``spec`` may lack parts: ``missing`` names them. ``choices`` lists the
    values of a field when the run tried several (e.g. a RAG grid); ``spec``
    then holds the first one.
    """

    run_id: str
    spec: dict[str, Any]
    missing: list[str]
    choices: dict[str, list[Any]]


class QueuedRunRow(BaseModel):
    """A queued run as the store reads it."""

    run_id: str
    project_id: int
    workflow: str
    created_at: datetime
    # A gate runs for minutes; a try in Studio takes seconds.
    is_gate: bool = False


class QueuedRun(BaseModel):
    """A run that waits for a free place; position 1 starts next (the
    order can change: the queue gives each project its turn)."""

    run_id: str
    project: str
    workflow: str
    position: int
    created_at: datetime
