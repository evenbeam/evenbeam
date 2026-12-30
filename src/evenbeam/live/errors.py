"""Errors of the live address."""

from evenbeam.errors import StudioError


class AgentBusyError(StudioError):
    """A provider or the document search does not answer now. Another try can
    work."""

    status = 503
    code = "agent_busy"


class AgentFailedError(StudioError):
    """A step of the agent failed with this question."""

    status = 502
    code = "agent_failed"
