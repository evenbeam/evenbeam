"""Reads the gateway's /metrics and builds the observability report."""

import math
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import ClassVar

from prometheus_client.parser import text_string_to_metric_families
from sqlalchemy import func, select

from evenbeam.auth import AccessPolicy, Principal
from evenbeam.client.gateway import GatewayChatClient
from evenbeam.db import Database
from evenbeam.db.tables import ModelUsageRow, ProjectRow, ProjectUsageRow
from evenbeam.projects import ProjectScope
from evenbeam.runs import RunStore
from evenbeam.system import RunCounts

from .histogram import Histogram
from .models import (
    GatewayTotals,
    HourUse,
    LatencyRow,
    ObservabilityReport,
    ProjectUse,
    Rejection,
)


class ObservabilityService:
    """Latency is shown as percentiles with n; means are not shown."""

    # The days of the use of a project, today too.
    DAYS: ClassVar[int] = 30
    PLATFORM: ClassVar[str] = "audit.read"

    def __init__(
        self,
        gateway: GatewayChatClient,
        store: RunStore,
        database: Database,
        policy: AccessPolicy,
    ) -> None:
        self._gateway = gateway
        self._store = store
        self._database = database
        self._policy = policy

    async def report(self, principal: Principal) -> ObservabilityReport:
        report = await self._report(principal)
        report.hours = await self._hours(principal)
        return report

    async def _hours(self, principal: Principal) -> list[HourUse]:
        now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
        hours = [now - timedelta(hours=back) for back in range(23, -1, -1)]
        async with self._database.session() as session:
            rows = await session.execute(
                select(
                    ModelUsageRow.day,
                    ModelUsageRow.hour,
                    func.sum(ModelUsageRow.requests),
                    func.sum(ModelUsageRow.tokens),
                )
                .where(
                    ModelUsageRow.project_id.in_(ProjectScope.open_query(principal)),
                    ModelUsageRow.day >= hours[0].date(),
                )
                .group_by(ModelUsageRow.day, ModelUsageRow.hour)
            )
            used = {(day, hour): (calls, tokens) for day, hour, calls, tokens in rows}
        found = []
        for at in hours:
            calls, tokens = used.get((at.date(), at.hour), (0, 0))
            found.append(HourUse(at=at, requests=calls, tokens=tokens))
        return found

    async def _report(self, principal: Principal) -> ObservabilityReport:
        projects = await self._projects(principal)
        text = await self._gateway.metrics()
        if not self._reads_platform(principal):
            return ObservabilityReport(
                platform=False,
                reachable=text is not None,
                projects=projects,
                days=self.DAYS,
                totals=None,
                rows=[],
                rejections=[],
                runs=None,
            )
        waiting, running = await self._store.counts()
        runs = RunCounts(waiting=waiting, running=running)
        if text is None:
            return ObservabilityReport(
                platform=True,
                reachable=False,
                projects=projects,
                days=self.DAYS,
                totals=None,
                rows=[],
                rejections=[],
                runs=runs,
            )
        report = self.parse(text, runs)
        report.projects = projects
        return report

    def _reads_platform(self, principal: Principal) -> bool:
        return principal.key_project is None and self._policy.allows(
            principal, self.PLATFORM, None
        )

    async def _projects(self, principal: Principal) -> list[ProjectUse]:
        """The projects that the user opens, the largest use first."""
        since = datetime.now(UTC).date() - timedelta(days=self.DAYS - 1)
        requests = func.sum(ProjectUsageRow.requests)
        async with self._database.session() as session:
            rows = await session.execute(
                select(ProjectRow.slug, requests, func.sum(ProjectUsageRow.tokens))
                .join(ProjectRow, ProjectRow.id == ProjectUsageRow.project_id)
                .where(
                    ProjectRow.id.in_(ProjectScope.open_query(principal)),
                    ProjectUsageRow.day >= since,
                )
                .group_by(ProjectRow.slug)
                .order_by(requests.desc(), ProjectRow.slug)
            )
            return [
                ProjectUse(project=slug, requests=count, tokens=tokens)
                for slug, count, tokens in rows.tuples()
            ]

    @classmethod
    def parse(cls, text: str, runs: RunCounts) -> ObservabilityReport:
        latency: dict[tuple[str, str], Histogram] = defaultdict(Histogram)
        ttft: dict[tuple[str, str], Histogram] = defaultdict(Histogram)
        overhead, queue_wait = Histogram(), Histogram()
        tokens: dict[tuple[str, str], float] = defaultdict(float)
        rejected: dict[tuple[str, str], float] = defaultdict(float)

        for family in text_string_to_metric_families(text):
            for sample in family.samples:
                labels = sample.labels
                if sample.name.endswith("_bucket"):
                    bound = math.inf if labels["le"] == "+Inf" else float(labels["le"])
                    pair = (labels.get("key", ""), labels.get("model", ""))
                    if family.name == "llm_request_seconds":
                        latency[pair].add(bound, sample.value)
                    elif family.name == "llm_ttft_seconds":
                        ttft[pair].add(bound, sample.value)
                    elif family.name == "gateway_overhead_seconds":
                        overhead.add(bound, sample.value)
                    elif family.name == "gateway_queue_wait_seconds":
                        queue_wait.add(bound, sample.value)
                elif sample.name == "llm_tokens_total":
                    tokens[(labels["key"], labels["model"])] += sample.value
                elif sample.name == "gateway_rejected_total":
                    rejected[(labels["key"], labels["reason"])] += sample.value

        rows = [
            LatencyRow(
                key=key,
                model=model,
                n=histogram.count,
                p50_s=histogram.quantile(0.50),
                p95_s=histogram.quantile(0.95),
                p99_s=histogram.quantile(0.99),
                ttft_p95_s=(
                    ttft[(key, model)].quantile(0.95) if (key, model) in ttft else None
                ),
                tokens=int(tokens.get((key, model), 0)),
            )
            for (key, model), histogram in sorted(latency.items())
            if histogram.count > 0
        ]
        everything = Histogram().merge(latency.values())
        rejections = [
            Rejection(key=key, reason=reason, count=int(count))
            for (key, reason), count in sorted(rejected.items())
            if count > 0
        ]
        return ObservabilityReport(
            platform=True,
            reachable=True,
            projects=[],
            days=cls.DAYS,
            totals=GatewayTotals(
                n=everything.count,
                p50_s=everything.quantile(0.50),
                p95_s=everything.quantile(0.95),
                overhead_p95_s=overhead.quantile(0.95),
                queue_wait_p95_s=queue_wait.quantile(0.95),
                rejected=sum(item.count for item in rejections),
            ),
            rows=rows,
            rejections=rejections,
            runs=runs,
        )
