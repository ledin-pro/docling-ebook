#!/usr/bin/env python3
"""Exercise resumable OCR checkpoint durability through an installed wheel.

Run this from a fresh virtual environment where only the built wheel and its
dependencies are installed; it must not need the repository source tree. The
checkpoint writes go through the real platform path, so on Windows it exercises
MoveFileExW and on POSIX it exercises the file plus parent-directory fsync.

    python windows_ocr_wheel_check.py <working-directory>

Exit code 0 means the checkpoint survived an interruption after the first
durable image, resume recognized only the remaining images, and the checkpoint
finished completed.
"""
from __future__ import annotations

import io
import json
import sys
from pathlib import Path

from docling_core.types.doc import DoclingDocument
from PIL import Image
from pro.ledin.docling_ebook import OcrImageResult, transform_pictures_with_ocr
from pro.ledin.docling_ebook.mapper import to_docling_document
from pro.ledin.docling_ebook.ocr_transform import OCR_META_KEY
from pro.ledin.docling_ebook.result import EbookConversionResult
from pro.ledin.ebook_import import ImageBlock, ImageInline, ParsedAsset, ParsedBook, ParsedChapter

SOURCE_HASH = "c" * 64
PROMPT = "Read all visible text faithfully"
COLORS = ("red", "green", "blue")


class Crash:
    """Die like a killed process once the first image is durably checkpointed."""

    configuration_fingerprint = "windows-wheel-check-v1"

    def __init__(self) -> None:
        self.requests = []

    def recognize(self, request):
        if self.requests:
            raise KeyboardInterrupt("simulated interruption after the first durable image")
        self.requests.append(request)
        return OcrImageResult(f"Text {request.filename}", "offline", "fixture", "1")


class Record:
    configuration_fingerprint = "windows-wheel-check-v1"

    def __init__(self) -> None:
        self.requests = []

    def recognize(self, request):
        self.requests.append(request)
        return OcrImageResult(f"Text {request.filename}", "offline", "fixture", "1")


def png(color: str) -> bytes:
    stream = io.BytesIO()
    Image.new("RGB", (2, 2), color).save(stream, format="PNG")
    return stream.getvalue()


def conversion() -> EbookConversionResult:
    assets = {}
    blocks = []
    for index, color in enumerate(COLORS, start=1):
        source_id, filename = f"page{index}", f"page-{index}.png"
        assets[source_id] = ParsedAsset(source_id, filename, "image/png", png(color))
        blocks.append(ImageBlock(ImageInline(source_id, filename, f"Page {index}")))
    book = ParsedBook(
        "fb2",
        {"title": "Wheel Check", "authors": ["Author"], "language": "en"},
        [ParsedChapter("Chapter", "fb2:#chapter", tuple(blocks))],
        assets,
        [],
        "",
    )
    document, warnings = to_docling_document(book, "book.fb2", SOURCE_HASH)
    return EbookConversionResult(document, None, "fb2", book.metadata, warnings, None, SOURCE_HASH, book)


def state(checkpoint: Path) -> dict:
    return DoclingDocument.load_from_json(checkpoint).body.meta.model_dump()[OCR_META_KEY]


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2
    workdir = Path(argv[1]).expanduser().resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    checkpoint = workdir / "book.json"

    result = conversion()
    interrupted = Crash()
    try:
        transform_pictures_with_ocr(result, interrupted, PROMPT, checkpoint, sleeper=lambda _: None)
    except KeyboardInterrupt:
        pass
    else:
        print("FAIL: the run did not interrupt after the first durable image", file=sys.stderr)
        return 1
    first_requests = [request.filename for request in interrupted.requests]
    if first_requests != ["page-1.png"]:
        print(f"FAIL: unexpected first-run requests {first_requests}", file=sys.stderr)
        return 1
    durable = state(checkpoint)
    if durable["status"] == "completed" or len(durable["completed_occurrence_ids"]) != 1:
        print(f"FAIL: first image was not durably checkpointed: {durable['status']}", file=sys.stderr)
        return 1

    resumed = Record()
    final = transform_pictures_with_ocr(result, resumed, PROMPT, checkpoint, sleeper=lambda _: None)
    resumed_requests = [request.filename for request in resumed.requests]
    if resumed_requests != ["page-2.png", "page-3.png"]:
        print(f"FAIL: resume re-recognized durable images: {resumed_requests}", file=sys.stderr)
        return 1
    if final.status != "completed" or final.completed_images != len(COLORS):
        print(f"FAIL: resume did not complete: {final.status} {final.completed_images}", file=sys.stderr)
        return 1
    finished = state(checkpoint)
    if finished["status"] != "completed" or len(finished["completed_occurrence_ids"]) != len(COLORS):
        print("FAIL: finished checkpoint state is wrong", file=sys.stderr)
        return 1
    if checkpoint.with_suffix(".json.lock").exists():
        print("FAIL: the checkpoint lock was not released", file=sys.stderr)
        return 1

    print(
        json.dumps(
            {
                "platform": sys.platform,
                "python": ".".join(map(str, sys.version_info[:3])),
                "checkpoint": str(checkpoint),
                "first_run_requests": first_requests,
                "resume_requests": resumed_requests,
                "status": final.status,
                "completed_images": final.completed_images,
                "unique_images": final.unique_images,
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
