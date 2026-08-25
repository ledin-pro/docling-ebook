from __future__ import annotations

import hashlib
import os
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import BinaryIO, Iterator

from docling.datamodel.base_models import InputFormat
from pro.ledin.ebook_import import parse_book

from .backend import EbookDocumentBackend
from .options import EbookBackendOptions
from .result import EbookConversionResult


class EbookConverter:
    def __init__(self, *, source_image_mode: str = "import", mobi_backend: str = "auto", include_cover: bool = True, include_metadata: bool = True, footnote_mode: str = "native", max_stream_bytes: int = 100 * 1024 * 1024):
        self.options = EbookBackendOptions(
            source_image_mode=source_image_mode,
            mobi_backend=mobi_backend,
            include_cover=include_cover,
            include_metadata=include_metadata,
            footnote_mode=footnote_mode,
            max_stream_bytes=max_stream_bytes,
        )

    def convert(self, source: str | Path | BytesIO | BinaryIO, *, filename: str | None = None) -> EbookConversionResult:
        with self._materialize(source, filename) as path:
            parsed = parse_book(path, image_mode=self.options.source_image_mode, mobi_backend=self.options.mobi_backend)
            warning_sink: list[str] = []
            options = self.options.model_copy(update={"parsed_book": parsed, "warning_sink": warning_sink})
            context = _BackendInput(path, hashlib.sha256(path.read_bytes()).hexdigest(), InputFormat.EPUB, filename or path.name)
            backend = EbookDocumentBackend(context, path, options)
            try:
                document = backend.convert()
            finally:
                backend.unload()
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            warnings = tuple(warning_sink) or tuple(parsed.warnings)
            return EbookConversionResult(document, path if isinstance(source, (str, Path)) else None, parsed.format, parsed.metadata, warnings, parsed.conversion, digest, parsed)

    @contextmanager
    def _materialize(self, source: str | Path | BytesIO | BinaryIO, filename: str | None) -> Iterator[Path]:
        if isinstance(source, (str, Path)):
            yield Path(source).expanduser().resolve()
            return
        data = source.getvalue() if isinstance(source, BytesIO) else source.read()
        if not isinstance(data, bytes):
            raise TypeError("Ebook stream must return bytes")
        if len(data) > self.options.max_stream_bytes:
            raise ValueError(f"Ebook stream exceeds {self.options.max_stream_bytes} bytes")
        if not filename:
            raise ValueError("filename is required for ebook streams")
        suffixes = Path(filename).suffixes
        suffix = "".join(suffixes[-2:]) if suffixes[-2:] == [".fb2", ".zip"] else (suffixes[-1] if suffixes else "")
        descriptor, name = tempfile.mkstemp(prefix="docling-ebook-source-", suffix=suffix)
        os.close(descriptor)
        path = Path(name)
        try:
            path.write_bytes(data)
            yield path
        finally:
            path.unlink(missing_ok=True)


def convert_ebook(source: str | Path | BytesIO | BinaryIO, **kwargs) -> EbookConversionResult:
    filename = kwargs.pop("filename", None)
    return EbookConverter(**kwargs).convert(source, filename=filename)


@dataclass(frozen=True)
class _BackendInput:
    source: Path
    document_hash: str
    format: InputFormat
    filename: str

    @property
    def file(self) -> Path:
        return self.source.with_name(self.filename)
