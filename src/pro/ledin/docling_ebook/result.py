from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field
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

    def export_to_markdown(self) -> str:
        return IMAGE_PATTERN.sub("", self._source_markdown())

    def export_referenced_markdown(self, artifacts_dir: Path) -> str:
        artifacts_dir.mkdir(parents=True, exist_ok=True)
        markdown = self._source_markdown()

        def replace_image(match: re.Match[str]) -> str:
            alt, filename = match.groups()
            asset = next((item for item in self.parsed_book.assets.values() if item.filename == filename), None)
            if asset is None:
                return ""
            (artifacts_dir / asset.filename).write_bytes(asset.data)
            return f"![{alt}]({artifacts_dir.name}/{asset.filename})"

        return IMAGE_PATTERN.sub(replace_image, markdown)

    def _source_markdown(self) -> str:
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
        return "\n\n".join(part for part in parts if part).strip() + "\n"

    def save_as_markdown(self, path: str | Path) -> None:
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(self.export_to_markdown(), encoding="utf-8")

    def save_as_referenced_markdown(self, path: str | Path, *, artifacts_dir: Path | None = None) -> None:
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        resolved_artifacts = artifacts_dir or output.parent / f"{output.stem}_artifacts"
        output.write_text(self.export_referenced_markdown(resolved_artifacts), encoding="utf-8")
