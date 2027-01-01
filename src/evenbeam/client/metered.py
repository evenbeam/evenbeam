"""Chat calls that ask the daily limits first."""

from typing import TYPE_CHECKING, ClassVar

from .models import ChatMessage, ChatReply
from .spending import Spending

if TYPE_CHECKING:
    from .patient import ChatClient


class MeteredChat:
    """Keeps room for the longest possible answer, asks, then counts the real
    use. So the last tokens of a day cannot be overspent, and the count is
    live."""

    # A token has about 4 characters in English and 2.5 in Turkish. Two is on
    # the safe side.
    CHARS_PER_TOKEN: ClassVar[int] = 2
    PER_MESSAGE: ClassVar[int] = 16

    def __init__(self, client: "ChatClient") -> None:
        self._client = client

    @classmethod
    def most(cls, messages: list[ChatMessage], max_tokens: int) -> int:
        """The most tokens that the call can use."""
        asked = sum(
            len(message.content) // cls.CHARS_PER_TOKEN + cls.PER_MESSAGE
            for message in messages
        )
        return asked + max_tokens

    async def chat(
        self,
        model: str,
        messages: list[ChatMessage],
        temperature: float,
        max_tokens: int,
    ) -> ChatReply:
        spending = Spending.now()
        if spending is None:
            return await self._client.chat(model, messages, temperature, max_tokens)
        spender, meter = spending
        held = await meter.hold(spender, 1, self.most(messages, max_tokens))
        calls = tokens = 0
        try:
            reply = await self._client.chat(model, messages, temperature, max_tokens)
            calls = 1
            tokens = (reply.prompt_tokens or 0) + (reply.completion_tokens or 0)
            return reply
        finally:
            await meter.settle(held, spender, calls, tokens)
