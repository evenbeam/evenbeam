"""Models of the lab proxy."""

from typing import Any

from pydantic import BaseModel

from evenbeam.assets import MediaType


class LabReply(BaseModel):
    """The answer of a lab, passed to the browser as it is."""

    status: int
    content: bytes
    media_type: str


class LabFile(BaseModel):
    name: str
    media_type: MediaType
    content: bytes


class LabBody(BaseModel):
    """A JSON object, one document, or nothing."""

    payload: dict[str, Any] | None = None
    file: LabFile | None = None
