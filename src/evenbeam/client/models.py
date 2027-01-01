"""Models of the gateway client."""

from pydantic import BaseModel


class ChatMessage(BaseModel):
    role: str
    content: str


class ChatReply(BaseModel):
    output: str
    latency_s: float
    # Seconds to the first token of a streamed answer; None when unknown.
    ttft_s: float | None = None
    # Seconds until a cold model was in memory; not in the two times above.
    load_s: float = 0.0
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    # The answer reached ``max_tokens``: its end is missing.
    cut: bool = False
    # The model that answered when the limit of the asked one was used up.
    instead: str | None = None


class LabStatus(BaseModel):
    name: str
    # The compose profile that starts the lab (make up STACK=...).
    profile: str
    # False: the lab does not run in this deployment; the UI hides it.
    installed: bool
    healthy: bool
    # An admin turned the lab off in the app.
    off: bool = False
