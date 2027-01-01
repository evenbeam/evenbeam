"""Errors of the service clients."""


class StreamFailedError(RuntimeError):
    """The provider failed during a streamed answer: the gateway ended the
    stream with ``finish_reason: "error"``."""

    def __init__(self, model: str) -> None:
        super().__init__(f"the provider of model '{model}' failed during the answer")
        self.model = model


class NotAskedError(RuntimeError):
    """The model did not get the question: a full quota, a rate limit, a
    refused key or a lost connection. It says nothing about the model."""


class SpentError(NotAskedError):
    """The daily limit of the project or of the person has no room for the
    call, so it was not made. ``instead``: the model that an admin chose for
    this case."""

    def __init__(self, message: str, instead: str | None = None) -> None:
        super().__init__(message)
        self.instead = instead


class LabCallError(RuntimeError):
    """A lab did not answer, or answered with an error status."""

    def __init__(self, lab: str, path: str, reason: str) -> None:
        super().__init__(f"{lab} lab {path}: {reason}")
        self.lab = lab
        self.path = path
