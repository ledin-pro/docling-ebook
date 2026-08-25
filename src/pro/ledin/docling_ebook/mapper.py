from __future__ import annotations

from io import BytesIO
from pathlib import Path
import hashlib
from typing import Iterable

from PIL import Image as PILImage
from pydantic import AnyUrl

from docling_core.types.doc import (
    ContentLayer,
    DocItemLabel,
    DoclingDocument,
    DocumentOrigin,
    Formatting,
    GroupLabel,
    ImageRef,
    PictureMeta,
    Script,
    TableCell as DoclingTableCell,
    TableData,
)
from pro.ledin.ebook_import import (
    Block,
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
    Inline,
    InlineCode,
    Link,
    ListBlock,
    Paragraph,
    ParsedBook,
    Poem,
    Quote,
    Strike,
    Strong,
    Subscript,
    Superscript,
    Table,
    Text,
    render_markdown,
)


MIME_TYPES = {
    "epub": "application/epub+zip",
    "fb2": "application/xml",
    "mobi": "application/octet-stream",
    "azw": "application/octet-stream",
    "azw3": "application/octet-stream",
}


def _formatting(*, bold: bool = False, italic: bool = False, strike: bool = False, script: Script = Script.BASELINE) -> Formatting | None:
    if not any((bold, italic, strike, script != Script.BASELINE)):
        return None
    return Formatting(bold=bold, italic=italic, strikethrough=strike, script=script)


def _href(value: str):
    if not value:
        return None
    try:
        if "://" in value:
            return AnyUrl(value)
    except ValueError:
        pass
    return Path(value)


