from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest
from docling_core.types.doc import DoclingDocument
from pro.ledin.ebook_import import ImageBlock, ImageInline, ParsedAsset, ParsedBook, ParsedChapter

from pro.ledin.docling_ebook import (
    OcrImageResult,
    OcrLockError,
    document_for_public_export,
    transform_pictures_with_ocr,
)
from pro.ledin.docling_ebook import ocr_transform
from pro.ledin.docling_ebook.mapper import to_docling_document
from pro.ledin.docling_ebook.ocr_transform import OCR_META_KEY, checkpoint_lock
from pro.ledin.docling_ebook.result import EbookConversionResult

from .helpers import png_bytes


BOOK_HASH = "c" * 64


class InterruptingCallback:
    """Recognize images until ``interrupt_after`` durable checkpoints, then abort."""

    configuration_fingerprint = "interrupting-v1"

    def __init__(self, interrupt_after: int) -> None:
        self.interrupt_after = interrupt_after
        self.requests = []

    def recognize(self, request):
        if len(self.requests) >= self.interrupt_after:
            raise KeyboardInterrupt("simulated interruption")
        self.requests.append(request)
        return OcrImageResult(f"Text for {request.filename}", provider="offline", model="fixture", version="1")


class RecordingCallback:
    configuration_fingerprint = "recording-v1"

    def __init__(self, fingerprint: str = "recording-v1") -> None:
        self.configuration_fingerprint = fingerprint
        self.requests = []

    def recognize(self, request):
        self.requests.append(request)
        return OcrImageResult(f"Text for {request.filename}", provider="offline", model="fixture", version="1")


def multi_image_conversion(colors: tuple[str, ...] = ("red", "green", "blue")) -> EbookConversionResult:
    assets = {}
    blocks = []
    for index, color in enumerate(colors, start=1):
        source_id = f"page{index}"
        filename = f"page-{index}.png"
        assets[source_id] = ParsedAsset(source_id, filename, "image/png", png_bytes(color))
        blocks.append(ImageBlock(ImageInline(source_id, filename, f"Page {index}")))
    book = ParsedBook(
        "fb2",
        {"title": "Multi Image", "authors": ["Author"], "language": "en"},
        [ParsedChapter("Chapter", "fb2:#chapter", tuple(blocks))],
        assets,
        [],
        "",
    )
    document, warnings = to_docling_document(book, "book.fb2", BOOK_HASH)
    return EbookConversionResult(document, None, "fb2", book.metadata, warnings, None, BOOK_HASH, book)


def checkpoint_state(path: Path) -> dict:
    return DoclingDocument.load_from_json(path).body.meta.model_dump()[OCR_META_KEY]


def simulate_windows(monkeypatch, tmp_path: Path) -> list:
    """Report a Windows host, rename through the real filesystem, and fail directory descriptors like WinError 5."""
    monkeypatch.setattr(ocr_transform, "_RUNNING_ON_WINDOWS", True)
    monkeypatch.setattr(ocr_transform, "_move_file_ex", lambda source, destination, flags: os.replace(source, destination))
    real_open = os.open
    directory_opens = []

    def guarded_open(path, flags, *args, **kwargs):
        if Path(path) == tmp_path.resolve():
            directory_opens.append(Path(path))
            raise PermissionError(13, "Access is denied", str(path))
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(ocr_transform.os, "open", guarded_open)
    return directory_opens


@pytest.mark.parametrize("windows", [False, True], ids=["posix", "windows"])
def test_resume_after_interruption_recognizes_only_remaining_images(tmp_path: Path, monkeypatch, windows: bool) -> None:
    if os.name == "nt" and not windows:
        pytest.skip("the posix variant needs POSIX directory descriptors")
    conversion = multi_image_conversion()
    assert len(conversion.document.pictures) == 3
    if windows:
        simulate_windows(monkeypatch, tmp_path)
    else:
        monkeypatch.setattr(ocr_transform, "_RUNNING_ON_WINDOWS", False)
    checkpoint = tmp_path / "book.json"

    interrupted = InterruptingCallback(interrupt_after=1)
    with pytest.raises(KeyboardInterrupt):
        transform_pictures_with_ocr(conversion, interrupted, "prompt", checkpoint, sleeper=lambda _: None)
    assert [request.filename for request in interrupted.requests] == ["page-1.png"]

    durable = checkpoint_state(checkpoint)
    assert durable["status"] == "pending"
    assert len(durable["completed_occurrence_ids"]) == 1
    assert len(durable["text_cache"]) == 1

    resumed = RecordingCallback("interrupting-v1")
    result = transform_pictures_with_ocr(conversion, resumed, "prompt", checkpoint, sleeper=lambda _: None)

    assert [request.filename for request in resumed.requests] == ["page-2.png", "page-3.png"]
    assert result.status == "completed"
    assert result.completed_images == 3
    assert result.unique_images == 3
    markdown = document_for_public_export(result.document).export_to_markdown()
    for index in (1, 2, 3):
        assert markdown.count(f"Text for page-{index}.png") == 1
    final = checkpoint_state(checkpoint)
    assert final["status"] == "completed"
    assert len(final["completed_occurrence_ids"]) == 3


