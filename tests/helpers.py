from __future__ import annotations

import base64
import io
import zipfile
import os
from pathlib import Path

from PIL import Image


def png_bytes(color: str = "red") -> bytes:
    stream = io.BytesIO()
    Image.new("RGB", (2, 2), color).save(stream, format="PNG")
    return stream.getvalue()


def make_fb2(path: Path) -> None:
    image = base64.b64encode(png_bytes()).decode("ascii")
    path.write_text(
        f'''<?xml version="1.0" encoding="utf-8"?>
<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" xmlns:xlink="http://www.w3.org/1999/xlink">
  <description><title-info><author><first-name>Ivan</first-name><last-name>Author</last-name></author><book-title>Docling Book</book-title><lang>en</lang><coverpage><image xlink:href="#cover.png"/></coverpage></title-info><document-info><id>id-1</id></document-info></description>
  <body><section id="one"><title><p>Chapter One</p></title><epigraph><p>Quote</p><text-author>Source</text-author></epigraph><p>Hello <strong>bold</strong> <a type="note" xlink:href="#n1">note</a>.</p><poem><title><p>Poem</p></title><stanza><v>Line one</v><v>Line two</v></stanza></poem><image xlink:href="#cover.png"/><table><tr><th>A</th><th>B</th></tr><tr><td rowspan="2">1</td><td>2</td></tr></table></section></body>
  <body name="notes"><section id="n1"><p>Footnote text.</p></section></body>
  <binary id="cover.png" content-type="image/png">{image}</binary>
</FictionBook>''',
        encoding="utf-8",
    )


def make_epub(path: Path) -> None:
    container = '<?xml version="1.0"?><container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OPS/content.opf"/></rootfiles></container>'
    opf = '''<package xmlns="http://www.idpf.org/2007/opf"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>EPUB Docling</dc:title><dc:creator>Author</dc:creator><dc:language>en</dc:language></metadata><manifest><item id="c" href="chapter.xhtml" media-type="application/xhtml+xml"/></manifest><spine><itemref idref="c"/></spine></package>'''
    xhtml = '<html><body><h1>Chapter</h1><p>Hello <strong>world</strong>.</p></body></html>'
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("META-INF/container.xml", container)
        archive.writestr("OPS/content.opf", opf)
        archive.writestr("OPS/chapter.xhtml", xhtml)


def write_tool(path: Path, body: str) -> None:
    path.write_text("#!/usr/bin/env python3\n" + body, encoding="utf-8")
    path.chmod(0o755)


def make_fake_mobitool(directory: Path, epub: Path) -> None:
    write_tool(
        directory / "mobitool",
        "import pathlib, shutil, sys\n"
        "if '-v' in sys.argv:\n    print('mobitool test 0.12')\n    raise SystemExit(0)\n"
        f"out = pathlib.Path(sys.argv[sys.argv.index('-o') + 1]); out.mkdir(parents=True, exist_ok=True); shutil.copy2({str(epub)!r}, out / 'converted.epub')\n",
    )
