from __future__ import annotations

from io import BytesIO
from pathlib import Path

from docling_core.types.doc import DocItemLabel, GroupLabel

from pro.ledin.docling_ebook import EbookConverter

from .helpers import make_epub, make_fb2


def test_fb2_converts_to_native_docling_document(tmp_path: Path) -> None:
    source = tmp_path / "book.fb2"
    make_fb2(source)
    result = EbookConverter().convert(source)
    document = result.document
    markdown = document.export_to_markdown(image_mode="embedded")

    assert result.source_format == "fb2"
    assert document.name == "Docling Book"
    assert document.origin is not None and document.origin.filename == "book.fb2"
    assert any(group.label == GroupLabel.CHAPTER for group in document.groups)
    assert any(item.label == DocItemLabel.TABLE for item in document.tables)
    assert len(document.pictures) >= 1
    assert "# Docling Book" in markdown
    assert "# Chapter One" in markdown
    assert "**bold**" in markdown
    assert "[^n1]" in markdown
    assert "[^n1]: Footnote text." in markdown
    assert "Line one" in markdown and "Line two" in markdown
    faithful = result.export_to_markdown(image_mode="embedded")
    assert "> Quote" in faithful
    assert "Hello **bold** [^n1]." in faithful
    assert "&gt;" not in faithful


def test_epub_and_stream_conversion(tmp_path: Path) -> None:
    source = tmp_path / "book.epub"
    make_epub(source)
    path_result = EbookConverter().convert(source)
    stream_result = EbookConverter().convert(BytesIO(source.read_bytes()), filename="stream.epub")
    assert path_result.source_format == "epub"
    assert stream_result.source is None
    assert "EPUB Docling" in stream_result.document.export_to_markdown()


def test_skip_images_produces_no_pictures(tmp_path: Path) -> None:
    source = tmp_path / "book.fb2"
    make_fb2(source)
    result = EbookConverter(image_mode="skip").convert(source)
    assert not result.document.pictures