class DoclingMapper:
    def __init__(self, book: ParsedBook, filename: str, binary_hash: int, *, include_metadata: bool = True, include_cover: bool = True, footnote_mode: str = "native"):
        self.book = book
        self.filename = filename
        self.binary_hash = binary_hash
        self.include_metadata = include_metadata
        self.include_cover = include_cover
        self.footnote_mode = footnote_mode
        self.warnings = list(book.warnings)
        self._picture_occurrence_index = 0
        self.doc = DoclingDocument(
            name=book.metadata.get("title") or Path(filename).stem,
            origin=DocumentOrigin(
                filename=filename,
                mimetype=MIME_TYPES.get(book.format, "application/octet-stream"),
                binary_hash=int(binary_hash[:16], 16) if isinstance(binary_hash, str) else binary_hash,
            ),
        )

    def convert(self) -> DoclingDocument:
        title = self.book.metadata.get("title") or Path(self.filename).stem
        self.doc.add_title(text=title, parent=self.doc.body, content_layer=ContentLayer.BODY)
        if self.include_cover and self.book.cover_image:
            cover_filename = Path(self.book.cover_image).name
            cover = next((asset for asset in self.book.assets.values() if asset.filename == cover_filename), None)
            if cover is not None:
                self._add_picture(ImageInline(cover.source_id, cover.filename, role="cover"), self.doc.body)
        if self.include_metadata:
            self._add_metadata()
        for chapter in self.book.chapters:
            parent = self.doc.add_group(label=GroupLabel.CHAPTER, name=chapter.title, parent=self.doc.body)
            self.doc.add_heading(text=chapter.title, level=1, parent=parent)
            self._add_blocks(chapter.blocks, parent)
        return self.doc

    def _add_metadata(self) -> None:
        values = self.book.metadata
        fields = [
            ("Authors", ", ".join(values.get("authors", []))),
            ("Language", values.get("language", "")),
            ("Year", values.get("year", "")),
            ("Publisher", values.get("publisher", "")),
            ("ISBN", values.get("isbn", "")),
            ("Series", values.get("series", "")),
        ]
        for label, value in fields:
            if value:
                self.doc.add_text(label=DocItemLabel.TEXT, text=f"{label}: {value}", content_layer=ContentLayer.FURNITURE)

    def _add_blocks(self, blocks: Iterable[Block], parent) -> None:
        for block in blocks:
            if isinstance(block, Heading):
                self.doc.add_heading(text=self._plain(block.children), level=block.level, parent=parent)
            elif isinstance(block, Paragraph):
                self._add_inline_paragraph(block.children, parent)
            elif isinstance(block, Group):
                group = self.doc.add_group(label=GroupLabel.SECTION, name=self._plain(block.title) or block.kind, parent=parent)
                if block.title:
                    self.doc.add_heading(text=self._plain(block.title), level=block.heading_level, parent=group)
                self._add_blocks(block.children, group)
            elif isinstance(block, Quote):
                group = self.doc.add_group(label=GroupLabel.SECTION, name=block.kind, parent=parent)
                text = render_markdown(block.children).strip()
                if text:
                    self.doc.add_text(label=DocItemLabel.TEXT, text=text, parent=group)
                if block.attribution:
                    self.doc.add_text(label=DocItemLabel.TEXT, text=self._plain(block.attribution), parent=group)
            elif isinstance(block, Poem):
                group = self.doc.add_group(label=GroupLabel.SECTION, name="poem", parent=parent)
                if block.title:
                    self.doc.add_heading(text=self._plain(block.title), level=block.heading_level, parent=group)
                for stanza in block.stanzas:
                    text = "  \n".join(self._plain(verse.children) for verse in stanza.verses)
                    self.doc.add_text(label=DocItemLabel.TEXT, text=text, parent=group)
                if block.attribution:
                    self.doc.add_text(label=DocItemLabel.TEXT, text=self._plain(block.attribution), parent=group)
            elif isinstance(block, Table):
                self._add_table(block, parent)
            elif isinstance(block, ImageBlock):
                self._add_picture(block.image, parent)
            elif isinstance(block, CodeBlock):
                self.doc.add_code(text=block.value, parent=parent)
            elif isinstance(block, FootnoteDefinition):
                text = render_markdown(block.children).strip()
                if self.footnote_mode == "inline":
                    self.doc.add_text(label=DocItemLabel.TEXT, text=f"Note {block.label}: {text}", parent=parent)
                else:
                    self.doc.add_text(label=DocItemLabel.FOOTNOTE, text=f"[^{block.label}]: {text}", parent=parent)
            elif isinstance(block, ListBlock):
                group = self.doc.add_list_group(name="ordered" if block.ordered else "list", parent=parent)
                for index, item in enumerate(block.items, start=1):
                    self.doc.add_list_item(text=self._plain(item.children), enumerated=block.ordered, marker=f"{index}." if block.ordered else "-", parent=group)
            elif isinstance(block, EmptyLine):
                continue

    def _segments(self, nodes: Iterable[Inline], *, bold: bool = False, italic: bool = False, strike: bool = False, script: Script = Script.BASELINE):
        for node in nodes:
            if isinstance(node, Text):
                yield node.value, _formatting(bold=bold, italic=italic, strike=strike, script=script), None, None
            elif isinstance(node, Strong):
                yield from self._segments(node.children, bold=True, italic=italic, strike=strike, script=script)
            elif isinstance(node, Emphasis):
                yield from self._segments(node.children, bold=bold, italic=True, strike=strike, script=script)
            elif isinstance(node, Strike):
                yield from self._segments(node.children, bold=bold, italic=italic, strike=True, script=script)
            elif isinstance(node, Subscript):
                yield from self._segments(node.children, bold=bold, italic=italic, strike=strike, script=Script.SUB)
            elif isinstance(node, Superscript):
                yield from self._segments(node.children, bold=bold, italic=italic, strike=strike, script=Script.SUPER)
            elif isinstance(node, Link):
                for text, formatting, _, image in self._segments(node.children, bold=bold, italic=italic, strike=strike, script=script):
                    yield text, formatting, _href(node.href), image
            elif isinstance(node, InlineCode):
                yield f"`{node.value}`", _formatting(bold=bold, italic=italic, strike=strike, script=script), None, None
            elif isinstance(node, FootnoteRef):
                marker = f"[{node.label}]" if self.footnote_mode == "inline" else f"[^{node.label}]"
                yield marker, _formatting(bold=bold, italic=italic, strike=strike, script=script), None, None
            elif isinstance(node, HardBreak):
                yield "  \n", None, None, None
            elif isinstance(node, ImageInline):
                yield "", None, None, node

    def _add_inline_paragraph(self, nodes: tuple[Inline, ...], parent) -> None:
        segments = list(self._segments(nodes))
        if len(segments) == 1 and segments[0][3] is None:
            text, formatting, hyperlink, _ = segments[0]
            self.doc.add_text(label=DocItemLabel.TEXT, text=text, parent=parent, formatting=formatting, hyperlink=hyperlink)
            return
        group = self.doc.add_group(label=GroupLabel.INLINE, name="paragraph", parent=parent)
        for text, formatting, hyperlink, image in segments:
            if image is not None:
                self._add_picture(image, group)
            elif text:
                self.doc.add_text(label=DocItemLabel.TEXT, text=text, parent=group, formatting=formatting, hyperlink=hyperlink)

    def _add_table(self, table: Table, parent) -> None:
        cells: list[DoclingTableCell] = []
        num_cols = 0
        occupied: set[tuple[int, int]] = set()
        for row_index, row in enumerate(table.rows):
            col_index = 0
            for cell in row.cells:
                while (row_index, col_index) in occupied:
                    col_index += 1
                cells.append(
                    DoclingTableCell(
                        start_row_offset_idx=row_index,
                        end_row_offset_idx=row_index + cell.rowspan,
                        start_col_offset_idx=col_index,
                        end_col_offset_idx=col_index + cell.colspan,
                        row_span=cell.rowspan,
                        col_span=cell.colspan,
                        text=self._plain(cell.children),
                        column_header=cell.header,
                    )
                )
                for occupied_row in range(row_index, row_index + cell.rowspan):
                    for occupied_col in range(col_index, col_index + cell.colspan):
                        occupied.add((occupied_row, occupied_col))
                col_index += cell.colspan
            num_cols = max(num_cols, col_index)
        num_rows = max((cell.end_row_offset_idx for cell in cells), default=len(table.rows))
        self.doc.add_table(data=TableData(num_rows=num_rows, num_cols=num_cols, table_cells=cells), parent=parent)

    def _add_picture(self, image: ImageInline, parent) -> None:
        if image.role == "cover" and not self.include_cover:
            return
        asset = self.book.assets.get(image.source_id)
        if asset is None:
            self.warnings.append(f"Missing image asset: {image.source_id}")
            return
        try:
            with PILImage.open(BytesIO(asset.data)) as pil_image:
                pil_image.load()
                ref = ImageRef.from_pil(pil_image.copy(), dpi=72)
        except Exception as error:
            self.warnings.append(f"Could not decode image {image.source_id}: {error}")
            return
        self._picture_occurrence_index += 1
        asset_sha256 = hashlib.sha256(asset.data).hexdigest()
        occurrence_payload = "\0".join(
            (
                str(self.binary_hash),
                image.source_id,
                asset_sha256,
                image.role,
                str(self._picture_occurrence_index),
            )
        )
        occurrence_id = hashlib.sha256(occurrence_payload.encode("utf-8")).hexdigest()
        metadata = PictureMeta(
            **{
                "pro_ledin_docling_ebook__picture": {
                    "occurrence_id": occurrence_id,
                    "occurrence_index": self._picture_occurrence_index,
                    "asset_sha256": asset_sha256,
                    "source_id": image.source_id,
                    "filename": asset.filename,
                    "media_type": asset.media_type,
                    "role": image.role,
                }
            }
        )
        picture = self.doc.add_picture(image=ref, parent=parent)
        picture.meta = metadata
        caption = image.alt or self._plain(image.caption)
        if caption:
            self.doc.add_text(label=DocItemLabel.CAPTION, text=caption, parent=parent)

    @staticmethod
    def _plain(nodes: Iterable[Inline]) -> str:
        parts: list[str] = []
        for node in nodes:
            if isinstance(node, Text):
                parts.append(node.value)
            elif isinstance(node, InlineCode):
                parts.append(node.value)
            elif isinstance(node, FootnoteRef):
                parts.append(f"[^{node.label}]")
            elif isinstance(node, HardBreak):
                parts.append("\n")
            elif isinstance(node, ImageInline):
                parts.append(node.alt)
            elif isinstance(node, (Strong, Emphasis, Strike, Subscript, Superscript, Link)):
                parts.append(DoclingMapper._plain(node.children))
        return "".join(parts).strip()


def to_docling_document(book: ParsedBook, filename: str, binary_hash: int, *, include_metadata: bool = True, include_cover: bool = True, footnote_mode: str = "native") -> tuple[DoclingDocument, tuple[str, ...]]:
    mapper = DoclingMapper(book, filename, binary_hash, include_metadata=include_metadata, include_cover=include_cover, footnote_mode=footnote_mode)
    document = mapper.convert()
    return document, tuple(mapper.warnings)
