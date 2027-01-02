"""A Word document as a corpus."""

import io
import zipfile

import pytest

from evenbeam.assets.checks import UploadRules
from evenbeam.assets.models import AssetKind, MediaType
from evenbeam.errors import InvalidInputError


class WordFile:
    SPACE = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"

    @classmethod
    def of(cls, body: str, before: str = "") -> bytes:
        xml = (
            f'{before}<w:document xmlns:w="{cls.SPACE}"><w:body>{body}'
            "</w:body></w:document>"
        )
        return cls.archive("word/document.xml", xml)

    @staticmethod
    def archive(name: str, text: str) -> bytes:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(name, text)
        return buffer.getvalue()


class TestWordDocument:
    TEXT = "<w:p><w:r><w:t>{0}</w:t></w:r></w:p>"

    def check(self, content: bytes):
        return UploadRules().check(AssetKind.CORPUS, "Kurallar.DOCX", content)

    def test_paragraphs_and_tables_become_text(self):
        cells = "".join(
            f"<w:tc>{self.TEXT.format(text)}</w:tc>" for text in ("İade", "14 gün")
        )
        body = self.TEXT.format("Kurallar") + f"<w:tbl><w:tr>{cells}</w:tr></w:tbl>"
        checked = self.check(WordFile.of(body))
        assert checked.media_type is MediaType.TXT
        assert checked.content.decode() == "Kurallar\n\nİade | 14 gün\n"

    @pytest.mark.parametrize(
        "content",
        [
            b"hello",
            WordFile.archive("other.xml", "<a/>"),
            WordFile.archive("word/document.xml", "<a>"),
            WordFile.of("", before='<!DOCTYPE x [<!ENTITY a "b">]>'),
        ],
    )
    def test_another_file_is_refused(self, content):
        with pytest.raises(InvalidInputError, match="not a Word document"):
            self.check(content)

    def test_a_document_without_text_is_refused(self):
        with pytest.raises(InvalidInputError, match="no text"):
            self.check(WordFile.of("<w:p/>"))
