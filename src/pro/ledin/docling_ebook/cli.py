from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from PIL import Image
from docling_core.types.doc import ImageRefMode
from pro.ledin.ebook_import import EbookImportError, parse_book
from pro.ledin.ebook_import.mobi import available_backends

from .converter import EbookConverter
from .ocr import (
    DEFAULT_OCR_MAX_ATTEMPTS,
    DEFAULT_OCR_TIMEOUT,
    OcrCallbackFactoryContext,
    OcrError,
    load_json_config,
    load_ocr_callback,
)
from .ocr_transform import document_for_public_export, inspect_ocr_checkpoint, transform_pictures_with_ocr


def package_version(name: str) -> str:
    try:
        return version(name)
    except PackageNotFoundError:
        return "unknown"


def doctor() -> dict:
    backends = available_backends()
    selected = "mobitool" if backends["mobitool"]["available"] else ("calibre" if backends["calibre"]["available"] else "")
    ocr_version = package_version("pro-ledin-ocr")
    return {
        "package_version": package_version("pro-ledin-docling-ebook"),
        "ebook_import_version": package_version("pro-ledin-ebook-import"),
        "docling_version": package_version("docling-slim"),
        "supported_formats": ["epub", "fb2", "fb2.zip", "fbz", "mobi", "azw", "azw3"],
        "mobi_backends": backends,
        "auto_mobi_backend": selected,
        "pillow_extensions": sorted(Image.registered_extensions()),
        "stock_docling_cli_supports_external_ebook_formats": False,
        "ocr": {
            "extra_available": ocr_version != "unknown",
            "provider_version": ocr_version,
            "vision_api_url_configured": bool(os.environ.get("OCR_VISION_API_URL")),
            "vision_api_key_configured": bool(os.environ.get("OCR_VISION_API_KEY")),
            "vision_model_configured": bool(os.environ.get("OCR_VISION_MODEL")),
            "default_timeout": DEFAULT_OCR_TIMEOUT,
            "default_max_attempts": DEFAULT_OCR_MAX_ATTEMPTS,
        },
    }


