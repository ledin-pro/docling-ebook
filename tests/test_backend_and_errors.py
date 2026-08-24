from __future__ import annotations

import os
from io import BytesIO
from pathlib import Path

import pytest
from docling.datamodel.base_models import InputFormat
from docling.datamodel.document import InputDocument

from pro.ledin.docling_ebook import EbookBackendOptions, EbookConverter, EbookDocumentBackend, convert_ebook
from pro.ledin.ebook_import import mobi

from .helpers import make_epub, make_fake_mobitool


def test_backend_stream_materialization_and_cleanup(tmp_path: Path) -> None:
    source = tmp_path / "book.epub"
    make_epub(source)
    stream = BytesIO(source.read_bytes())
    in_doc = InputDocument(path_or_stream=stream, format=InputFormat.EPUB, backend=EbookDocumentBackend, backend_options=EbookBackendOptions(), filename="stream.epub")
    backend = in_doc._backend
    assert backend is not None and backend.is_valid()
    temporary = backend._temporary_path
    assert temporary is not None and temporary.is_file()
    assert backend.convert().name == "EPUB Docling"
    backend.unload()
    assert not temporary.exists()


def test_converter_stream_validation() -> None:
    converter = EbookConverter(max_stream_bytes=2)
    with pytest.raises(ValueError, match="exceeds"):
        converter.convert(BytesIO(b"long"), filename="book.fb2")
    with pytest.raises(ValueError, match="filename"):
        EbookConverter().convert(BytesIO(b"x"))

    class TextStream:
        def read(self):
            return "not bytes"

    with pytest.raises(TypeError, match="bytes"):
        EbookConverter().convert(TextStream(), filename="book.fb2")


def test_convert_helper_and_fake_mobitool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tools = tmp_path / "tools"
    tools.mkdir()
    epub = tmp_path / "source.epub"
    make_epub(epub)
    make_fake_mobitool(tools, epub)
    monkeypatch.setenv("PATH", str(tools) + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.setattr(mobi, "MACOS_CALIBRE", tmp_path / "missing-calibre")
    source = tmp_path / "book.mobi"
    source.write_bytes(b"mobi")
    result = convert_ebook(source, mobi_backend="mobitool")
    assert result.source_format == "mobi"
    assert result.conversion and result.conversion["backend"] == "mobitool"
    assert "EPUB Docling" in result.document.export_to_markdown()


def test_backend_supported_format_sentinel() -> None:
    assert EbookDocumentBackend.supported_formats() == {InputFormat.EPUB}
    assert EbookDocumentBackend.supports_pagination() is False


def test_backend_rejects_oversized_stream_and_missing_book(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="exceeds"):
        InputDocument(
            path_or_stream=BytesIO(b"large"),
            format=InputFormat.EPUB,
            backend=EbookDocumentBackend,
            backend_options=EbookBackendOptions(max_stream_bytes=1),
            filename="book.epub",
        )

    source = tmp_path / "book.epub"
    make_epub(source)
    in_doc = InputDocument(path_or_stream=source, format=InputFormat.EPUB, backend=EbookDocumentBackend, backend_options=EbookBackendOptions(), filename=source.name)
    backend = in_doc._backend
    assert backend is not None
    backend.parsed_book = None
    with pytest.raises(RuntimeError, match="no parsed book"):
        backend.convert()
    backend.unload()
