"""Uploaded .docx files are untrusted: their XML must not be able to expand entities."""

from __future__ import annotations

import zipfile
from io import BytesIO

import pytest

from auditmind_api.ingestion.application.exceptions import DocumentParsingError
from auditmind_api.ingestion.infrastructure.parsers import DocxParser

_NS = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def _docx(document_xml: str) -> bytes:
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("word/document.xml", document_xml)
    return buffer.getvalue()


def test_a_normal_docx_still_parses() -> None:
    xml = (
        f"<w:document {_NS}><w:body><w:p><w:r><w:t>Hello audit</w:t></w:r></w:p>"
        "</w:body></w:document>"
    )
    assert DocxParser().parse(_docx(xml)) == "Hello audit"


def test_entity_expansion_bomb_is_rejected() -> None:
    xml = (
        '<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol">'
        '<!ENTITY lol2 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">'
        '<!ENTITY lol3 "&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;">]>'
        f"<w:document {_NS}><w:body><w:p><w:r><w:t>&lol3;</w:t></w:r></w:p></w:body></w:document>"
    )
    with pytest.raises(DocumentParsingError):
        DocxParser().parse(_docx(xml))


def test_external_entity_cannot_read_local_files() -> None:
    xml = (
        '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        f"<w:document {_NS}><w:body><w:p><w:r><w:t>&xxe;</w:t></w:r></w:p></w:body></w:document>"
    )
    with pytest.raises(DocumentParsingError):
        DocxParser().parse(_docx(xml))
