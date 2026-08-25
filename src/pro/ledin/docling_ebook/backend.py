from __future__ import annotations

import os
import tempfile
from io import BytesIO
from pathlib import Path

from docling.backend.abstract_backend import DeclarativeDocumentBackend
from docling.datamodel.base_models import InputFormat
from pro.ledin.ebook_import import ParsedBook, parse_book

from .mapper import to_docling_document
from .options import EbookBackendOptions


class EbookDocumentBackend(DeclarativeDocumentBackend):
    def __init__(self, in_doc, path_or_stream: BytesIO | Path, options: EbookBackendOptions | None = None) -> None:
        resolved_options = options or EbookBackendOptions()
        super().__init__(in_doc, path_or_stream, resolved_options)
        self.options = resolved_options
        self._temporary_path: Path | None = None
        self.parsed_book: ParsedBook | None = resolved_options.parsed_book
        self.warnings: tuple[str, ...] = ()
        self.valid = True
        try:
            if self.parsed_book is None:
                source = self._source_path(path_or_stream)
                self.parsed_book = parse_book(source, image_mode=resolved_options.source_image_mode, mobi_backend=resolved_options.mobi_backend)
        except Exception:
            self.valid = False
            self.unload()
            raise

    def _source_path(self, source: BytesIO | Path) -> Path:
        if isinstance(source, Path):
            return source
        data = source.getvalue()
        if len(data) > self.options.max_stream_bytes:
            raise ValueError(f"Ebook stream exceeds {self.options.max_stream_bytes} bytes")
        suffixes = Path(self.file.name or "book.epub").suffixes
        suffix = "".join(suffixes[-2:]) if suffixes[-2:] == [".fb2", ".zip"] else (suffixes[-1] if suffixes else ".epub")
        descriptor, name = tempfile.mkstemp(prefix="docling-ebook-", suffix=suffix)
        os.close(descriptor)
        self._temporary_path = Path(name)
        self._temporary_path.write_bytes(data)
        return self._temporary_path

    def is_valid(self) -> bool:
        return self.valid and self.parsed_book is not None

    @classmethod
    def supports_pagination(cls) -> bool:
        return False

    @classmethod
    def supported_formats(cls) -> set[InputFormat]:
        return {InputFormat.EPUB}

    def convert(self):
        if self.parsed_book is None:
            raise RuntimeError("Ebook backend has no parsed book")
        document, warnings = to_docling_document(
            self.parsed_book,
            self.file.name or "book",
            self.document_hash,
            include_metadata=self.options.include_metadata,
            include_cover=self.options.include_cover,
            footnote_mode=self.options.footnote_mode,
        )
        self.warnings = warnings
        if isinstance(self.options.warning_sink, list):
            self.options.warning_sink.extend(warnings)
        return document

    def unload(self) -> None:
        if self._temporary_path is not None:
            self._temporary_path.unlink(missing_ok=True)
            self._temporary_path = None
        super().unload()
