from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import pytest
from docling_core.types.doc import DocItemLabel, DoclingDocument

from pro.ledin.docling_ebook import (
    EbookConverter,
    OcrAttemptsExhaustedError,
    OcrCallbackFactoryContext,
    OcrCallbackLoadError,
    OcrCallbackProtocolError,
    OcrCheckpointMismatchError,
    OcrConfigurationError,
    OcrImageResult,
    OcrLockError,
    OcrPermanentError,
    ProLedinOcrCallback,
    document_for_public_export,
    inspect_ocr_checkpoint,
    load_json_config,
    load_ocr_callback,
    transform_pictures_with_ocr,
)
from pro.ledin.docling_ebook.ocr_transform import OCR_META_KEY, PICTURE_META_KEY, checkpoint_lock

from .helpers import make_fb2, png_bytes
from .test_mapper import rich_book
from pro.ledin.docling_ebook.mapper import to_docling_document
from pro.ledin.docling_ebook.result import EbookConversionResult


class RecordingCallback:
    configuration_fingerprint = "recording-v1"

    def __init__(self, failures: int = 0, permanent: bool = False, empty: bool = False) -> None:
        self.failures = failures
        self.permanent = permanent
        self.empty = empty
        self.requests = []

    def recognize(self, request):
        self.requests.append(request)
        if self.permanent:
            raise OcrPermanentError("do not retry")
        if len(self.requests) <= self.failures:
            raise RuntimeError("temporary")
        return OcrImageResult("" if self.empty else "Recognized **Markdown**", provider="offline", model="fixture", version="1")


def conversion_result(tmp_path: Path) -> EbookConversionResult:
    source = tmp_path / "book.fb2"
    make_fb2(source)
    return EbookConverter().convert(source)


def test_stable_picture_metadata_for_cover_content_inline_and_repeats() -> None:
    book = rich_book()
    first, _ = to_docling_document(book, "book.fb2", "a" * 64)
    second, _ = to_docling_document(book, "book.fb2", "a" * 64)
    first_meta = [picture.meta.model_dump()[PICTURE_META_KEY] for picture in first.pictures]
    second_meta = [picture.meta.model_dump()[PICTURE_META_KEY] for picture in second.pictures]
    assert first_meta == second_meta
    assert {item["role"] for item in first_meta} == {"cover", "content"}
    assert len({item["occurrence_id"] for item in first_meta}) == len(first_meta)
    assert len({item["asset_sha256"] for item in first_meta}) == 1


def test_transform_deduplicates_replaces_every_occurrence_and_preserves_caption(tmp_path: Path) -> None:
    book = rich_book()
    document, _ = to_docling_document(book, "book.fb2", "b" * 64)
    conversion = EbookConversionResult(document, None, "fb2", book.metadata, (), None, "b" * 64, book)
    callback = RecordingCallback()
    checkpoint = tmp_path / "book.json"
    result = transform_pictures_with_ocr(conversion, callback, "faithful", checkpoint, sleeper=lambda _: None)
    assert len(callback.requests) == 1
    assert result.image_occurrences == len(document.pictures)
    assert result.completed_images == len(document.pictures)
    assert not result.document.pictures
    assert any(item.label == DocItemLabel.CAPTION and item.text in {"Cover", "Inline"} for item in result.document.texts)
    markdown = document_for_public_export(result.document).export_to_markdown()
    assert markdown.count("Recognized **Markdown**") == len(document.pictures)
    assert PICTURE_META_KEY not in markdown and OCR_META_KEY not in markdown
    loaded = DoclingDocument.load_from_json(checkpoint)
    state = loaded.body.meta.model_dump()[OCR_META_KEY]
    assert state["sequence"] == len(document.pictures)
    assert state["status"] == "completed"


def test_retry_backoff_request_payload_and_completed_resume(tmp_path: Path) -> None:
    conversion = conversion_result(tmp_path)
    callback = RecordingCallback(failures=2)
    sleeps = []
    checkpoint = tmp_path / "book.json"
    first = transform_pictures_with_ocr(conversion, callback, "prompt", checkpoint, sleeper=sleeps.append)
    assert sleeps == [1.0, 2.0]
    assert [request.attempt for request in callback.requests] == [1, 2, 3]
    request = callback.requests[0]
    assert request.timeout == 300 and request.filename == "cover.png" and request.media_type == "image/png"
    assert request.data == png_bytes() and len(request.idempotency_key) == 64
    resumed_callback = RecordingCallback()
    resumed = transform_pictures_with_ocr(conversion, resumed_callback, "prompt", checkpoint)
    assert not resumed_callback.requests
    assert resumed.completed_images == first.completed_images