@pytest.mark.skipif(os.name == "nt", reason="POSIX directory descriptors do not exist on Windows")
def test_directory_fsync_is_preserved_on_posix(tmp_path: Path, monkeypatch) -> None:
    conversion = multi_image_conversion(("red",))
    real_open = os.open
    directory_opens = []

    def recording_open(path, flags, *args, **kwargs):
        if Path(path) == tmp_path.resolve():
            directory_opens.append(flags)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(ocr_transform, "_RUNNING_ON_WINDOWS", False)
    monkeypatch.setattr(ocr_transform.os, "open", recording_open)

    transform_pictures_with_ocr(conversion, RecordingCallback(), "prompt", tmp_path / "book.json")

    assert directory_opens
    assert all(flags == os.O_RDONLY for flags in directory_opens)


def test_windows_stale_lock_probe_never_signals_other_processes(tmp_path: Path, monkeypatch) -> None:
    checkpoint = tmp_path / "book.json"
    lock = checkpoint.with_suffix(".json.lock")
    lock.write_text(json.dumps({"pid": 4242, "created": time.time(), "lease_seconds": 600}), encoding="utf-8")
    monkeypatch.setattr(ocr_transform, "_RUNNING_ON_WINDOWS", True)
    probed = []
    monkeypatch.setattr(ocr_transform, "_windows_process_is_alive", lambda pid: probed.append(pid) or False)
    monkeypatch.setattr(ocr_transform.os, "kill", lambda *args: pytest.fail("os.kill(pid, 0) terminates processes on Windows"))

    with checkpoint_lock(checkpoint, 600):
        assert lock.exists()
    assert probed == [4242]
    assert not lock.exists()


def test_windows_live_foreign_lock_still_blocks_resume(tmp_path: Path, monkeypatch) -> None:
    checkpoint = tmp_path / "book.json"
    lock = checkpoint.with_suffix(".json.lock")
    lock.write_text(json.dumps({"pid": 4242, "created": time.time(), "lease_seconds": 600}), encoding="utf-8")
    monkeypatch.setattr(ocr_transform, "_RUNNING_ON_WINDOWS", True)
    monkeypatch.setattr(ocr_transform, "_windows_process_is_alive", lambda pid: True)
    monkeypatch.setattr(ocr_transform.os, "kill", lambda *args: pytest.fail("os.kill(pid, 0) terminates processes on Windows"))

    with pytest.raises(OcrLockError):
        with checkpoint_lock(checkpoint, 600):
            pass
    assert lock.exists()


def test_windows_lock_probe_failure_is_treated_as_alive(tmp_path: Path, monkeypatch) -> None:
    checkpoint = tmp_path / "book.json"
    lock = checkpoint.with_suffix(".json.lock")
    lock.write_text(json.dumps({"pid": 4242, "created": time.time(), "lease_seconds": 600}), encoding="utf-8")
    monkeypatch.setattr(ocr_transform, "_RUNNING_ON_WINDOWS", True)

    def broken_probe(pid):
        raise OSError(1, "probe failed")

    monkeypatch.setattr(ocr_transform, "_windows_process_is_alive", broken_probe)

    with pytest.raises(OcrLockError):
        with checkpoint_lock(checkpoint, 600):
            pass


def test_windows_host_never_opens_parent_directory_for_fsync(tmp_path: Path, monkeypatch) -> None:
    conversion = multi_image_conversion(("red", "green"))
    attacks = simulate_windows(monkeypatch, tmp_path)

    result = transform_pictures_with_ocr(conversion, RecordingCallback(), "prompt", tmp_path / "book.json")

    assert attacks == [], "a Windows host must not open the parent directory to fsync it"
    assert result.status == "completed"
    assert result.completed_images == 2
    assert checkpoint_state(tmp_path / "book.json")["status"] == "completed"


