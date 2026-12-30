"""Limits sign-in attempts per client address and per username."""

import math
import time
from collections import defaultdict, deque

from evenbeam.errors import TooManyAttemptsError


class LoginThrottle:
    """Sliding window over failed sign-ins, with three counts.

    - one name from one address: ``max_failures``. A person who forgot the
      password waits alone.
    - one address, any name: ten times more. The people of one office share
      an address, so a few mistakes must not close it for all.
    - one name, any address: ten times more, against many addresses.

    A success clears the first count. The counts live in this process:
    studio-core runs as one API process.
    """

    WIDE = 10

    def __init__(self, max_failures: int = 5, window_s: float = 300.0) -> None:
        self.max_failures = max_failures
        self.window_s = window_s
        self._failures: dict[str, deque[float]] = defaultdict(deque)

    def check(self, address: str, username: str) -> None:
        now = time.monotonic()
        wait = max(
            self._wait_s(key, limit, now)
            for key, limit in self._limits(address, username).items()
        )
        if wait > 0:
            raise TooManyAttemptsError(math.ceil(wait))

    def failed(self, address: str, username: str) -> None:
        now = time.monotonic()
        for key in self._limits(address, username):
            self._failures[key].append(now)

    def succeeded(self, address: str, username: str) -> None:
        self._failures.pop(self._pair_key(address, username), None)

    def forget(self, username: str) -> None:
        """The user has a new password: no earlier failure counts."""
        ending = f":{username.lower()}"
        for key in [key for key in self._failures if key.endswith(ending)]:
            del self._failures[key]

    def _limits(self, address: str, username: str) -> dict[str, int]:
        return {
            self._pair_key(address, username): self.max_failures,
            f"address:{address}": self.max_failures * self.WIDE,
            f"user:{username.lower()}": self.max_failures * self.WIDE,
        }

    def _wait_s(self, key: str, limit: int, now: float) -> float:
        failures = self._failures.get(key)
        if not failures:
            return 0.0
        while failures and now - failures[0] > self.window_s:
            failures.popleft()
        if len(failures) < limit:
            return 0.0
        return self.window_s - (now - failures[0])

    @staticmethod
    def _pair_key(address: str, username: str) -> str:
        return f"pair:{address}:{username.lower()}"
