from __future__ import annotations

from io import BytesIO

import pytest
from docling_core.types.doc import DocItemLabel, GroupLabel
from pro.ledin.ebook_import import (
    CodeBlock,
    Emphasis,
    EmptyLine,
    FootnoteDefinition,
    FootnoteRef,
    Group,
    HardBreak,
    Heading,
    ImageBlock,
    ImageInline,
    InlineCode,
    Link,
    ListBlock,
    ListItem,
    Paragraph,
    ParsedAsset,
    ParsedBook,
    ParsedChapter,
    Poem,
    Quote,
    Stanza,
    Strike,
    Strong,
    Subscript,
    Superscript,
    Table,
    TableCell,
    TableRow,
    Text,
    Verse,
)

from pro.ledin.docling_ebook.mapper import DoclingMapper, _href, to_docling_document

from .helpers import png_bytes


def rich_book(*, corrupt_image: bool = False) -> ParsedBook:
    image_data = b"bad image" if corrupt_image else png_bytes()
    image = ImageInline("cover", "cover.png", "Cover", role="cover")
    blocks = (
        Heading(2, (Text("Section"),)),
        Paragraph((
            Text("plain "),
            Strong((Text("bold"),)),
            Emphasis((Text("italic"),)),
            Strike((Text("strike"),)),
            InlineCode("code"),
            Subscript((Text("sub"),)),
            Superscript((Text("super"),)),
            Link((Text("external"),), "https://example.com"),
            Link((Text("internal"),), "chapter-two"),
            FootnoteRef("n1", "n1"),
            HardBreak(),
            ImageInline("cover", "cover.png", "Inline"),
        )),
        Group("section", (Paragraph((Text("Nested"),)),), (Text("Nested section"),), 3),
        Quote((Paragraph((Text("Quoted"),)),), "epigraph", (Text("Author"),)),
        Poem((Text("Poem"),), (Stanza((Verse((Text("One"),)), Verse((Text("Two"),)))),), (Text("Poet"),), 3),
        Table((TableRow((TableCell((Text("H"),), header=True, colspan=2),)), TableRow((TableCell((Text("Value"),), rowspan=2),)))),
        ImageBlock(image),
        CodeBlock("print('x')", "python"),
        FootnoteDefinition("n1", "n1", (Paragraph((Text("Footnote"),)),)),
        ListBlock((ListItem((Text("First"),)), ListItem((Text("Second"),))), ordered=True),
        EmptyLine(),
    )
    return ParsedBook(
        "fb2",
        {
            "title": "Rich Book",
            "authors": ["Author"],
            "language": "en",
            "year": "2026",
            "publisher": "Publisher",
            "description": "Description",
            "isbn": "123",
            "identifiers": ["id"],
            "series": "Series",
        },
        [ParsedChapter("Chapter", "fb2:#chapter", blocks, ["cover"], ["cover.png"])],
        {"cover": ParsedAsset("cover", "cover.png", "image/png", image_data)},
        [],
        "media/cover.png",
    )


def test_mapper_covers_native_docling_items() -> None:
    document, warnings = to_docling_document(rich_book(), "book.fb2", "0123456789abcdef" * 4)
    markdown = document.export_to_markdown(image_mode="embedded")
    assert not warnings
    assert any(group.label == GroupLabel.CHAPTER for group in document.groups)
    assert any(group.label == GroupLabel.INLINE for group in document.groups)
    assert any(item.label == DocItemLabel.TABLE for item in document.tables)
    assert any(item.label == DocItemLabel.CODE for item in document.texts)
    assert any(item.label == DocItemLabel.FOOTNOTE for item in document.texts)
    assert len(document.pictures) >= 1
    assert "bold" in markdown and "italic" in markdown
    assert "[^n1]" in markdown and "[^n1]: Footnote" in markdown
    table = document.tables[0].data.table_cells
    assert table[0].col_span == 2
    assert table[1].row_span == 2


def test_mapper_inline_footnotes_and_image_warnings() -> None:
    document, warnings = to_docling_document(rich_book(corrupt_image=True), "book.fb2", 1, footnote_mode="inline")
    markdown = document.export_to_markdown()
    assert any("Could not decode image" in warning for warning in warnings)
    assert "Note n1: Footnote" in markdown
    assert "[^n1]" not in markdown


def test_result_markdown_image_modes(tmp_path) -> None:
    from pro.ledin.docling_ebook.result import EbookConversionResult

    book = rich_book()
    document, _ = to_docling_document(book, "book.fb2", 1)
    result = EbookConversionResult(document, None, "fb2", book.metadata, (), None, "0" * 64, book)
    assert "<!-- image -->" not in result.export_to_markdown()
    artifacts = tmp_path / "assets"
    markdown = result.export_referenced_markdown(artifacts)
    assert "assets/cover.png" in markdown
    assert (artifacts / "cover.png").is_file()
    result.save_as_markdown(tmp_path / "plain.md")
    result.save_as_referenced_markdown(tmp_path / "referenced.md")
    assert (tmp_path / "plain.md").is_file()
    assert (tmp_path / "referenced_artifacts" / "cover.png").is_file()


def test_mapper_missing_asset_and_optional_metadata_cover() -> None:
    book = rich_book()
    book.assets.clear()
    document, warnings = to_docling_document(book, "book.fb2", 1, include_metadata=False, include_cover=False)
    assert any("Missing image asset" in warning for warning in warnings)
    assert not document.pictures


def test_mapper_empty_optional_branches_and_href() -> None:
    book = rich_book()
    book.cover_image = "media/missing.png"
    book.chapters[0] = ParsedChapter(
        "Empty branches",
        "x",
        (
            Group("section", (Paragraph((Text("Nested"),)),)),
            Quote(()),
            Poem(stanzas=(Stanza((Verse((Text("Only"),)),)),)),
            ListBlock((ListItem((Text("One"),)),), ordered=False),
            ImageBlock(ImageInline("cover", "cover.png", caption=(Text("Caption"),), role="cover")),
            ImageBlock(ImageInline("cover", "cover.png", role="cover")),
        ),
    )
    document, warnings = to_docling_document(book, "book.fb2", 1, include_cover=False)
    assert not warnings
    assert not document.pictures
    assert _href("") is None
    assert str(_href("relative/path")) == "relative/path"
    assert _href("https://example.com") is not None


def test_plain_inline_serialization() -> None:
    nodes = (
        Text("text"),
        InlineCode("code"),
        FootnoteRef("note", "note"),
        HardBreak(),
        ImageInline("cover", "cover.png", "alt"),
        Strong((Text("strong"),)),
        Emphasis((Text("emphasis"),)),
        Strike((Text("strike"),)),
        Subscript((Text("sub"),)),
        Superscript((Text("super"),)),
        Link((Text("link"),), "target"),
    )
    assert DoclingMapper._plain(nodes) == "textcode[^note]\naltstrongemphasisstrikesubsuperlink"
