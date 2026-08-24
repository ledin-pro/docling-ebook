from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

from .backend import EbookDocumentBackend
from .converter import EbookConverter, convert_ebook
from .mapper import to_docling_document
from .options import EbookBackendOptions
from .result import EbookConversionResult

try:
    __version__ = version("pro-ledin-docling-ebook")
except PackageNotFoundError:
    __version__ = "0.1.0"

__all__ = [
    "__version__",
    "EbookBackendOptions",
    "EbookConversionResult",
    "EbookConverter",
    "EbookDocumentBackend",
    "convert_ebook",
    "to_docling_document",
]
