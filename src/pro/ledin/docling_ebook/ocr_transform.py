from __future__ import annotations

import base64
import hashlib
import json
import ntpath
import os
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator

from docling_core.types.doc import BaseMeta, DocItemLabel, DoclingDocument, PictureItem, TextItem

from .ocr import (
    OcrAttemptsExhaustedError,
    OcrCallback,
    OcrCheckpointError,
    OcrCheckpointMismatchError,
    OcrImageRequest,
    OcrLockError,
    OcrPermanentError,
    validate_ocr_result,
)
from .result import EbookConversionResult


OCR_META_KEY = "pro_ledin_docling_ebook__ocr"
PICTURE_META_KEY = "pro_ledin_docling_ebook__picture"
CHECKPOINT_SCHEMA_VERSION = 1

# Windows cannot open a directory to fsync it, and a rename can be refused while
# another process (antivirus, indexer, cloud sync) briefly holds the target.
# POSIX keeps the full durability contract: file fsync, atomic replace, parent
# directory fsync, with no swallowed errors.
_RUNNING_ON_WINDOWS = os.name == "nt"
WINDOWS_REPLACE_ATTEMPTS = 5
WINDOWS_REPLACE_MAX_DELAY = 0.25

_SYNCHRONIZE = 0x00100000
_WAIT_TIMEOUT = 0x00000102
_ERROR_ACCESS_DENIED = 5
_MOVEFILE_REPLACE_EXISTING = 0x00000001
_MOVEFILE_WRITE_THROUGH = 0x00000008
# Sharing/lock violations Windows reports when another process briefly holds the
# target: antivirus, Search indexer, OneDrive/Dropbox sync, or a backup agent.
_RETRYABLE_WINDOWS_ERRORS = frozenset({5, 32, 33})
_WINDOWS_ERROR_MESSAGES = {
    5: "Access is denied",
    32: "The process cannot access the file",
    33: "The file is locked",
}


@dataclass(frozen=True)
class OcrTransformResult:
    document: DoclingDocument
    checkpoint: Path
    status: str
    image_occurrences: int
    unique_images: int
    completed_images: int
    attempts: int


def transform_pictures_with_ocr(
    conversion: EbookConversionResult,
    callback: OcrCallback,
    prompt: str,
    checkpoint: str | Path,
    *,
    timeout: float = 300.0,
    max_attempts: int = 3,
    restart: bool = False,
    sleeper: Callable[[float], None] = time.sleep,
) -> OcrTransformResult:
    checkpoint_path = Path(checkpoint).expanduser().resolve()
    checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
    prompt_hash = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    expected = {
        "schema_version": CHECKPOINT_SCHEMA_VERSION,
        "source_hash": conversion.sha256,
        "prompt_hash": prompt_hash,
        "callback_fingerprint": callback.configuration_fingerprint,
    }
    with checkpoint_lock(checkpoint_path, timeout * max_attempts + 120):
        document = _load_or_initialize(conversion, checkpoint_path, expected, restart)
        state = _state(document)
        occurrence_ids = list(state["occurrence_ids"])
        for occurrence_id in occurrence_ids:
            if occurrence_id in state["completed_occurrence_ids"]:
                continue
            picture = _picture_by_occurrence(document, occurrence_id)
            if picture is None:
                raise OcrCheckpointError(f"Checkpoint is missing picture occurrence {occurrence_id}")
            metadata = _picture_metadata(picture)
            data = _asset_bytes(conversion, picture, metadata)
            cache_key = hashlib.sha256(data).hexdigest() + ":" + prompt_hash
            cached = state["text_cache"].get(cache_key)
            if cached is None:
                cached = _recognize_occurrence(
                    document,
                    checkpoint_path,
                    state,
                    callback,
                    prompt,
                    picture,
                    metadata,
                    data,
                    cache_key,
                    timeout,
                    max_attempts,
                    sleeper,
                )
            _replace_picture(document, picture, cached, occurrence_id)
            state["completed_occurrence_ids"].append(occurrence_id)
            state["occurrence_status"][occurrence_id] = "completed"
            state["sequence"] += 1
            _set_state(document, state)
            _validate_document(document)
            atomic_save_document(document, checkpoint_path)
        state["status"] = "completed"
        state["last_error"] = None
        _set_state(document, state)
        _validate_document(document)
        atomic_save_document(document, checkpoint_path)
        return _result(document, checkpoint_path, state)


