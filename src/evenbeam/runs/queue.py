"""The run queue: a fair share of the executors for each project."""

import logging
from collections.abc import Awaitable, Callable

from evenbeam.engine import RunResult

from .finisher import RunFinisher
from .launcher import RunLauncher
from .models import QueuedRunRow
from .store import RunStore

logger = logging.getLogger(__name__)


class RunQueue(RunFinisher):
    """Starts queued runs within two limits.

    ``max_running``: runs that execute at the same time on this machine.
    ``max_per_project``: runs of one project at the same time. When a place
    is free, the project with the fewest running runs goes first, and in
    that project its oldest run. So a project that queues 40 gates does not
    keep the other projects waiting. 0 means no limit.

    Gates and short runs count apart: the last place is never for a gate, and
    the gates of a project do not hold its tries.

    A new run, the end of a run and the reaper call ``dispatch``. Two
    processes can dispatch at the same time; ``RunStore.claim`` gives each
    run to one of them only.
    """

    def __init__(
        self,
        store: RunStore,
        launcher: RunLauncher,
        max_running: int = 0,
        max_per_project: int = 0,
    ) -> None:
        self._store = store
        self._launcher = launcher
        self._max_running = max_running
        self._max_per_project = max_per_project
        # Gives the limits of the moment; None: the ones above stay.
        self.limits: Callable[[], Awaitable[tuple[int, int]]] | None = None

    async def dispatch(self) -> list[str]:
        """Start the queued runs that fit; returns their ids."""
        started: list[str] = []
        if self.limits is not None:
            self._max_running, self._max_per_project = await self.limits()
        while True:
            queued = await self._store.queue()
            running = await self._store.running_per_project()
            gates = await self._store.running_per_project(gates_only=True)
            run = self.next(queued, running, gates)
            if run is None:
                return started
            if await self._store.claim(run.run_id):
                self._launcher.launch(run.run_id)
                started.append(run.run_id)

    def next(
        self,
        queued: list[QueuedRunRow],
        running: dict[int, int],
        gates: dict[int, int] | None = None,
    ) -> QueuedRunRow | None:
        """The run to start now; None when no run fits the limits.
        ``gates``: how many of the running runs are gates."""
        gates = gates or {}
        total = sum(running.values())
        if self._max_running and total >= self._max_running:
            return None
        fits = [run for run in queued if self._fits(run, running, gates)]
        if not fits:
            return None
        # ``queued`` is oldest first, and min() keeps the first of equals.
        return min(fits, key=lambda run: running.get(run.project_id, 0))

    def _fits(
        self, run: QueuedRunRow, running: dict[int, int], gates: dict[int, int]
    ) -> bool:
        project_gates = gates.get(run.project_id, 0)
        if run.is_gate:
            # One place stays free of gates, so a try never waits for them.
            if self._max_running > 1 and sum(gates.values()) >= self._max_running - 1:
                return False
            count = project_gates
        else:
            count = running.get(run.project_id, 0) - project_gates
        return not self._max_per_project or count < self._max_per_project

    @staticmethod
    def order(
        queued: list[QueuedRunRow], running: dict[int, int]
    ) -> list[QueuedRunRow]:
        """The queue in its start order, if no run ends early: each choice
        counts as a running run of its project for the next choice."""
        waiting = list(queued)
        counts = dict(running)
        ordered: list[QueuedRunRow] = []
        while waiting:
            run = min(waiting, key=lambda r: counts.get(r.project_id, 0))
            waiting.remove(run)
            counts[run.project_id] = counts.get(run.project_id, 0) + 1
            ordered.append(run)
        return ordered

    async def finished(self, run_id: str, result: RunResult | None) -> None:
        """A place is free: start the next runs."""
        try:
            await self.dispatch()
        except Exception:
            logger.exception("queue: dispatch after run %s failed", run_id)
