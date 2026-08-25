from __future__ import annotations

import hashlib
import importlib
import inspect
import json
import os
import tempfile
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, Mapping, Protocol, runtime_checkable


DEFAULT_OCR_TIMEOUT = 300.0
DEFAULT_OCR_MAX_ATTEMPTS = 3


class OcrError(RuntimeError):
    code = "ocr_failed"
    exit_code = 7


class OcrConfigurationError(OcrError):
    code = "ocr_configuration_error"


class OcrCallbackLoadError(OcrError):
    code = "ocr_callback_load_error"


class OcrCallbackProtocolError(OcrError):
    code = "ocr_callback_protocol_error"


class OcrCheckpointError(OcrError):
    code = "ocr_checkpoint_error"


class OcrCheckpointMismatchError(OcrCheckpointError):
    code = "ocr_checkpoint_mismatch"


class OcrLockError(OcrCheckpointError):
    code = "ocr_checkpoint_locked"


class OcrPermanentError(OcrError):
    code = "ocr_permanent_error"


class OcrAttemptsExhaustedError(OcrError):
    code = "ocr_attempts_exhausted"


@dataclass(frozen=True)
class OcrImageRequest:
    picture_id: str
    source_id: str
    filename: str
    media_type: str
    data: bytes
    prompt: str
    timeout: float
    attempt: int
    idempotency_key: str


@dataclass(frozen=True)
class OcrImageResult:
    text: str
    provider: str = ""
    model: str = ""
    version: str = ""


@dataclass(frozen=True)
class OcrCallbackFactoryContext:
    config: Mapping[str, Any]
    config_hash: str
    timeout: float
    max_attempts: int
    output_dir: Path
    checkpoint_path: Path


@runtime_checkable
class OcrCallback(Protocol):
    configuration_fingerprint: str

    def recognize(self, request: OcrImageRequest) -> OcrImageResult: ...


OcrCallbackFactory = Callable[[OcrCallbackFactoryContext], OcrCallback]


def load_json_config(path: Path | None) -> tuple[Mapping[str, Any], str]:
    if path is None:
        value: dict[str, Any] = {}
    else:
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise OcrConfigurationError(f"Could not read OCR callback config: {error}") from error
        if not isinstance(value, dict):
            raise OcrConfigurationError("OCR callback config must contain a JSON object")
    canonical = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return MappingProxyType(value), hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def load_ocr_callback(spec: str, context: OcrCallbackFactoryContext, *, built_in_config: Mapping[str, str] | None = None) -> OcrCallback:
    if spec == "pro-ledin-ocr":
        callback: Any = ProLedinOcrCallback.from_config(built_in_config or {})
    else:
        if ":" not in spec:
            raise OcrCallbackLoadError("OCR callback must be 'pro-ledin-ocr' or module:factory")
        module_name, object_name = spec.split(":", 1)
        if not module_name or not object_name:
            raise OcrCallbackLoadError("OCR callback must include both module and factory names")
        try:
            module = importlib.import_module(module_name)
        except Exception as error:
            raise OcrCallbackLoadError(f"Could not import OCR callback module {module_name!r}: {type(error).__name__}") from error
        try:
            factory = getattr(module, object_name)
        except AttributeError as error:
            raise OcrCallbackLoadError(f"OCR callback factory {object_name!r} was not found") from error
        if not callable(factory) or inspect.iscoroutinefunction(factory):
            raise OcrCallbackProtocolError("OCR callback factory must be a synchronous callable")
        try:
            callback = factory(context)
        except OcrError:
            raise
        except Exception as error:
            raise OcrCallbackLoadError(f"OCR callback factory failed: {type(error).__name__}") from error
        if inspect.isawaitable(callback):
            raise OcrCallbackProtocolError("OCR callback factory returned an awaitable")
    _validate_callback(callback)
    return _ConfiguredCallback(callback, context.config_hash)


def _validate_callback(callback: Any) -> None:
    recognize = getattr(callback, "recognize", None)
    if not callable(recognize) or inspect.iscoroutinefunction(recognize):
        raise OcrCallbackProtocolError("OCR callback must define a synchronous recognize(request) method")
    fingerprint = getattr(callback, "configuration_fingerprint", None)
    if not isinstance(fingerprint, str) or not fingerprint.strip():
        raise OcrCallbackProtocolError("OCR callback must provide a non-empty configuration_fingerprint")