def parse_args(argv: list[str]) -> argparse.Namespace:
    if argv and argv[0] == "doctor":
        parser = argparse.ArgumentParser(description="Report Docling ebook capabilities.")
        parser.add_argument("command", choices=("doctor",))
        parser.add_argument("--json", action="store_true")
        return parser.parse_args(argv)
    parser = argparse.ArgumentParser(description="Convert ebooks through a native DoclingDocument backend.")
    parser.add_argument("inputs", nargs="*")
    parser.add_argument("--to", choices=("md", "json", "html"), default="md")
    parser.add_argument("--output-dir", type=Path, default=Path("."))
    parser.add_argument("--images", choices=("skip", "referenced", "ocr"), required=True)
    parser.add_argument("--mobi-backend", choices=("auto", "mobitool", "calibre"), default="auto")
    parser.add_argument("--footnote-mode", choices=("native", "inline"), default="native")
    prompt = parser.add_mutually_exclusive_group()
    prompt.add_argument("--ocr-prompt")
    prompt.add_argument("--ocr-prompt-file", type=Path)
    parser.add_argument("--ocr-callback", default="pro-ledin-ocr")
    parser.add_argument("--ocr-callback-config", type=Path)
    parser.add_argument("--ocr-vision-api-url")
    parser.add_argument("--ocr-vision-api-key")
    parser.add_argument("--ocr-vision-model")
    parser.add_argument("--ocr-timeout", type=float, default=DEFAULT_OCR_TIMEOUT)
    parser.add_argument("--ocr-max-attempts", type=int, default=DEFAULT_OCR_MAX_ATTEMPTS)
    parser.add_argument("--ocr-checkpoint", type=Path)
    parser.add_argument("--restart-ocr", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable result JSON")
    args = parser.parse_args(argv)
    args.command = "convert"
    if not args.inputs:
        parser.error("at least one ebook input is required")
    if args.ocr_timeout <= 0:
        parser.error("--ocr-timeout must be greater than zero")
    if args.ocr_max_attempts <= 0:
        parser.error("--ocr-max-attempts must be greater than zero")
    ocr_options_used = any(
        (
            args.ocr_prompt is not None,
            args.ocr_prompt_file is not None,
            args.ocr_callback != "pro-ledin-ocr",
            args.ocr_callback_config is not None,
            args.ocr_vision_api_url is not None,
            args.ocr_vision_api_key is not None,
            args.ocr_vision_model is not None,
            args.ocr_checkpoint is not None,
            args.restart_ocr,
            args.ocr_timeout != DEFAULT_OCR_TIMEOUT,
            args.ocr_max_attempts != DEFAULT_OCR_MAX_ATTEMPTS,
        )
    )
    if args.images != "ocr" and ocr_options_used:
        parser.error("OCR options may only be used with --images ocr")
    if args.images == "ocr" and args.ocr_prompt is None and args.ocr_prompt_file is None:
        parser.error("--images ocr requires --ocr-prompt or --ocr-prompt-file")
    return args


def _read_prompt(args: argparse.Namespace) -> str:
    if args.ocr_prompt_file is not None:
        try:
            prompt = args.ocr_prompt_file.read_text(encoding="utf-8")
        except OSError as error:
            raise OcrError(f"Could not read OCR prompt file: {error}") from error
    else:
        prompt = args.ocr_prompt or ""
    prompt = prompt.strip()
    if not prompt:
        raise OcrError("OCR prompt must not be empty")
    return prompt


def _callback_for(args: argparse.Namespace, output_dir: Path, checkpoint: Path):
    config, config_hash = load_json_config(args.ocr_callback_config)
    context = OcrCallbackFactoryContext(
        config=config,
        config_hash=config_hash,
        timeout=args.ocr_timeout,
        max_attempts=args.ocr_max_attempts,
        output_dir=output_dir.resolve(),
        checkpoint_path=checkpoint.resolve(),
    )
    built_in = {
        "api_url": args.ocr_vision_api_url or "",
        "api_key": args.ocr_vision_api_key or "",
        "model": args.ocr_vision_model or "",
    }
    return load_ocr_callback(args.ocr_callback, context, built_in_config=built_in)


def _base_output(output_dir: Path, stem: str, used: set[str]) -> str:
    candidate = stem
    index = 2
    while candidate in used:
        candidate = f"{stem}-{index}"
        index += 1
    used.add(candidate)
    return candidate


def _export_non_ocr(result, output: Path, output_format: str, images_mode: str) -> None:
    if images_mode == "skip":
        if output_format == "md":
            result.save_as_markdown(output)
        elif output_format == "json":
            result.document.save_as_json(output)
        else:
            result.document.save_as_html(output)
        return
    artifacts = output.parent / f"{output.stem}_artifacts"
    if output_format == "md":
        result.save_as_referenced_markdown(output, artifacts_dir=artifacts)
    elif output_format == "json":
        result.document.save_as_json(output, artifacts_dir=artifacts, image_mode=ImageRefMode.REFERENCED)
    else:
        result.document.save_as_html(output, artifacts_dir=artifacts, image_mode=ImageRefMode.REFERENCED)


def _export_ocr(document, checkpoint: Path, output: Path, output_format: str) -> None:
    if output_format == "json":
        if output != checkpoint:
            output.write_bytes(checkpoint.read_bytes())
    elif output_format == "md":
        output.write_text(document_for_public_export(document).export_to_markdown(), encoding="utf-8")
    else:
        document_for_public_export(document).save_as_html(output)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv or sys.argv[1:])
    if args.command == "doctor":
        print(json.dumps(doctor(), ensure_ascii=False, indent=2))
        return 0
    try:
        args.output_dir.mkdir(parents=True, exist_ok=True)
        source_image_mode = "skip" if args.images == "skip" else "import"
        converter = EbookConverter(source_image_mode=source_image_mode, mobi_backend=args.mobi_backend, footnote_mode=args.footnote_mode)
        results = []
        used_stems: set[str] = set()
        extension = {"md": ".md", "json": ".json", "html": ".html"}[args.to]
        for value in args.inputs:
            source = Path(value).expanduser().resolve()
            if not source.is_file():
                raise EbookImportError(f"Input file does not exist: {source}")
            stem = _base_output(args.output_dir, source.stem, used_stems)
            output = args.output_dir / f"{stem}{extension}"
            checkpoint = (args.ocr_checkpoint if args.ocr_checkpoint is not None else args.output_dir / f"{stem}.json").expanduser().resolve()
            if args.ocr_checkpoint is not None and len(args.inputs) > 1:
                raise OcrError("--ocr-checkpoint may only be used with one input")
            prompt = _read_prompt(args) if args.images == "ocr" else ""
            callback = _callback_for(args, args.output_dir, checkpoint) if args.images == "ocr" else None
            if args.dry_run:
                parsed = parse_book(source, image_mode=source_image_mode, mobi_backend=args.mobi_backend)
                occurrences = sum(len(chapter.images) for chapter in parsed.chapters)
                if parsed.cover_image:
                    occurrences += 1
                unique_images = len({asset.data for asset in parsed.assets.values()}) if args.images != "skip" else 0
                item = {
                    "source": str(source),
                    "format": parsed.format,
                    "title": parsed.metadata.get("title", source.stem),
                    "chapters": len(parsed.chapters),
                    "warnings": parsed.warnings,
                    "conversion": parsed.conversion,
                    "images_mode": args.images,
                    "image_occurrences": occurrences if args.images != "skip" else 0,
                    "unique_images": unique_images,
                    "completed_images": 0,
                    "attempts": 0,
                }
                if args.images == "ocr" and callback is not None:
                    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
                    prompt_hash = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
                    status = inspect_ocr_checkpoint(
                        checkpoint,
                        source_hash=source_hash,
                        prompt_hash=prompt_hash,
                        callback_fingerprint=callback.configuration_fingerprint,
                    )
                    item.update({"checkpoint": str(checkpoint), "ocr_status": status["status"], "completed_images": status["completed_images"], "attempts": status["attempts"]})
                    if not status["compatible"] and not args.restart_ocr:
                        item["ocr_status"] = "restart_required"
                results.append(item)
                continue
            result = converter.convert(source)
            item = {
                "source": str(source),
                "output": str(output.resolve()),
                "format": result.source_format,
                "title": result.metadata.get("title", source.stem),
                "warnings": list(result.warnings),
                "conversion": result.conversion,
                "sha256": result.sha256,
                "images_mode": args.images,
                "image_occurrences": len(result.document.pictures),
                "unique_images": len({asset.data for asset in result.parsed_book.assets.values()}) if args.images != "skip" else 0,
                "completed_images": 0,
                "attempts": 0,
            }
            if args.images == "ocr" and callback is not None:
                transformed = transform_pictures_with_ocr(
                    result,
                    callback,
                    prompt,
                    checkpoint,
                    timeout=args.ocr_timeout,
                    max_attempts=args.ocr_max_attempts,
                    restart=args.restart_ocr,
                )
                _export_ocr(transformed.document, checkpoint, output, args.to)
                item.update(
                    {
                        "checkpoint": str(checkpoint),
                        "ocr_status": transformed.status,
                        "image_occurrences": transformed.image_occurrences,
                        "unique_images": transformed.unique_images,
                        "completed_images": transformed.completed_images,
                        "attempts": transformed.attempts,
                    }
                )
            else:
                _export_non_ocr(result, output, args.to, args.images)
            results.append(item)
        payload = {"dry_run": args.dry_run, "results": results}
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    except (EbookImportError, OcrError) as error:
        print(json.dumps({"error": {"code": error.code, "message": str(error)}}, ensure_ascii=False), file=sys.stderr)
        return error.exit_code
    except (OSError, ValueError, RuntimeError, TypeError) as error:
        print(json.dumps({"error": {"code": "conversion_failed", "message": str(error)}}, ensure_ascii=False), file=sys.stderr)
        return 6
