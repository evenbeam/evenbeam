"""Database errors as answers that a person can use."""

import logging
from typing import ClassVar

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DataError, DBAPIError, IntegrityError

from evenbeam.errors import ConflictError, InvalidInputError, StudioError

logger = logging.getLogger(__name__)


class BusyError(StudioError):
    """The database does not answer now, for example during its restart."""

    status = 503
    code = "busy"

    def __init__(self) -> None:
        super().__init__(
            "the server is busy or starts again. Try again in a few seconds",
            headers={"Retry-After": "3"},
        )


class DatabaseErrors:
    """Handlers for errors that no service expected. Without them a save at
    the same moment, or a number that is too large, answers 500."""

    TOO_LARGE: ClassVar[str] = (
        "a value is too large or has a character that is not text"
    )

    @classmethod
    async def handle(cls, _: Request, error: Exception) -> JSONResponse:
        answer = cls.answer(error)
        if isinstance(answer, BusyError):
            logger.warning("database: %s", error)
        return JSONResponse(
            status_code=answer.status, content=answer.to_body(), headers=answer.headers
        )

    @classmethod
    def answer(cls, error: Exception) -> StudioError:
        if isinstance(error, IntegrityError):
            return ConflictError(
                "somebody saved the same thing at the same moment. Load the page"
                " again and check"
            )
        if isinstance(error, DataError):
            return InvalidInputError(cls.TOO_LARGE)
        if isinstance(error, DBAPIError) and not cls._is_connection(error):
            # asyncpg reports a number or a text that does not fit like this.
            return InvalidInputError(cls.TOO_LARGE)
        return BusyError()

    @staticmethod
    def _is_connection(error: DBAPIError) -> bool:
        name = type(error.orig).__name__ if error.orig else ""
        return error.connection_invalidated or name in {
            "InterfaceError",
            "OperationalError",
        }

    @staticmethod
    async def handle_input(_: Request, error: RequestValidationError) -> JSONResponse:
        """One form for every error: ``{"error": {...}}``."""
        problems = [
            {
                "field": ".".join(str(part) for part in item["loc"][1:]),
                "problem": item["msg"],
            }
            for item in error.errors()
        ]
        first = problems[0]
        message = (
            f"{first['field']}: {first['problem']}"
            if first["field"]
            else first["problem"]
        )
        body = InvalidInputError(message, details=problems).to_body()
        # Clients of the first versions read ``detail``.
        body["detail"] = [
            {"loc": list(item["loc"]), "msg": item["msg"], "type": item["type"]}
            for item in error.errors()
        ]
        return JSONResponse(status_code=422, content=body)
