from __future__ import annotations

import argparse
import json
import sys
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from PIL import Image
from docling_core.types.doc import ImageRefMode
from pro.ledin.ebook_import import EbookImportError, parse_book
from pro.ledin.ebook_import.mobi import available_backends

from .converter import EbookConverter


def package_version(name: str) -> str:
    try:
        return version(name)
    except PackageNotFoundError:
        return "unknown"


def doctor() -> dict:
    backends = available_backends()
    selected = "mobitool" if backends["mobitool"]["available"] else ("calibre" if backends["calibre"]["available"] else "")
    return {
        "package_version": package_version("pro-ledin-docling-ebook"),
        "ebook_import_version": package_version("pro-ledin-ebook-import"),
        "docling_version": package_version("docling-slim"),
        "supported_formats": ["epub", "fb2", "fb2.zip", "fbz", "mobi", "azw", "azw3"],
        "mobi_backends": backends,
        "auto_mobi_backend": selected,
        "pillow_extensions": sorted(Image.registered_extensions()),
        "stock_docling_cli_supports_external_ebook_formats": False,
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
    parser.add_argument("--images", choices=("import", "skip"), default="import", help="Whether source images enter DoclingDocument")
    parser.add_argument("--image-mode", choices=("placeholder", "embedded", "referenced"), default="placeholder", help="Docling export image mode")
    parser.add_argument("--mobi-backend", choices=("auto", "mobitool", "calibre"), default="auto")
    parser.add_argument("--footnote-mode", choices=("native", "inline"), default="native")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable result JSON")
    args = parser.parse_args(argv)
    args.command = "convert"
    if not args.inputs:
        parser.error("at least one ebook input is required")
    return args


def export_document(result, output: Path, output_format: str, image_mode: str) -> None:
    mode = ImageRefMode(image_mode)
    artifacts = output.parent / f"{output.stem}_artifacts" if mode == ImageRefMode.REFERENCED else None
    if output_format == "md":
        result.save_as_markdown(output, artifacts_dir=artifacts, image_mode=image_mode)
    elif output_format == "json":
        result.document.save_as_json(output, artifacts_dir=artifacts, image_mode=mode)
    else:
        result.document.save_as_html(output, artifacts_dir=artifacts, image_mode=mode)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv or sys.argv[1:])
    if args.command == "doctor":
        print(json.dumps(doctor(), ensure_ascii=False, indent=2))
        return 0
    try:
        args.output_dir.mkdir(parents=True, exist_ok=True)
        converter = EbookConverter(image_mode=args.images, mobi_backend=args.mobi_backend, footnote_mode=args.footnote_mode)
        results = []
        used_outputs: set[Path] = set()
        extension = {"md": ".md", "json": ".json", "html": ".html"}[args.to]
        for value in args.inputs:
            source = Path(value).expanduser().resolve()
            if not source.is_file():
                raise EbookImportError(f"Input file does not exist: {source}")
            if args.dry_run:
                parsed = parse_book(source, image_mode=args.images, mobi_backend=args.mobi_backend)
                results.append({
                    "source": str(source),
                    "format": parsed.format,
                    "title": parsed.metadata.get("title", source.stem),
                    "chapters": len(parsed.chapters),
                    "warnings": parsed.warnings,
                    "conversion": parsed.conversion,
                })
                continue
            result = converter.convert(source)
            output = args.output_dir / f"{source.stem}{extension}"
            index = 2
            while output in used_outputs:
                output = args.output_dir / f"{source.stem}-{index}{extension}"
                index += 1
            used_outputs.add(output)
            export_document(result, output, args.to, args.image_mode)
            results.append({
                "source": str(source),
                "output": str(output.resolve()),
                "format": result.source_format,
                "title": result.metadata.get("title", source.stem),
                "warnings": list(result.warnings),
                "conversion": result.conversion,
                "sha256": result.sha256,
            })
        payload = {"dry_run": args.dry_run, "results": results}
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    except EbookImportError as error:
        print(json.dumps({"error": {"code": error.code, "message": str(error)}}, ensure_ascii=False), file=sys.stderr)
        return error.exit_code
    except (OSError, ValueError, RuntimeError, TypeError) as error:
        print(json.dumps({"error": {"code": "conversion_failed", "message": str(error)}}, ensure_ascii=False), file=sys.stderr)
        return 6
