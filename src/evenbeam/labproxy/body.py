"""Reads the body of a lab call before its checks."""

import json
from pathlib import PurePath
from typing import Any, ClassVar

from starlette.datastructures import UploadFile
from starlette.requests import Request

from evenbeam.assets import MediaType
from evenbeam.errors import InvalidInputError
from evenbeam.uploads import UploadReader

from .models import LabBody, LabFile


class LabBodyReader:
    """The lab gets what the studio read, never the bytes of the browser: two
    readers can read the same bytes in two ways."""

    MAX_DEPTH: ClassVar[int] = 30
    FILE_TYPES: ClassVar[dict[str, MediaType]] = {
        ".pdf": MediaType.PDF,
        ".txt": MediaType.TXT,
        ".md": MediaType.TXT,
    }

    async def json(self, request: Request) -> LabBody:
        content = await request.body()
        if not content:
            return LabBody()
        try:
            payload = json.loads(content)
        except (ValueError, RecursionError) as error:
            raise InvalidInputError("the body of a lab call is JSON") from error
        if not isinstance(payload, dict):
            raise InvalidInputError("the body of a lab call is a JSON object")
        self._check_depth(payload)
        return LabBody(payload=payload)

    async def file(self, request: Request) -> LabBody:
        async with request.form(max_files=1, max_fields=1) as form:
            upload = form.get("file")
            if not isinstance(upload, UploadFile):
                raise InvalidInputError("send the document in the form field 'file'")
            name = PurePath(upload.filename or "").name
            media_type = self.FILE_TYPES.get(PurePath(name).suffix.lower())
            if media_type is None:
                known = ", ".join(sorted(self.FILE_TYPES))
                raise InvalidInputError(f"a document is one of {known}")
            content = await UploadReader.read(upload)
        return LabBody(file=LabFile(name=name, media_type=media_type, content=content))

    @classmethod
    def _check_depth(cls, payload: dict[str, Any]) -> None:
        level: list[Any] = [payload]
        for _ in range(cls.MAX_DEPTH):
            level = [
                item
                for value in level
                if isinstance(value, dict | list)
                for item in (value.values() if isinstance(value, dict) else value)
            ]
            if not level:
                return
        raise InvalidInputError("the JSON has too many levels")
