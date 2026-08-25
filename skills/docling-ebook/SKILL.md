---
name: docling-ebook
description: Convert EPUB, FB2, FB2.ZIP/FBZ, and DRM-free MOBI/AZW/AZW3 books into native DoclingDocument objects or Docling Markdown, JSON, and HTML. Always use this skill when the user explicitly asks to process an ebook with Docling, create a DoclingDocument from a book, export a book through Docling, use Docling chunking/integrations on an ebook, OCR ebook images, or invokes `docling-ebook`. Use `ebook-import` instead for an Obsidian corpus with deterministic source preservation and import/skip image policy. Do not use for PDF/scans, KFX, AZW4, PRC, or DRM removal.
compatibility: Requires `pro-ledin-docling-ebook`, Python 3.10+, and optionally `mobitool`, Calibre, or the `[ocr]` extra for prompt-driven image OCR.
---

# Docling Ebook

Use `docling-ebook` to convert supported ebooks through a native
`DoclingDocument` backend.

## Workflow

1. Confirm the input is EPUB, FB2, FB2.ZIP/FBZ, MOBI, AZW, or AZW3.
2. Ask the user to choose exactly one image policy: `skip`, `referenced`, or `ocr`.
3. For `ocr`, collect a non-empty prompt via `--ocr-prompt` or `--ocr-prompt-file`; optionally collect a trusted `module:factory` callback and JSON config.
4. For MOBI/AZW/AZW3 or OCR, run `docling-ebook doctor --json` and report converter/OCR capability.
5. Run a dry run and report detected format, title, image occurrences, checkpoint path, warnings, and conversion provenance.
6. Obtain confirmation before writing output files.
7. Run the real conversion and report every output path, source hash, warnings, checkpoint status, attempts, and backend provenance.
8. Preserve source order and wording. OCR replaces each picture, including the cover, with callback text; do not summarize, translate, classify, or interpret the book during conversion.

## Commands

```bash
docling-ebook doctor --json

docling-ebook book.fb2 \
  --dry-run \
  --images referenced \
  --to md \
  --output-dir ./out

docling-ebook book.fb2 \
  --images referenced \
  --to md \
  --output-dir ./out
```

For OCR with the built-in optional adapter:

```bash
docling-ebook book.fb2 \
  --images ocr \
  --ocr-prompt-file prompt.txt \
  --ocr-timeout 300 \
  --ocr-max-attempts 3 \
  --output-dir ./out
```

The default checkpoint is `<stem>.json`; use `--ocr-checkpoint PATH` to change
it and `--restart-ocr` after changing source, prompt, model, or callback config.
For a custom callback, use `--ocr-callback module:factory` and optionally
`--ocr-callback-config config.json`. The factory must return a synchronous
callback with `recognize(request)` and a stable `configuration_fingerprint`.

For MOBI-family books:

```bash
docling-ebook book.azw3 \
  --images referenced \
  --mobi-backend auto \
  --to json \
  --output-dir ./out
```

## Rules

- `auto` prefers `mobitool` and falls back to Calibre for ordinary conversion failures.
- DRM failures are terminal and must not fall back to bypass tooling.
- The package builds chapter/section groups, tables, pictures, links, poems, and footnotes directly in DoclingDocument.
- `--images skip` produces no picture items.
- `--images referenced` creates an artifacts directory beside the exported document.
- `--images ocr` keeps a resumable DoclingDocument checkpoint and exports Markdown, JSON, or HTML from the transformed document without image artifacts.
- `ebook-import` owns only deterministic Obsidian import/skip; it does not duplicate this OCR workflow.
- The stock `docling --from fb2` CLI is not extended because Docling does not currently expose third-party input-format registration.
- Never claim that this package is an OCR/layout pluggy plugin; it is a document backend extension with its own API and CLI.