@pytest.mark.skipif(os.name == "nt", reason="exercises the non-Windows ctypes shim")
def test_windows_kernel32_loader_declares_handle_signatures(monkeypatch) -> None:
    import sys
    import types
    from ctypes import wintypes

    class FakeFunction:
        argtypes = None
        restype = None

        def __call__(self, *args):
            return 0

    class FakeKernel32:
        def __init__(self):
            self.functions = {}

        def __getattr__(self, name):
            self.functions.setdefault(name, FakeFunction())
            return self.functions[name]

    created = {}

    def fake_win_dll(name, use_last_error=False):
        created["name"] = name
        created["use_last_error"] = use_last_error
        return FakeKernel32()

    fake_ctypes = types.ModuleType("ctypes")
    fake_ctypes.WinDLL = fake_win_dll
    fake_ctypes.wintypes = wintypes
    monkeypatch.setitem(sys.modules, "ctypes", fake_ctypes)

    kernel32 = ocr_transform._load_kernel32()

    assert created == {"name": "kernel32", "use_last_error": True}
    assert kernel32.OpenProcess.argtypes == [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    assert kernel32.OpenProcess.restype is wintypes.HANDLE
    assert kernel32.WaitForSingleObject.restype is wintypes.DWORD
    assert kernel32.CloseHandle.restype is wintypes.BOOL


def test_windows_rename_requests_write_through_durability(tmp_path: Path, monkeypatch) -> None:
    conversion = multi_image_conversion(("red",))
    monkeypatch.setattr(ocr_transform, "_RUNNING_ON_WINDOWS", True)
    calls = []
    real_replace = os.replace

    def write_through(source, destination, flags):
        calls.append((Path(source).suffix, Path(destination).name, flags))
        real_replace(source, destination)

    monkeypatch.setattr(ocr_transform, "_move_file_ex", write_through)

    result = transform_pictures_with_ocr(conversion, RecordingCallback(), "prompt", tmp_path / "book.json")

    assert result.status == "completed"
    assert calls, "the Windows rename must go through MoveFileExW"
    assert all(destination == "book.json" for _, destination, _ in calls)
    assert all(flags & ocr_transform._MOVEFILE_WRITE_THROUGH for _, _, flags in calls)
    assert all(flags & ocr_transform._MOVEFILE_REPLACE_EXISTING for _, _, flags in calls)


def test_windows_rename_lock_violation_is_retried_then_reported(tmp_path: Path, monkeypatch) -> None:
    conversion = multi_image_conversion(("red",))
    monkeypatch.setattr(ocr_transform, "_RUNNING_ON_WINDOWS", True)
    attempts = []
    sleeps = []

    def locked(source, destination, flags):
        attempts.append(Path(destination).name)
        raise PermissionError(32, "The process cannot access the file", str(destination))

    monkeypatch.setattr(ocr_transform, "_move_file_ex", locked)
    monkeypatch.setattr(ocr_transform.time, "sleep", sleeps.append)

    with pytest.raises(PermissionError):
        transform_pictures_with_ocr(conversion, RecordingCallback(), "prompt", tmp_path / "book.json")

    assert len(attempts) == ocr_transform.WINDOWS_REPLACE_ATTEMPTS
    assert len(sleeps) == ocr_transform.WINDOWS_REPLACE_ATTEMPTS - 1


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        (r"C:\out\book.json.tmp", r"\\?\C:\out\book.json.tmp"),
        (r"\\?\C:\out\book.json.tmp", r"\\?\C:\out\book.json.tmp"),
        (r"\\server\share\book.json.tmp", r"\\?\UNC\server\share\book.json.tmp"),
    ],
)
def test_windows_move_file_ex_uses_extended_length_paths(given: str, expected: str) -> None:
    # MoveFileExW without the extended-length prefix is limited to MAX_PATH, while
    # os.replace is not; keep long checkpoint paths working.
    assert ocr_transform._windows_extended_path(given) == expected


def test_windows_move_file_ex_passes_extended_paths(monkeypatch) -> None:
    calls = {}

    class FakeKernel32:
        def MoveFileExW(self, source, destination, flags):
            calls["source"] = source
            calls["destination"] = destination
            return 1

    monkeypatch.setattr(ocr_transform, "_load_kernel32", lambda: FakeKernel32())
    ocr_transform._move_file_ex(Path("a.tmp"), Path("a.json"), ocr_transform._MOVEFILE_WRITE_THROUGH)

    assert calls["source"].startswith("\\\\?\\")
    assert calls["destination"].startswith("\\\\?\\")
    assert calls["source"].endswith("a.tmp") and calls["destination"].endswith("a.json")


