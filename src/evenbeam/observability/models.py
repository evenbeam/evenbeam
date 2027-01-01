"""Models of the observability report."""

from datetime import datetime

from pydantic import BaseModel

from evenbeam.system import RunCounts


class LatencyRow(BaseModel):
    # The key label of the gateway (team/agent or a service) and the model.
    key: str
    model: str
    n: int
    p50_s: float | None
    p95_s: float | None
    p99_s: float | None
    ttft_p95_s: float | None
    tokens: int


class Rejection(BaseModel):
    key: str
    reason: str
    count: int


class GatewayTotals(BaseModel):
    n: int
    p50_s: float | None
    p95_s: float | None
    overhead_p95_s: float | None
    queue_wait_p95_s: float | None
    rejected: int


class ProjectUse(BaseModel):
    """The model use of one project in the last days."""

    project: str
    requests: int
    tokens: int


class HourUse(BaseModel):
    """The model use of one hour in the projects that the user opens."""

    at: datetime
    requests: int
    tokens: int


class ObservabilityReport(BaseModel):
    """Platform admins and auditors read the whole platform. Another user
    reads the use of the projects that they can open, and nothing of others."""

    platform: bool
    reachable: bool
    projects: list[ProjectUse]
    # The last 24 hours, oldest first; the last one is not over yet.
    hours: list[HourUse] = []
    # The days that ``projects`` counts, today too (UTC).
    days: int
    # Counters and histograms start with the gateway process.
    window: str = "since the gateway started"
    totals: GatewayTotals | None
    rows: list[LatencyRow]
    rejections: list[Rejection]
    runs: RunCounts | None
