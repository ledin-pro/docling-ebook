from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field
import base64
import re
from pathlib import Path
from typing import Any

from docling_core.types.doc import DoclingDocument
from pro.ledin.ebook_import import ParsedBook


IMAGE_PATTERN = re.compile(r"!\[([^\]]*)\]\(\.\./media/([^)]+)\)")


@dataclass(frozen=True)
class EbookConversionResult:
    document: DoclingDocument
    source: Path | None
    source_format: str
    metadata: dict[str, Any]
    warnings: tuple[str, ...]
    conversion: dict[str, str] | None
    sha256: str
    parsed_book: ParsedBook = field(repr=False)

    def export_to_markdown(self, *, image_mode: str = "placeholder", artifacts_dir: Path | None = None) -> str:
        title = self.metadata.get("title") or (self.source.stem if self.source else "Book")
        parts = [f"# {title}"]
        for chapter in self.parsed_book.chapters:
            content = re.sub(
                r"^(#{1,6})(?=\s)",
                lambda match: "#" * min(6, len(match.group(1)) + 1),
                chapter.markdown.strip(),
                flags=re.MULTILINE,
            )
            parts.extend([f"## {chapter.title}", content])
        markdown = "\n\n".join(part for part in parts if part).strip() + "\n"

        def replace_image(match: re.Match[str]) -> str:
            alt, filename = match.groups()
            asset = next((item for item in self.parsed_book.assets.values() if item.filename == filename), None)
            if asset is None or image_mode == "placeholder":
                return "<!-- image -->"
            if image_mode == "embedded":
                encoded = base64.b64encode(asset.data).decode("ascii")
                return f"![{alt}](data:{asset.media_type};base64,{encoded})"
            if image_mode == "referenced":
                if artifacts_dir is None:
                    raise ValueError("artifacts_dir is required for referenced images")
                artifacts_dir.mkdir(parents=True, exist_ok=True)
                (artifacts_dir / asset.filename).write_bytes(asset.data)
                return f"![{alt}]({artifacts_dir.name}/{asset.filename})"
            raise ValueError(f"Unsupported image mode: {image_mode}")

        return IMAGE_PATTERN.sub(replace_image, markdown)

    def save_as_markdown(self, path: str | Path, *, image_mode: str = "placeholder", artifacts_dir: Path | None = None) -> None:
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        if image_mode == "referenced" and artifacts_dir is None:
            artifacts_dir = output.parent / f"{output.stem}_artifacts"
        output.write_text(self.export_to_markdown(image_mode=image_mode, artifacts_dir=artifacts_dir), encoding="utf-8")
