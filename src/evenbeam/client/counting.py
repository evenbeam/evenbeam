"""Counts the answers and tokens of the calls that it passes on."""

from .models import ChatMessage, ChatReply
from .patient import ChatClient


class CountingChat:
    """A flow can end after some of its steps. What those steps used counts
    in the daily limits all the same."""

    def __init__(self, client: ChatClient) -> None:
        self._client = client
        self.calls = 0
        self.tokens = 0

    async def chat(
        self,
        model: str,
        messages: list[ChatMessage],
        temperature: float,
        max_tokens: int,
    ) -> ChatReply:
        reply = await self._client.chat(model, messages, temperature, max_tokens)
        self.calls += 1
        self.tokens += (reply.prompt_tokens or 0) + (reply.completion_tokens or 0)
        return reply