def test_windows_move_file_ex_uses_kernel32_write_through(tmp_path: Path, monkeypatch) -> None:
    calls = {}

    class FakeKernel32:
        def MoveFileExW(self, source, destination, flags):
            calls["source"] = source
            calls["destination"] = destination
            calls["flags"] = flags
            return 1

    monkeypatch.setattr(ocr_transform, "_load_kernel32", lambda: FakeKernel32())
    source = tmp_path / "a.tmp"
    destination = tmp_path / "a.json"

    ocr_transform._move_file_ex(source, destination, ocr_transform._MOVEFILE_WRITE_THROUGH)
    assert calls["source"] == ocr_transform._windows_extended_path(str(source))
    assert calls["destination"] == ocr_transform._windows_extended_path(str(destination))
    assert calls["flags"] == 8


def test_windows_replace_retries_are_bounded_and_eventually_succeed(tmp_path: Path, monkeypatch) -> None:
    conversion = multi_image_conversion(("red",))
    monkeypatch.setattr(ocr_transform, "_RUNNING_ON_WINDOWS", True)
    real_replace = os.replace
    sleeps = []
    attempts = []

    def flaky_replace(source, destination, flags):
        attempts.append(destination)
        if len(attempts) <= 2:
            raise PermissionError(5, "Access is denied", str(destination))
        real_replace(source, destination)

    monkeypatch.setattr(ocr_transform, "_move_file_ex", flaky_replace)
    monkeypatch.setattr(ocr_transform.time, "sleep", sleeps.append)

    result = transform_pictures_with_ocr(conversion, RecordingCallback(), "prompt", tmp_path / "book.json")

    assert result.status == "completed"
    assert len(sleeps) == 2
    assert all(delay <= ocr_transform.WINDOWS_REPLACE_MAX_DELAY for delay in sleeps)
    assert sleeps[1] > sleeps[0], "backoff should grow until it is capped"


def test_windows_process_probe_uses_handle_not_signal(monkeypatch) -> None:
    calls = {}

    class FakeKernel32:
        def OpenProcess(self, access, inherit, pid):
            calls["open"] = (access, inherit, pid)
            return 100 if pid == 4242 else 0

        def WaitForSingleObject(self, handle, milliseconds):
            calls["wait"] = (handle, milliseconds)
            return ocr_transform._WAIT_TIMEOUT

        def CloseHandle(self, handle):
            calls["close"] = handle
            return 1

    monkeypatch.setattr(ocr_transform, "_load_kernel32", lambda: FakeKernel32())

    assert ocr_transform._windows_process_is_alive(4242) is True
    assert calls == {"open": (ocr_transform._SYNCHRONIZE, False, 4242), "wait": (100, 0), "close": 100}


def test_windows_process_probe_reports_exited_process(monkeypatch) -> None:
    class FakeKernel32:
        def OpenProcess(self, access, inherit, pid):
            return 100

        def WaitForSingleObject(self, handle, milliseconds):
            return 0  # WAIT_OBJECT_0: the process object is signalled

        def CloseHandle(self, handle):
            return 1

    monkeypatch.setattr(ocr_transform, "_load_kernel32", lambda: FakeKernel32())

    assert ocr_transform._windows_process_is_alive(4242) is False


def test_windows_process_probe_treats_access_denied_as_alive(monkeypatch) -> None:
    class DeniedKernel32:
        def OpenProcess(self, access, inherit, pid):
            return 0

    monkeypatch.setattr(ocr_transform, "_load_kernel32", lambda: DeniedKernel32())
    monkeypatch.setattr(ocr_transform, "_read_last_error", lambda: ocr_transform._ERROR_ACCESS_DENIED)
    assert ocr_transform._windows_process_is_alive(4242) is True

    monkeypatch.setattr(ocr_transform, "_read_last_error", lambda: 87)  # ERROR_INVALID_PARAMETER
    assert ocr_transform._windows_process_is_alive(4242) is False


@pytest.mark.parametrize("pid", [0, -1])
def test_windows_process_probe_rejects_invalid_pids(monkeypatch, pid: int) -> None:
    monkeypatch.setattr(ocr_transform, "_load_kernel32", lambda: pytest.fail("no handle needed"))
    assert ocr_transform._windows_process_is_alive(pid) is False