def test_attempt_exhaustion_permanent_error_and_checkpoint_status(tmp_path: Path) -> None:
    conversion = conversion_result(tmp_path)
    checkpoint = tmp_path / "retry.json"
    with pytest.raises(OcrAttemptsExhaustedError):
        transform_pictures_with_ocr(conversion, RecordingCallback(empty=True), "p", checkpoint, sleeper=lambda _: None)
    state = DoclingDocument.load_from_json(checkpoint).body.meta.model_dump()[OCR_META_KEY]
    assert sum(state["attempts"].values()) == 3 and state["last_error"]["code"] == "ocr_callback_protocol_error"

    permanent = tmp_path / "permanent.json"
    with pytest.raises(OcrPermanentError):
        transform_pictures_with_ocr(conversion, RecordingCallback(permanent=True), "p", permanent)
    permanent_state = DoclingDocument.load_from_json(permanent).body.meta.model_dump()[OCR_META_KEY]
    assert sum(permanent_state["attempts"].values()) == 1


def test_checkpoint_mismatch_restart_inspection_corruption_and_lock(tmp_path: Path) -> None:
    conversion = conversion_result(tmp_path)
    checkpoint = tmp_path / "book.json"
    transform_pictures_with_ocr(conversion, RecordingCallback(), "one", checkpoint)
    with pytest.raises(OcrCheckpointMismatchError, match="restart"):
        transform_pictures_with_ocr(conversion, RecordingCallback(), "two", checkpoint)
    restarted = transform_pictures_with_ocr(conversion, RecordingCallback(), "two", checkpoint, restart=True)
    assert restarted.status == "completed"

    status = inspect_ocr_checkpoint(
        checkpoint,
        source_hash=conversion.sha256,
        prompt_hash="wrong",
        callback_fingerprint=RecordingCallback.configuration_fingerprint,
    )
    assert status["compatible"] is False
    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("not json", encoding="utf-8")
    assert inspect_ocr_checkpoint(corrupt, source_hash="x", prompt_hash="y", callback_fingerprint="z")["status"] == "corrupt"
    with checkpoint_lock(checkpoint, 60):
        with pytest.raises(OcrLockError):
            with checkpoint_lock(checkpoint, 60):
                pass


def test_callback_loader_config_and_protocol_errors(tmp_path: Path, monkeypatch) -> None:
    config_path = tmp_path / "config.json"
    config_path.write_text('{"token":"secret","value":2}', encoding="utf-8")
    config, config_hash = load_json_config(config_path)
    context = OcrCallbackFactoryContext(config, config_hash, 10, 2, tmp_path, tmp_path / "c.json")
    module = types.ModuleType("offline_callback")
    module.factory = lambda received: RecordingCallback()
    monkeypatch.setitem(sys.modules, module.__name__, module)
    callback = load_ocr_callback("offline_callback:factory", context)
    assert callback.configuration_fingerprint != RecordingCallback.configuration_fingerprint
    assert "secret" not in callback.configuration_fingerprint

    with pytest.raises(OcrCallbackLoadError):
        load_ocr_callback("missing_module:factory", context)
    with pytest.raises(OcrCallbackLoadError):
        load_ocr_callback("offline_callback:missing", context)
    module.factory = 1
    with pytest.raises(OcrCallbackProtocolError):
        load_ocr_callback("offline_callback:factory", context)
    module.factory = lambda received: object()
    with pytest.raises(OcrCallbackProtocolError):
        load_ocr_callback("offline_callback:factory", context)
    with pytest.raises(OcrConfigurationError):
        load_json_config(tmp_path / "missing.json")
    config_path.write_text("[]", encoding="utf-8")
    with pytest.raises(OcrConfigurationError):
        load_json_config(config_path)


def test_builtin_adapter_is_lazy_normalizes_and_cleans_temp_file(tmp_path: Path, monkeypatch) -> None:
    seen = {}
    fake = types.ModuleType("pro.ledin.ocr")

    class Options:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)

    def recognize(path, options):
        seen["path"] = Path(path)
        seen["data"] = Path(path).read_bytes()
        seen["options"] = options
        return [{"n": 0, "text": "\r\n  OCR table\r\n  "}]

    fake.RecognizeOptions = Options
    fake.recognize = recognize
    monkeypatch.setitem(sys.modules, "pro.ledin.ocr", fake)
    monkeypatch.setattr("pro.ledin.docling_ebook.ocr.version", lambda name: "0.7.0")
    callback = ProLedinOcrCallback(api_url="https://vision", api_key="secret", model="model")
    from pro.ledin.docling_ebook import OcrImageRequest

    request = OcrImageRequest("id", "source", "image.png", "image/png", png_bytes(), "prompt", 12, 1, "key")
    result = callback.recognize(request)
    assert result.text == "OCR table" and result.version == "0.7.0"
    assert seen["data"] == png_bytes() and seen["options"].timeout == 12
    assert not seen["path"].exists()
    with pytest.raises(OcrConfigurationError):
        ProLedinOcrCallback(api_url="", api_key="", model="")
