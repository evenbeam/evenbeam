"""The rules an uploaded file must pass before it is stored."""

import csv
import io
import json
from typing import Any, ClassVar

from evenbeam.errors import InvalidInputError
from evenbeam.json_depth import JsonDepth
from evenbeam.uploads.guard import UploadGuard
from evenbeam.uploads.reader import UploadReader

from .models import AssetKind, CheckedFile, MediaType
from .word import WordDocument


class UploadRules:
    """Size, encoding and shape of datasets and corpora.

    A failed rule raises InvalidInputError with the line number, so the
    user can find the bad row in an editor. Content that is not the named
    kind of file (an archive, a program, a pickle, a PDF with active
    content) raises UnsafeFileError (UploadGuard).
    """

    MAX_BYTES: ClassVar[int] = UploadReader.MAX_BYTES
    MAX_ROWS: ClassVar[int] = 20_000
    PDF_MAGIC: ClassVar[bytes] = b"%PDF-"
    PDF_END: ClassVar[bytes] = b"%%EOF"
    SUFFIXES: ClassVar[dict[AssetKind, dict[str, MediaType]]] = {
        # A CSV becomes JSONL: one row, one question.
        AssetKind.DATASET: {".jsonl": MediaType.JSONL, ".csv": MediaType.JSONL},
        # Of a Word document only the text is stored.
        AssetKind.CORPUS: {
            ".pdf": MediaType.PDF,
            ".txt": MediaType.TXT,
            ".docx": MediaType.TXT,
        },
    }

    def __init__(self, guard: UploadGuard | None = None) -> None:
        self._guard = guard or UploadGuard()

    def check(
        self,
        kind: AssetKind,
        filename: str,
        content: bytes,
        required: list[str] | None = None,
    ) -> CheckedFile:
        media_type = self.media_type(kind, filename)
        if not content:
            raise InvalidInputError("the file is empty")
        if len(content) > self.MAX_BYTES:
            raise InvalidInputError(
                f"the file has {len(content)} bytes. The limit is {self.MAX_BYTES}"
            )
        if filename.lower().endswith(".docx"):
            content = WordDocument.text(content).encode("utf-8")
        if media_type is MediaType.PDF and not content.startswith(self.PDF_MAGIC):
            raise InvalidInputError("the file is not a PDF document")
        self._guard.check(content, media_type)
        if media_type is MediaType.PDF and self.PDF_END not in content[-2048:]:
            raise InvalidInputError("the PDF is not complete: its end is missing")
        if filename.lower().endswith(".csv"):
            return self.check_rows(self.parse_csv(content), required)
        if media_type is MediaType.JSONL:
            return self.check_rows(self.parse_jsonl(content), required, content)
        if media_type is MediaType.TXT:
            self.decode(content)
        return CheckedFile(media_type=media_type, content=content, rows=None, fields=[])

    def check_rows(
        self,
        rows: list[dict[str, Any]],
        required: list[str] | None = None,
        content: bytes | None = None,
    ) -> CheckedFile:
        """Rows as one JSONL file; ``content`` when the rows came from one."""
        if not rows:
            raise InvalidInputError("the dataset has no rows")
        if len(rows) > self.MAX_ROWS:
            raise InvalidInputError(
                f"the dataset has {len(rows)} rows. The limit is {self.MAX_ROWS}"
            )
        for index, row in enumerate(rows, start=1):
            if not isinstance(row, dict):
                raise InvalidInputError(f"row {index} is not a JSON object")
            missing = [name for name in required or [] if name not in row]
            if missing:
                raise InvalidInputError(
                    f"row {index} has no field {', '.join(missing)}",
                    details=[{"row": index, "missing": missing}],
                )
        self._check_ids(rows)
        if content is None:
            content = self.to_jsonl(rows)
            if len(content) > self.MAX_BYTES:
                raise InvalidInputError(f"the dataset is over {self.MAX_BYTES} bytes")
        return CheckedFile(
            media_type=MediaType.JSONL,
            content=content,
            rows=len(rows),
            fields=self.common_fields(rows),
        )

    @staticmethod
    def _check_ids(rows: list[dict[str, Any]]) -> None:
        """Two rows with one id would count as one question."""
        seen: dict[str, int] = {}
        for index, row in enumerate(rows, start=1):
            if row.get("id") is None:
                continue
            first = seen.setdefault(str(row["id"]), index)
            if first != index:
                raise InvalidInputError(
                    f"rows {first} and {index} have the same id '{row['id']}'",
                    details=[{"row": index, "id": str(row["id"])}],
                )

    def media_type(self, kind: AssetKind, filename: str) -> MediaType:
        allowed = self.SUFFIXES[kind]
        suffix = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
        if suffix not in allowed:
            raise InvalidInputError(
                f"a {kind.value} must be a {' or '.join(sorted(allowed))} file"
            )
        return allowed[suffix]

    def parse_jsonl(self, content: bytes) -> list[dict[str, Any]]:
        rows = []
        for number, line in enumerate(self.decode(content).splitlines(), start=1):
            if not line.strip():
                continue
            try:
                rows.append(JsonDepth.loads(line))
            except json.JSONDecodeError as error:
                raise InvalidInputError(
                    f"line {number} is not valid JSON: {error.msg}",
                    details=[{"line": number}],
                ) from None
            except InvalidInputError as error:
                raise InvalidInputError(
                    f"line {number}: {error}", details=[{"line": number}]
                ) from None
        return rows

    def parse_csv(self, content: bytes) -> list[dict[str, Any]]:
        """The first line has the field names. Excel in Turkish and German
        writes ``;`` between the columns."""
        text = self.decode(content)
        first = text.splitlines()[0] if text.strip() else ""
        mark = max(",;\t", key=first.count)
        reader = csv.DictReader(io.StringIO(text, newline=""), delimiter=mark)
        names = [(name or "").strip() for name in reader.fieldnames or []]
        if not all(names) or len(set(names)) != len(names):
            raise InvalidInputError(
                "the first line of the CSV must have a different name for each column"
            )
        reader.fieldnames = names
        rows = []
        for row in reader:
            if None in row or None in row.values():
                raise InvalidInputError(
                    f"line {reader.line_num} does not have {len(names)} columns",
                    details=[{"line": reader.line_num}],
                )
            rows.append(dict(row))
        return rows

    @staticmethod
    def decode(content: bytes) -> str:
        try:
            # Windows programs put a mark before the first line.
            return content.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise InvalidInputError("the file is not UTF-8 text") from None

    @staticmethod
    def to_jsonl(rows: list[dict[str, Any]]) -> bytes:
        lines = (json.dumps(row, ensure_ascii=False) for row in rows)
        return ("\n".join(lines) + "\n").encode("utf-8")

    @staticmethod
    def common_fields(rows: list[dict[str, Any]]) -> list[str]:
        """Keys of the first row that every row has, in the first row's order."""
        keys = list(rows[0])
        for row in rows[1:]:
            keys = [key for key in keys if key in row]
        return keys
