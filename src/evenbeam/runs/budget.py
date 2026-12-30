"""Does a running run still have a budget?"""

from typing import Protocol


class RunBudget(Protocol):
    async def used_up(self, run_id: str) -> str | None:
        """Why the run must stop now; None: it may go on."""
