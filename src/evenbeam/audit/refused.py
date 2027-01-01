"""Writes refused requests (403) in the audit log."""

import logging
import time
from typing import ClassVar

from sqlalchemy.exc import SQLAlchemyError

from .log import AuditLog

logger = logging.getLogger(__name__)


class RefusedRequests:
    """One entry for one person and one route in a minute, so a program that
    asks again and again does not fill the log."""

    ACTION: ClassVar[str] = "access.refused"
    EVERY_S: ClassVar[float] = 60.0
    KEEP: ClassVar[int] = 5000

    def __init__(self, audit: AuditLog) -> None:
        self._audit = audit
        self._last: dict[tuple[int, str], float] = {}

    async def record(self, user_id: int | None, route: str, via: str) -> None:
        """``route``: the pattern of the route, without names and ids."""
        if user_id is None or not self._is_new((user_id, route)):
            return
        try:
            await self._audit.record(
                user_id, self.ACTION, route[:200], detail={"via": via}
            )
        except SQLAlchemyError:
            # The person gets the 403 in any case.
            logger.exception("a refused request is not in the audit log")

    def _is_new(self, key: tuple[int, str]) -> bool:
        now = time.monotonic()
        last = self._last.get(key)
        if last is not None and now - last < self.EVERY_S:
            return False
        if len(self._last) >= self.KEEP:
            self._last.clear()
        self._last[key] = now
        return True