@pytest.mark.skipif(os.name == "nt", reason="asserts POSIX durability and process-probe semantics")
def test_posix_lock_probe_keeps_os_kill_semantics(tmp_path: Path, monkeypatch) -> None:
    checkpoint = tmp_path / "book.json"
    lock = checkpoint.with_suffix(".json.lock")
    lock.write_text(json.dumps({"pid": 4242, "created": time.time(), "lease_seconds": 600}), encoding="utf-8")
    monkeypatch.setattr(ocr_transform, "_RUNNING_ON_WINDOWS", False)
    probed = []

    def alive(pid, signal):
        probed.append((pid, signal))

    monkeypatch.setattr(ocr_transform.os, "kill", alive)

    with pytest.raises(OcrLockError):
        with checkpoint_lock(checkpoint, 600):
            pass
    assert probed == [(4242, 0)]
    assert lock.exists()


@pytest.mark.skipif(os.name == "nt", reason="asserts POSIX durability and process-probe semantics")
def test_posix_lock_probe_missing_process_is_stale(tmp_path: Path, monkeypatch) -> None:
    checkpoint = tmp_path / "book.json"
    lock = checkpoint.with_suffix(".json.lock")
    lock.write_text(json.dumps({"pid": 4242, "created": time.time(), "lease_seconds": 600}), encoding="utf-8")
    monkeypatch.setattr(ocr_transform, "_RUNNING_ON_WINDOWS", False)

    def missing(pid, signal):
        raise ProcessLookupError(pid)

    monkeypatch.setattr(ocr_transform.os, "kill", missing)

    with checkpoint_lock(checkpoint, 600):
        pass


@pytest.mark.skipif(os.name == "nt", reason="asserts POSIX durability and process-probe semantics")
def test_posix_replace_is_never_retried(tmp_path: Path, monkeypatch) -> None:
    conversion = multi_image_conversion(("red",))
    monkeypatch.setattr(ocr_transform, "_RUNNING_ON_WINDOWS", False)
    monkeypatch.setattr(ocr_transform.time, "sleep", lambda _: pytest.fail("POSIX replace must not retry"))
    result = transform_pictures_with_ocr(conversion, RecordingCallback(), "prompt", tmp_path / "book.json")
    assert result.status == "completed"


def test_windows_held_temp_file_does_not_mask_replace_failure(tmp_path: Path, monkeypatch) -> None:
    conversion = multi_image_conversion(("red",))
    monkeypatch.setattr(ocr_transform, "_RUNNING_ON_WINDOWS", True)

    def locked_replace(source, destination, flags):
        raise PermissionError(5, "Access is denied", str(destination))

    real_unlink = Path.unlink

    def held(self, missing_ok=False):
        if self.suffix == ".tmp":
            raise PermissionError(32, "The process cannot access the file", str(self))
        return real_unlink(self, missing_ok=missing_ok)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(ocr_transform, "_move_file_ex", locked_replace)
        patch.setattr(ocr_transform.time, "sleep", lambda _: None)
        patch.setattr(Path, "unlink", held)
        with pytest.raises(PermissionError, match="Access is denied"):
            transform_pictures_with_ocr(conversion, RecordingCallback(), "prompt", tmp_path / "book.json")


@pytest.mark.skipif(os.name == "nt", reason="asserts POSIX durability and process-probe semantics")
def test_posix_temp_file_unlink_error_still_surfaces(tmp_path: Path) -> None:
    document = multi_image_conversion(("red",)).document
    real_unlink = Path.unlink

    def held(self, missing_ok=False):
        if self.suffix == ".tmp":
            raise PermissionError(1, "not permitted", str(self))
        return real_unlink(self, missing_ok=missing_ok)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(ocr_transform, "_RUNNING_ON_WINDOWS", False)
        patch.setattr(Path, "unlink", held)
        with pytest.raises(PermissionError):
            ocr_transform.atomic_save_document(document, tmp_path / "book.json")


def test_windows_lock_release_survives_a_held_lock_file(tmp_path: Path, monkeypatch) -> None:
    checkpoint = tmp_path / "book.json"
    monkeypatch.setattr(ocr_transform, "_RUNNING_ON_WINDOWS", True)
    real_unlink = Path.unlink

    def held(self, missing_ok=False):
        if self.suffix == ".lock":
            raise PermissionError(32, "The process cannot access the file", str(self))
        return real_unlink(self, missing_ok=missing_ok)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Path, "unlink", held)
        with checkpoint_lock(checkpoint, 600):
            pass

    # The stale lock is reclaimed by the lease/pid probe on the next run.
    assert checkpoint.with_suffix(".json.lock").exists()