def inspect_ocr_checkpoint(
    checkpoint: str | Path,
    *,
    source_hash: str,
    prompt_hash: str,
    callback_fingerprint: str,
) -> dict[str, Any]:
    path = Path(checkpoint).expanduser().resolve()
    if not path.exists():
        return {"status": "new", "completed_images": 0, "attempts": 0, "compatible": True}
    try:
        document = DoclingDocument.load_from_json(path)
        state = _state(document)
    except Exception as error:
        return {"status": "corrupt", "completed_images": 0, "attempts": 0, "compatible": False, "error": type(error).__name__}
    compatible = all(
        state.get(key) == value
        for key, value in {
            "schema_version": CHECKPOINT_SCHEMA_VERSION,
            "source_hash": source_hash,
            "prompt_hash": prompt_hash,
            "callback_fingerprint": callback_fingerprint,
        }.items()
    )
    return {
        "status": state.get("status", "unknown"),
        "completed_images": len(state.get("completed_occurrence_ids", [])),
        "attempts": sum(state.get("attempts", {}).values()),
        "compatible": compatible,
    }


def document_for_public_export(document: DoclingDocument) -> DoclingDocument:
    exported = document.model_copy(deep=True)
    exported.body.meta = None
    for item, _ in exported.iterate_items(with_groups=True, traverse_pictures=True):
        if item.meta is None:
            continue
        values = {
            key: value
            for key, value in item.meta.model_dump(mode="python").items()
            if "__" not in key and value is not None
        }
        item.meta = type(item.meta)(**values) if values else None
    return exported


def _load_or_initialize(conversion: EbookConversionResult, path: Path, expected: dict[str, Any], restart: bool) -> DoclingDocument:
    if path.exists() and not restart:
        try:
            document = DoclingDocument.load_from_json(path)
            _validate_document(document)
            state = _state(document)
        except Exception as error:
            raise OcrCheckpointError(f"Could not load OCR checkpoint: {type(error).__name__}") from error
        mismatches = [key for key, value in expected.items() if state.get(key) != value]
        if mismatches:
            raise OcrCheckpointMismatchError(
                f"OCR checkpoint fingerprint mismatch ({', '.join(mismatches)}); use --restart-ocr"
            )
        return document
    document = conversion.document.model_copy(deep=True)
    pictures = [item for item, _ in document.iterate_items(with_groups=True, traverse_pictures=True) if isinstance(item, PictureItem)]
    occurrence_ids = [_picture_metadata(item)["occurrence_id"] for item in pictures]
    state = {
        **expected,
        "status": "pending",
        "occurrence_ids": occurrence_ids,
        "completed_occurrence_ids": [],
        "occurrence_status": {value: "pending" for value in occurrence_ids},
        "attempts": {value: 0 for value in occurrence_ids},
        "last_error": None,
        "text_cache": {},
        "sequence": 0,
    }
    _set_state(document, state)
    _validate_document(document)
    atomic_save_document(document, path)
    return document


def _recognize_occurrence(
    document: DoclingDocument,
    checkpoint: Path,
    state: dict[str, Any],
    callback: OcrCallback,
    prompt: str,
    picture: PictureItem,
    metadata: dict[str, Any],
    data: bytes,
    cache_key: str,
    timeout: float,
    max_attempts: int,
    sleeper: Callable[[float], None],
) -> dict[str, str]:
    occurrence_id = metadata["occurrence_id"]
    idempotency_key = hashlib.sha256(f"{cache_key}:{callback.configuration_fingerprint}".encode("utf-8")).hexdigest()
    for attempt in range(1, max_attempts + 1):
        state["attempts"][occurrence_id] += 1
        state["occurrence_status"][occurrence_id] = "in_progress"
        state["last_error"] = None
        _set_state(document, state)
        atomic_save_document(document, checkpoint)
        request = OcrImageRequest(
            picture_id=occurrence_id,
            source_id=metadata["source_id"],
            filename=metadata["filename"],
            media_type=metadata["media_type"],
            data=data,
            prompt=prompt,
            timeout=timeout,
            attempt=attempt,
            idempotency_key=idempotency_key,
        )
        try:
            result = validate_ocr_result(callback.recognize(request))
        except OcrPermanentError as error:
            state["occurrence_status"][occurrence_id] = "failed"
            state["last_error"] = _sanitize_error(error)
            _set_state(document, state)
            atomic_save_document(document, checkpoint)
            raise
        except Exception as error:
            state["occurrence_status"][occurrence_id] = "failed"
            state["last_error"] = _sanitize_error(error)
            _set_state(document, state)
            atomic_save_document(document, checkpoint)
            if attempt == max_attempts:
                raise OcrAttemptsExhaustedError(
                    f"OCR failed for {occurrence_id} after {max_attempts} attempts; checkpoint retained"
                ) from error
            sleeper(float(2 ** (attempt - 1)))
            continue
        cached = {
            "text": result.text,
            "provider": result.provider,
            "model": result.model,
            "version": result.version,
        }
        state["text_cache"][cache_key] = cached
        state["last_error"] = None
        _set_state(document, state)
        atomic_save_document(document, checkpoint)
        return cached
    raise AssertionError("unreachable")