class _ConfiguredCallback:
    def __init__(self, callback: OcrCallback, config_hash: str) -> None:
        self._callback = callback
        payload = f"{callback.configuration_fingerprint}\0{config_hash}".encode("utf-8")
        self.configuration_fingerprint = hashlib.sha256(payload).hexdigest()

    def recognize(self, request: OcrImageRequest) -> OcrImageResult:
        return self._callback.recognize(request)


class ProLedinOcrCallback:
    provider = "pro-ledin-ocr"

    def __init__(self, *, api_url: str, api_key: str, model: str) -> None:
        if not api_url or not api_key or not model:
            raise OcrConfigurationError(
                "Built-in OCR requires vision API URL, API key, and model via CLI or OCR_VISION_API_URL/OCR_VISION_API_KEY/OCR_VISION_MODEL"
            )
        self.api_url = api_url
        self.api_key = api_key
        self.model = model
        safe = json.dumps({"provider": self.provider, "api_url": api_url, "model": model}, sort_keys=True)
        self.configuration_fingerprint = hashlib.sha256(safe.encode("utf-8")).hexdigest()

    @classmethod
    def from_config(cls, config: Mapping[str, str]) -> ProLedinOcrCallback:
        return cls(
            api_url=config.get("api_url") or os.environ.get("OCR_VISION_API_URL", ""),
            api_key=config.get("api_key") or os.environ.get("OCR_VISION_API_KEY", ""),
            model=config.get("model") or os.environ.get("OCR_VISION_MODEL", ""),
        )

    def recognize(self, request: OcrImageRequest) -> OcrImageResult:
        try:
            from pro.ledin.ocr import RecognizeOptions, recognize
        except ImportError as error:
            raise OcrConfigurationError("Built-in OCR is unavailable; install pro-ledin-docling-ebook[ocr]") from error
        suffix = _media_suffix(request.media_type)
        descriptor, name = tempfile.mkstemp(prefix="docling-ebook-ocr-", suffix=suffix)
        os.close(descriptor)
        path = Path(name)
        try:
            path.write_bytes(request.data)
            pages = recognize(
                path,
                RecognizeOptions(
                    engine="vision",
                    vision_prompt=request.prompt,
                    vision_api_url=self.api_url,
                    vision_api_key=self.api_key,
                    vision_model=self.model,
                    timeout=request.timeout,
                ),
            )
        except OcrError:
            raise
        except Exception as error:
            raise RuntimeError(f"Built-in OCR request failed: {type(error).__name__}") from error
        finally:
            path.unlink(missing_ok=True)
        if not isinstance(pages, list) or len(pages) != 1 or not isinstance(pages[0], dict):
            raise OcrCallbackProtocolError("Built-in OCR returned an invalid page result")
        raw = pages[0].get("markdown") or pages[0].get("text")
        text = _normalize_ocr_text(raw)
        try:
            provider_version = version("pro-ledin-ocr")
        except PackageNotFoundError:
            provider_version = "unknown"
        return OcrImageResult(text=text, provider=self.provider, model=self.model, version=provider_version)


def _normalize_ocr_text(value: Any) -> str:
    if not isinstance(value, str):
        raise OcrCallbackProtocolError("OCR result text must be a string")
    text = value.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        raise OcrCallbackProtocolError("OCR result text must not be empty")
    return text


def validate_ocr_result(value: Any) -> OcrImageResult:
    if not isinstance(value, OcrImageResult):
        raise OcrCallbackProtocolError("OCR callback must return OcrImageResult")
    return OcrImageResult(
        text=_normalize_ocr_text(value.text),
        provider=_safe_provenance(value.provider),
        model=_safe_provenance(value.model),
        version=_safe_provenance(value.version),
    )


def _safe_provenance(value: Any) -> str:
    if not isinstance(value, str):
        raise OcrCallbackProtocolError("OCR provenance fields must be strings")
    return value.strip()[:200]


def _media_suffix(media_type: str) -> str:
    return {
        "image/png": ".png",
        "image/jpeg": ".jpg",
        "image/gif": ".gif",
        "image/webp": ".webp",
        "image/tiff": ".tiff",
        "image/bmp": ".bmp",
    }.get(media_type.lower(), ".img")
