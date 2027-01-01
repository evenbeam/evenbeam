"""Chat calls that wait when a provider is busy."""

import asyncio
from typing import ClassVar, Protocol

import httpx

from .errors import NotAskedError, SpentError, StreamFailedError
from .metered import MeteredChat
from .models import ChatMessage, ChatReply


class ChatClient(Protocol):
    async def chat(
        self,
        model: str,
        messages: list[ChatMessage],
        temperature: float,
        max_tokens: int,
    ) -> ChatReply: ...


class PatientChat:
    """Tells "the model answered badly" from "nobody asked the model".

    A full quota, a rate limit, a refused key or a lost connection is not an
    answer. The call waits as long as the provider says and asks again. When
    that does not help, it raises NotAskedError, and later calls do not try:
    a full quota stays full. Other errors, like a question that is too long
    for the model or an answer that takes too long, belong to the model.
    """

    BUSY: ClassVar[frozenset[int]] = frozenset({429, 500, 502, 503, 504})
    REFUSED: ClassVar[frozenset[int]] = frozenset({401, 402, 403, 404})
    ATTEMPTS: ClassVar[int] = 5
    # A longer wait is a quota of a day, not of a minute.
    LONGEST_WAIT_S: ClassVar[float] = 90.0
    FIRST_WAIT_S: ClassVar[float] = 1.0

    def __init__(self, client: ChatClient) -> None:
        self._client = MeteredChat(client)
        self._stopped: NotAskedError | None = None

    async def chat(
        self,
        model: str,
        messages: list[ChatMessage],
        temperature: float,
        max_tokens: int,
    ) -> ChatReply:
        for attempt in range(1, self.ATTEMPTS + 1):
            if self._stopped is not None:
                raise self._stopped
            try:
                return await self._client.chat(model, messages, temperature, max_tokens)
            except SpentError as error:
                self._stopped = error
                raise
            except Exception as error:
                if not self._nobody_asked(error):
                    raise
                wait = self._wait(error, attempt)
                if wait is None or attempt == self.ATTEMPTS:
                    self._stopped = NotAskedError(self.reason(error))
                    raise self._stopped from error
            await asyncio.sleep(wait)
        raise AssertionError("unreachable")

    @classmethod
    def _nobody_asked(cls, error: Exception) -> bool:
        if isinstance(error, httpx.HTTPStatusError):
            return error.response.status_code in cls.BUSY | cls.REFUSED
        if isinstance(error, httpx.ReadTimeout):
            return False  # the model had the question and was too slow
        return isinstance(
            error, httpx.TransportError | StreamFailedError | ConnectionError
        )

    @classmethod
    def _wait(cls, error: Exception, attempt: int) -> float | None:
        """Seconds until the next try; None: another try does not help."""
        backoff = cls.FIRST_WAIT_S * 2 ** (attempt - 1)
        if not isinstance(error, httpx.HTTPStatusError):
            return backoff
        if error.response.status_code in cls.REFUSED:
            return None
        try:
            told = float(error.response.headers["Retry-After"])
        except (KeyError, ValueError):
            return backoff
        return max(told, backoff) if told <= cls.LONGEST_WAIT_S else None

    @staticmethod
    def reason(error: Exception) -> str:
        """The message of the gateway, else the kind of the error."""
        if isinstance(error, httpx.HTTPStatusError):
            try:
                return str(error.response.json()["error"]["message"])
            except (ValueError, KeyError, TypeError, httpx.ResponseNotRead):
                return f"HTTP {error.response.status_code}"
        return f"{type(error).__name__}: {error}"
