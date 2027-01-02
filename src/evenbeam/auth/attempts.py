"""Where the sign-in attempts are counted: this process, or Valkey."""

import logging
from abc import ABC, abstractmethod
from collections import defaultdict
from typing import Any

from redis.exceptions import RedisError

logger = logging.getLogger(__name__)


class AttemptLog(ABC):
    """Entries with a time, under keys. An entry ends after the window."""

    @abstractmethod
    async def add(
        self, keys: list[str], entry: str, now: float, window_s: float
    ) -> list[tuple[int, float]]:
        """Write the entry; for each key the number of entries, this one
        included, and the time of the oldest."""

    @abstractmethod
    async def remove(self, keys: list[str], entry: str) -> None: ...

    @abstractmethod
    async def entries(self, key: str) -> list[str]: ...

    @abstractmethod
    async def clear(self, keys: list[str]) -> None: ...

    async def close(self) -> None:
        """Release connections."""


class MemoryAttemptLog(AttemptLog):
    """For one process: development, tests, and when Valkey is away."""

    def __init__(self) -> None:
        self._entries: dict[str, dict[str, float]] = defaultdict(dict)

    async def add(
        self, keys: list[str], entry: str, now: float, window_s: float
    ) -> list[tuple[int, float]]:
        self._drop_old(now - window_s)
        found = []
        for key in keys:
            self._entries[key][entry] = now
            found.append((len(self._entries[key]), min(self._entries[key].values())))
        return found

    async def remove(self, keys: list[str], entry: str) -> None:
        for key in keys:
            self._entries.get(key, {}).pop(entry, None)

    async def entries(self, key: str) -> list[str]:
        return list(self._entries.get(key, {}))

    async def clear(self, keys: list[str]) -> None:
        for key in keys:
            self._entries.pop(key, None)

    def _drop_old(self, until: float) -> None:
        for key in list(self._entries):
            kept = {e: at for e, at in self._entries[key].items() if at > until}
            if kept:
                self._entries[key] = kept
            else:
                del self._entries[key]


class ValkeyAttemptLog(AttemptLog):
    """One count for every process, which also lives through a restart of
    studio-core. When Valkey does not answer, this process counts alone: a
    sign-in stays possible and stays limited."""

    PREFIX = "studio:attempts:"

    def __init__(self, client: Any) -> None:
        self._client = client
        self._here = MemoryAttemptLog()

    @classmethod
    def from_url(cls, url: str) -> "ValkeyAttemptLog":
        from redis.asyncio import Redis

        return cls(Redis.from_url(url, socket_timeout=2, socket_connect_timeout=2))

    async def add(
        self, keys: list[str], entry: str, now: float, window_s: float
    ) -> list[tuple[int, float]]:
        # Counted here too, so that the count is right when Valkey goes away.
        here = await self._here.add(keys, entry, now, window_s)
        try:
            # One transaction: of many attempts at the same moment, each
            # sees another count.
            async with self._client.pipeline(transaction=True) as pipe:
                for key in keys:
                    name = self.PREFIX + key
                    pipe.zremrangebyscore(name, "-inf", now - window_s)
                    pipe.zadd(name, {entry: now})
                    pipe.expire(name, int(window_s) + 1)
                    pipe.zcard(name)
                    pipe.zrange(name, 0, 0, withscores=True)
                answers = await pipe.execute()
        except (RedisError, OSError):
            self._away()
            return here
        return [
            (int(answers[at + 3]), float(answers[at + 4][0][1]))
            for at in range(0, len(answers), 5)
        ]

    async def remove(self, keys: list[str], entry: str) -> None:
        await self._here.remove(keys, entry)
        try:
            for key in keys:
                await self._client.zrem(self.PREFIX + key, entry)
        except (RedisError, OSError):
            self._away()

    async def entries(self, key: str) -> list[str]:
        here = await self._here.entries(key)
        try:
            shared = await self._client.zrange(self.PREFIX + key, 0, -1)
        except (RedisError, OSError):
            self._away()
            return here
        return list({*here, *(entry.decode() for entry in shared)})

    async def clear(self, keys: list[str]) -> None:
        await self._here.clear(keys)
        if not keys:
            return
        try:
            await self._client.delete(*(self.PREFIX + key for key in keys))
        except (RedisError, OSError):
            self._away()

    async def close(self) -> None:
        await self._client.aclose()

    @staticmethod
    def _away() -> None:
        logger.warning("Valkey does not answer: this process counts sign-ins alone")