def _replace_picture(document: DoclingDocument, picture: PictureItem, cached: dict[str, str], occurrence_id: str) -> None:
    old_meta = {
        key: value
        for key, value in (picture.meta.model_dump(mode="python") if picture.meta is not None else {}).items()
        if "__" in key and value is not None
    }
    old_meta[OCR_META_KEY] = {
        "occurrence_id": occurrence_id,
        "provider": cached["provider"],
        "model": cached["model"],
        "version": cached["version"],
    }
    replacement = TextItem(
        self_ref="#",
        parent=picture.parent,
        children=list(picture.children),
        content_layer=picture.content_layer,
        meta=BaseMeta(**old_meta),
        label=DocItemLabel.TEXT,
        prov=list(picture.prov),
        source=list(picture.source),
        comments=list(picture.comments),
        orig=cached["text"],
        text=cached["text"],
    )
    document.replace_item(new_item=replacement, old_item=picture)


def _picture_by_occurrence(document: DoclingDocument, occurrence_id: str) -> PictureItem | None:
    for picture in document.pictures:
        if _picture_metadata(picture).get("occurrence_id") == occurrence_id:
            return picture
    return None


def _picture_metadata(picture: PictureItem) -> dict[str, Any]:
    if picture.meta is None:
        raise OcrCheckpointError("Picture is missing docling-ebook metadata")
    value = picture.meta.model_dump(mode="python").get(PICTURE_META_KEY)
    if not isinstance(value, dict) or not isinstance(value.get("occurrence_id"), str):
        raise OcrCheckpointError("Picture has invalid docling-ebook metadata")
    return value


def _asset_bytes(conversion: EbookConversionResult, picture: PictureItem, metadata: dict[str, Any]) -> bytes:
    asset = conversion.parsed_book.assets.get(metadata["source_id"])
    if asset is not None:
        return asset.data
    if picture.image is None:
        raise OcrCheckpointError("Picture has no embedded image data")
    uri = str(picture.image.uri)
    if not uri.startswith("data:") or "," not in uri:
        raise OcrCheckpointError("Checkpoint picture is not embedded")
    try:
        return base64.b64decode(uri.split(",", 1)[1], validate=True)
    except ValueError as error:
        raise OcrCheckpointError("Checkpoint picture data is invalid") from error


def _state(document: DoclingDocument) -> dict[str, Any]:
    if document.body.meta is None:
        raise OcrCheckpointError("Document has no OCR checkpoint metadata")
    value = document.body.meta.model_dump(mode="python").get(OCR_META_KEY)
    if not isinstance(value, dict):
        raise OcrCheckpointError("Document OCR checkpoint metadata is invalid")
    return value


def _set_state(document: DoclingDocument, state: dict[str, Any]) -> None:
    current = document.body.meta.model_dump(mode="python") if document.body.meta is not None else {}
    current[OCR_META_KEY] = state
    document.body.meta = BaseMeta(**current)


def _validate_document(document: DoclingDocument) -> None:
    document.validate_document()


def _sanitize_error(error: Exception) -> dict[str, str]:
    return {"type": type(error).__name__, "code": getattr(error, "code", "ocr_attempt_failed")}


def _result(document: DoclingDocument, checkpoint: Path, state: dict[str, Any]) -> OcrTransformResult:
    return OcrTransformResult(
        document=document,
        checkpoint=checkpoint,
        status=state["status"],
        image_occurrences=len(state["occurrence_ids"]),
        unique_images=len(state["text_cache"]),
        completed_images=len(state["completed_occurrence_ids"]),
        attempts=sum(state["attempts"].values()),
    )


def atomic_save_document(document: DoclingDocument, path: Path) -> None:
    payload = json.dumps(document.model_dump(mode="json"), ensure_ascii=False, indent=2).encode("utf-8") + b"\n"
    descriptor, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        _replace_durably(temporary, path)
        _fsync_directory(path.parent)
    finally:
        _discard_temporary(temporary)


def _discard_temporary(temporary: Path) -> None:
    try:
        temporary.unlink(missing_ok=True)
    except PermissionError:
        if not _RUNNING_ON_WINDOWS:
            raise
        # A Windows scanner or indexer can hold the temp file briefly. Leaving a
        # stray *.tmp file is harmless; failing here would mask the real error.