def test_posix_lock_release_error_still_surfaces(tmp_path: Path) -> None:
    checkpoint = tmp_path / "book.json"
    real_unlink = Path.unlink

    def held(self, missing_ok=False):
        if self.suffix == ".lock":
            raise PermissionError(1, "not permitted", str(self))
        return real_unlink(self, missing_ok=missing_ok)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(ocr_transform, "_RUNNING_ON_WINDOWS", False)
        patch.setattr(Path, "unlink", held)
        with pytest.raises(PermissionError):
            with checkpoint_lock(checkpoint, 600):
                pass


def test_windows_replace_retries_stop_at_the_bound(tmp_path: Path, monkeypatch) -> None:
    conversion = multi_image_conversion(("red",))
    monkeypatch.setattr(ocr_transform, "_RUNNING_ON_WINDOWS", True)
    attempts = []
    sleeps = []

    def locked_replace(source, destination, flags):
        attempts.append(destination)
        raise PermissionError(5, "Access is denied", str(destination))

    monkeypatch.setattr(ocr_transform, "_move_file_ex", locked_replace)
    monkeypatch.setattr(ocr_transform.time, "sleep", sleeps.append)

    with pytest.raises(PermissionError):
        transform_pictures_with_ocr(conversion, RecordingCallback(), "prompt", tmp_path / "book.json")

    assert len(attempts) == ocr_transform.WINDOWS_REPLACE_ATTEMPTS
    assert len(sleeps) == ocr_transform.WINDOWS_REPLACE_ATTEMPTS - 1
    assert max(sleeps) <= ocr_transform.WINDOWS_REPLACE_MAX_DELAY


CHILD_SCRIPT = '''
import os
from pathlib import Path
from pro.ledin.docling_ebook import OcrImageResult, transform_pictures_with_ocr
from tests.test_ocr_windows_checkpoint import checkpoint_state, multi_image_conversion

checkpoint = Path(os.environ["CRASH_CHECKPOINT"])

class CrashAfterDurableCheckpoint:
    configuration_fingerprint = "recording-v1"
    def __init__(self):
        self.requests = []

    def recognize(self, request):
        # The first image checkpoint is already durable. Die here like a killed
        # process: no unwinding, no lock release, no temp cleanup.
        if self.requests:
            os._exit(9)
        self.requests.append(request)
        return OcrImageResult("Text " + request.filename, "offline", "fixture", "1")

transform_pictures_with_ocr(
    multi_image_conversion(), CrashAfterDurableCheckpoint(), "prompt", checkpoint, sleeper=lambda _: None
)
os._exit(10)
'''


def test_resume_after_a_real_crash_reclaims_lock_and_skips_durable_image(tmp_path: Path) -> None:
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1]
    checkpoint = tmp_path / "book.json"
    environment = dict(os.environ, PYTHONPATH=os.pathsep.join([str(root / "src"), str(root)]))
    environment["CRASH_CHECKPOINT"] = str(checkpoint)
    script = CHILD_SCRIPT

    crashed = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, env=environment)
    assert crashed.returncode == 9, crashed.stderr

    durable = checkpoint_state(checkpoint)
    assert durable["status"] == "pending"
    assert len(durable["completed_occurrence_ids"]) == 1
    assert checkpoint.with_suffix(".json.lock").exists(), "the killed process left its lock"

    conversion = multi_image_conversion()
    resumed = RecordingCallback()
    result = transform_pictures_with_ocr(conversion, resumed, "prompt", checkpoint, sleeper=lambda _: None)

    assert [request.filename for request in resumed.requests] == ["page-2.png", "page-3.png"]
    assert result.status == "completed" and result.completed_images == 3
    assert not checkpoint.with_suffix(".json.lock").exists()


def test_wheel_acceptance_script_runs_on_this_platform(tmp_path: Path) -> None:
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1]
    environment = dict(os.environ, PYTHONPATH=os.pathsep.join([str(root / "src"), str(root)]))
    completed = subprocess.run(
        [sys.executable, str(root / "scripts" / "windows_ocr_wheel_check.py"), str(tmp_path / "check")],
        capture_output=True,
        text=True,
        env=environment,
    )
    assert completed.returncode == 0, completed.stderr
    report = json.loads(completed.stdout)
    assert report["first_run_requests"] == ["page-1.png"]
    assert report["resume_requests"] == ["page-2.png", "page-3.png"]
    assert report["status"] == "completed" and report["completed_images"] == 3
