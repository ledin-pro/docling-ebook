from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

from .backend import EbookDocumentBackend
from .converter import EbookConverter, convert_ebook
from .mapper import to_docling_document
from .options import EbookBackendOptions
from .ocr import (
    DEFAULT_OCR_MAX_ATTEMPTS,
    DEFAULT_OCR_TIMEOUT,
    OcrAttemptsExhaustedError,
    OcrCallback,
    OcrCallbackFactory,
    OcrCallbackFactoryContext,
    OcrCallbackLoadError,
    OcrCallbackProtocolError,
    OcrCheckpointError,
    OcrCheckpointMismatchError,
    OcrConfigurationError,
    OcrError,
    OcrImageRequest,
    OcrImageResult,
    OcrLockError,
    OcrPermanentError,
    ProLedinOcrCallback,
    load_json_config,
    load_ocr_callback,
)
from .ocr_transform import OcrTransformResult, document_for_public_export, inspect_ocr_checkpoint, transform_pictures_with_ocr
from .result import EbookConversionResult

try:
    __version__ = version("pro-ledin-docling-ebook")
except PackageNotFoundError:
    __version__ = "0.2.0"

__all__ = [
    "__version__",
    "EbookBackendOptions",
    "EbookConversionResult",
    "EbookConverter",
    "EbookDocumentBackend",
    "DEFAULT_OCR_MAX_ATTEMPTS",
    "DEFAULT_OCR_TIMEOUT",
    "OcrAttemptsExhaustedError",
    "OcrCallback",
    "OcrCallbackFactory",
    "OcrCallbackFactoryContext",
    "OcrCallbackLoadError",
    "OcrCallbackProtocolError",
    "OcrCheckpointError",
    "OcrCheckpointMismatchError",
    "OcrConfigurationError",
    "OcrError",
    "OcrImageRequest",
    "OcrImageResult",
    "OcrLockError",
    "OcrPermanentError",
    "OcrTransformResult",
    "ProLedinOcrCallback",
    "convert_ebook",
    "document_for_public_export",
    "inspect_ocr_checkpoint",
    "load_json_config",
    "load_ocr_callback",
    "to_docling_document",
    "transform_pictures_with_ocr",
]
