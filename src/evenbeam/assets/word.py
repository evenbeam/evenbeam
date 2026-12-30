"""The text of a Word document."""

import io
import zipfile
import zlib
from collections.abc import Iterator
from typing import ClassVar
from xml.etree import ElementTree

from evenbeam.errors import InvalidInputError


class WordDocument:
    """Reads the paragraphs and the tables of a DOCX file. Only the text
    stays: macros, pictures and links do not reach the store."""

    BODY: ClassVar[str] = "word/document.xml"
    SPACE: ClassVar[str] = (
        "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    )
    # A small archive can become very large.
    MAX_XML: ClassVar[int] = 50_000_000
    BROKEN: ClassVar[str] = "the file is not a Word document (.docx)"

    @classmethod
    def text(cls, content: bytes) -> str:
        try:
            root = ElementTree.fromstring(cls._body(content))
        except (ElementTree.ParseError, RecursionError):
            raise InvalidInputError(cls.BROKEN) from None
        lines = [line for line in cls._lines(root) if line.strip()]
        if not lines:
            raise InvalidInputError("the Word document has no text")
        return "\n\n".join(lines) + "\n"

    @classmethod
    def _body(cls, content: bytes) -> bytes:
        try:
            with (
                zipfile.ZipFile(io.BytesIO(content)) as archive,
                archive.open(cls.BODY) as part,
            ):
                xml = part.read(cls.MAX_XML + 1)
        except (zipfile.BadZipFile, KeyError, RuntimeError, OSError, EOFError):
            raise InvalidInputError(cls.BROKEN) from None
        except (zlib.error, NotImplementedError):
            raise InvalidInputError(cls.BROKEN) from None
        if len(xml) > cls.MAX_XML:
            raise InvalidInputError("the Word document has too much text")
        # Word writes no DOCTYPE. One could define texts that grow or point
        # to other files. UTF-16 would hide it from this check.
        if b"<!DOCTYPE" in xml or b"\0" in xml:
            raise InvalidInputError(cls.BROKEN)
        return xml

    @classmethod
    def _lines(cls, element: ElementTree.Element) -> Iterator[str]:
        """One line for each paragraph, and one for each row of a table."""
        for child in element:
            if child.tag == f"{cls.SPACE}p":
                yield cls._paragraph(child)
            elif child.tag == f"{cls.SPACE}tr":
                cells = (
                    " ".join(line for line in cls._lines(cell) if line.strip())
                    for cell in child.iter(f"{cls.SPACE}tc")
                )
                yield " | ".join(cells)
            else:
                yield from cls._lines(child)

    @classmethod
    def _paragraph(cls, paragraph: ElementTree.Element) -> str:
        marks = {
            f"{cls.SPACE}tab": "\t",
            f"{cls.SPACE}br": "\n",
            f"{cls.SPACE}cr": "\n",
        }
        return "".join(
            (
                (part.text or "")
                if part.tag == f"{cls.SPACE}t"
                else marks.get(part.tag, "")
            )
            for part in paragraph.iter()
        )