def _replace_durably(temporary: Path, path: Path) -> None:
    if not _RUNNING_ON_WINDOWS:
        os.replace(temporary, path)
        return
    flags = _MOVEFILE_REPLACE_EXISTING | _MOVEFILE_WRITE_THROUGH
    delay = WINDOWS_REPLACE_MAX_DELAY / 5
    for attempt in range(1, WINDOWS_REPLACE_ATTEMPTS + 1):
        try:
            _move_file_ex(temporary, path, flags)
            return
        except PermissionError:
            if attempt == WINDOWS_REPLACE_ATTEMPTS:
                raise
            time.sleep(delay)
            delay = min(delay * 2, WINDOWS_REPLACE_MAX_DELAY)


def _fsync_directory(directory: Path) -> None:
    if _RUNNING_ON_WINDOWS:
        # Windows cannot open a directory to fsync it. The checkpoint bytes were
        # already flushed before the atomic replace, so resume sees either the old
        # or the new complete file; directory metadata durability is left to NTFS.
        return
    directory_fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


@contextmanager
def checkpoint_lock(path: Path, lease_seconds: float) -> Iterator[None]:
    lock = path.with_suffix(path.suffix + ".lock")
    payload = json.dumps({"pid": os.getpid(), "created": time.time(), "lease_seconds": lease_seconds})
    for _ in range(2):
        try:
            descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            if _lock_is_stale(lock):
                lock.unlink(missing_ok=True)
                continue
            raise OcrLockError(f"OCR checkpoint is locked: {lock}")
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        break
    else:
        raise OcrLockError(f"Could not acquire OCR checkpoint lock: {lock}")
    try:
        yield
    finally:
        _release_lock(lock)


def _release_lock(lock: Path) -> None:
    try:
        lock.unlink(missing_ok=True)
    except PermissionError:
        if not _RUNNING_ON_WINDOWS:
            raise
        # The completion itself succeeded. A held lock file is reclaimed by the
        # lease/pid staleness probe on the next run instead of failing the result.


def _lock_is_stale(path: Path) -> bool:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        pid = int(value["pid"])
        expires = float(value["created"]) + float(value["lease_seconds"])
    except Exception:
        return True
    if time.time() > expires:
        return True
    if _RUNNING_ON_WINDOWS:
        try:
            return not _windows_process_is_alive(pid)
        except OSError:
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


def _windows_process_is_alive(pid: int) -> bool:
    # On Windows os.kill(pid, 0) is not a probe: any signal other than the two
    # console events terminates the target process. Query the process handle
    # with SYNCHRONIZE only, which grants no termination right.
    if pid <= 0:
        return False
    kernel32 = _load_kernel32()
    handle = kernel32.OpenProcess(_SYNCHRONIZE, False, pid)
    if not handle:
        # A process we may not inspect still exists; a dead PID reports invalid.
        return _read_last_error() == _ERROR_ACCESS_DENIED
    try:
        return kernel32.WaitForSingleObject(handle, 0) == _WAIT_TIMEOUT
    finally:
        kernel32.CloseHandle(handle)


def _move_file_ex(source: Path, destination: Path, flags: int) -> None:
    kernel32 = _load_kernel32()
    if not kernel32.MoveFileExW(
        _windows_extended_path(str(source)),
        _windows_extended_path(str(destination)),
        flags,
    ):
        raise _windows_error(destination)


def _windows_extended_path(value: str) -> str:
    # MoveFileExW stops at MAX_PATH (260) unless the path carries the extended
    # prefix, while os.replace does not; checkpoint paths under deep output
    # directories must keep working.
    if value.startswith("\\\\?\\"):
        return value
    if value.startswith("\\\\"):
        return "\\\\?\\UNC\\" + value[2:]
    if not ntpath.isabs(value):
        value = ntpath.abspath(value)
    return "\\\\?\\" + value


def _windows_error(destination: Path) -> OSError:
    error = _read_last_error()
    if error in _RETRYABLE_WINDOWS_ERRORS:
        return PermissionError(error, _WINDOWS_ERROR_MESSAGES.get(error, "Access is denied"), str(destination))
    return OSError(error, _WINDOWS_ERROR_MESSAGES.get(error, "Could not replace the file"), str(destination))


def _load_kernel32():
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.MoveFileExW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
    kernel32.MoveFileExW.restype = wintypes.BOOL
    return kernel32


def _read_last_error() -> int:
    import ctypes

    return ctypes.get_last_error()
