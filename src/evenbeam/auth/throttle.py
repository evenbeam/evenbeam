"""Limits sign-in attempts per client address and per username."""

import hashlib
import math
import time
import uuid

from evenbeam.errors import TooManyAttemptsError

from .attempts import AttemptLog, MemoryAttemptLog


class LoginThrottle:
    """Sliding window over sign-in attempts, with three counts.

    - one name from one address: ``max_failures``. A person who forgot the
      password waits alone.
    - one address, any name: ten times more. The people of one office share
      an address, so a few mistakes must not close it for all.
    - one name, any address: ten times more, against many addresses.

    An attempt counts from its start (``enter``), not from its failure: many
    attempts at the same moment cannot pass before the first one fails. An
    attempt that is no failure gives its place back (``release``), and a
    sign-in also clears the first count (``succeeded``).
    """

    WIDE = 10

    def __init__(
        self,
        log: AttemptLog | None = None,
        max_failures: int = 5,
        window_s: float = 300.0,
    ) -> None:
        self.max_failures = max_failures
        self.window_s = window_s
        self._log = log or MemoryAttemptLog()

    async def enter(self, address: str, username: str) -> str:
        """Count the attempt; refuse it when there were too many."""
        limits = self._limits(address, username)
        keys, attempt, now = list(limits), uuid.uuid4().hex, time.time()
        counts = await self._log.add(keys, attempt, now, self.window_s)
        waits = [
            self.window_s - (now - oldest)
            for (count, oldest), limit in zip(counts, limits.values(), strict=True)
            if count > limit
        ]
        if waits:
            # A refused attempt does not make the wait longer.
            await self._log.remove(keys, attempt)
            raise TooManyAttemptsError(max(1, math.ceil(max(waits))))
        # Which pairs a name has, for forget().
        pair = self._pair_key(address, username)
        await self._log.add([self._pairs_key(username)], pair, now, self.window_s)
        return attempt

    async def release(self, address: str, username: str, attempt: str) -> None:
        """The attempt was no failure."""
        await self._log.remove(list(self._limits(address, username)), attempt)

    async def succeeded(self, address: str, username: str, attempt: str) -> None:
        await self.release(address, username, attempt)
        await self._log.clear([self._pair_key(address, username)])

    async def forget(self, username: str) -> None:
        """The user has a new password: no earlier failure counts."""
        pairs = self._pairs_key(username)
        await self._log.clear(
            [*await self._log.entries(pairs), pairs, self._user_key(username)]
        )

    async def close(self) -> None:
        await self._log.close()

    def _limits(self, address: str, username: str) -> dict[str, int]:
        return {
            self._pair_key(address, username): self.max_failures,
            self._key("address", address): self.max_failures * self.WIDE,
            self._user_key(username): self.max_failures * self.WIDE,
        }

    @classmethod
    def _pair_key(cls, address: str, username: str) -> str:
        return cls._key("pair", address, username.lower())

    @classmethod
    def _user_key(cls, username: str) -> str:
        return cls._key("user", username.lower())

    @classmethod
    def _pairs_key(cls, username: str) -> str:
        return cls._key("pairs", username.lower())

    @staticmethod
    def _key(kind: str, *parts: str) -> str:
        """Without the name and the address themselves: they are personal."""
        return f"{kind}:{hashlib.sha256(chr(0).join(parts).encode()).hexdigest()}"
