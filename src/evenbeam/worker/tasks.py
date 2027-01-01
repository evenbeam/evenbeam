"""Celery tasks. Each task builds the studio parts in its own event loop."""

import asyncio
import logging
from datetime import timedelta

from celery import Task

from evenbeam.config.settings import StudioConfig
from evenbeam.runs import CeleryLauncher
from evenbeam.services import StudioServices

from .celery_app import StudioCelery

logger = logging.getLogger(__name__)


class WorkerJobs:
    """The async work of the tasks.

    A task runs ``asyncio.run``, so each task has a new event loop. Database
    pools and HTTP clients belong to one loop, so each task builds its own
    parts and closes them at the end.
    """

    # Three missed heartbeats (RunRunner.HEARTBEAT_S = 30 s): the worker is gone.
    SILENT_FOR = timedelta(seconds=100)
    # A run that no worker started in a day will not start.
    WAITING_FOR = timedelta(hours=24)

    def __init__(self, config: StudioConfig) -> None:
        self._config = config

    async def run_workflow(self, run_id: str) -> str:
        services = StudioServices(self._config)
        try:
            status = await services.runner.run(run_id)
        finally:
            await services.close()
        return status.value

    async def nightly_gates(self) -> int | None:
        """The morning message and the check, each in its hour; None when
        no check ran."""
        services = StudioServices(self._config)
        try:
            # The messages first: a check can take long.
            if await services.operation.is_morning():
                await services.messages.morning()
            if not await services.operation.is_night():
                return None
            report = await services.revalidation.night()
        finally:
            await services.close()
        logger.info(
            "nightly check %d: %d ran, %d skipped, %d errors",
            report.id,
            report.ran,
            report.skipped,
            report.errors,
        )
        return report.id

    async def keeping(self) -> int:
        services = StudioServices(self._config)
        try:
            removed = await services.keeping.night()
        finally:
            await services.close()
        logger.info("keeping: %s", removed.model_dump())
        return sum(removed.model_dump().values())

    async def reap_runs(self) -> int:
        services = StudioServices(self._config)
        try:
            closed = await services.runner.reap(self.SILENT_FOR, self.WAITING_FOR)
            # A lost dispatch (a worker that stopped after a run) is made
            # up here: queued runs that fit the limits start.
            await services.queue.dispatch()
            await services.answers.prune()
            await services.live.prune()
            await services.lab_power.apply()
        finally:
            await services.close()
        if closed:
            logger.warning("reaper: closed %d run(s) of lost workers", closed)
        return closed


class RunWorkflowTask(Task):
    name = CeleryLauncher.TASK

    def run(self, run_id: str) -> str:
        return asyncio.run(WorkerJobs(StudioConfig.from_env()).run_workflow(run_id))


class NightlyGatesTask(Task):
    name = StudioCelery.NIGHTLY_TASK

    def run(self) -> int | None:
        return asyncio.run(WorkerJobs(StudioConfig.from_env()).nightly_gates())


class KeepingTask(Task):
    name = StudioCelery.KEEPING_TASK

    def run(self) -> int:
        return asyncio.run(WorkerJobs(StudioConfig.from_env()).keeping())


class ReapRunsTask(Task):
    name = StudioCelery.REAP_TASK

    def run(self) -> int:
        return asyncio.run(WorkerJobs(StudioConfig.from_env()).reap_runs())
