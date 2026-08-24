---
name: docling-ebook
description: Convert EPUB, FB2, FB2.ZIP/FBZ, and DRM-free MOBI/AZW/AZW3 books into native DoclingDocument objects or Docling Markdown, JSON, and HTML. Always use this skill when the user explicitly asks to process an ebook with Docling, create a DoclingDocument from a book, export a book through Docling, use Docling chunking/integrations on an ebook, or invokes `docling-ebook`. Use `ebook-import` instead when the goal is an Obsidian corpus with source preservation and per-book image OCR workflow. Do not use for PDF/scans, KFX, AZW4, PRC, or DRM removal.
compatibility: Requires `pro-ledin-docling-ebook`, Python 3.10+, and optionally `mobitool` or Calibre for DRM-free MOBI/AZW/AZW3.
---

# Docling Ebook

Use `docling-ebook` to convert supported ebooks through a native
`DoclingDocument` backend.

## Workflow

1. Confirm the input is EPUB, FB2, FB2.ZIP/FBZ, MOBI, AZW, or AZW3.
2. Ask whether source images should enter the DoclingDocument: `import` or `skip`.
3. Ask for the output format: Markdown, JSON, or HTML, and the Docling image mode: placeholder, embedded, or referenced.
4. For MOBI/AZW/AZW3, run `docling-ebook doctor --json` and report the selected converter.
5. Run a dry run and report detected format, title, chapter count, warnings, and conversion provenance.
6. Obtain confirmation before writing output files.
7. Run the real conversion and report every output path, source hash, warnings, and backend provenance.
8. Preserve source order and wording. Do not summarize, translate, classify, or interpret the book during conversion.

## Commands

```bash
docling-ebook doctor --json

docling-ebook book.fb2 \
  --dry-run \
  --images import \
  --to md \
  --image-mode embedded \
  --output-dir ./out

docling-ebook book.fb2 \
  --images import \
  --to md \
  --image-mode embedded \
  --output-dir ./out
```

For MOBI-family books:

```bash
docling-ebook book.azw3 \
  --mobi-backend auto \
  --to json \
  --output-dir ./out
```

## Rules

- `auto` prefers `mobitool` and falls back to Calibre for ordinary conversion failures.
- DRM failures are terminal and must not fall back to bypass tooling.
- The package builds chapter/section groups, tables, pictures, links, poems, and footnotes directly in DoclingDocument.
- `--images skip` produces no picture items.
- `--image-mode referenced` creates an artifacts directory beside the exported document.
- The stock `docling --from fb2` CLI is not extended because Docling does not currently expose third-party input-format registration.
- Never claim that this package is an OCR/layout pluggy plugin; it is a document backend extension with its own API and CLI.
