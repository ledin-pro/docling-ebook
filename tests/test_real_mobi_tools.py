from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from pro.ledin.docling_ebook import EbookConverter

from .helpers import make_epub


pytestmark = pytest.mark.external


@pytest.mark.skipif(os.environ.get("DOCLING_EBOOK_EXTERNAL_TESTS") != "1", reason="external converter test")
def test_real_mobitool_and_calibre_docling_conversion(tmp_path: Path) -> None:
    mobitool = shutil.which("mobitool")
    calibre = shutil.which("ebook-convert")
    if not mobitool or not calibre:
        pytest.skip("mobitool and ebook-convert are both required")
    epub = tmp_path / "source.epub"
    mobi = tmp_path / "source.mobi"
    azw3 = tmp_path / "source.azw3"
    make_epub(epub)
    subprocess.run([calibre, str(epub), str(mobi)], check=True, capture_output=True, text=True, timeout=300)
    subprocess.run([calibre, str(epub), str(azw3)], check=True, capture_output=True, text=True, timeout=300)
    for source, backend in ((mobi, "mobitool"), (mobi, "calibre"), (azw3, "auto")):
        result = EbookConverter(mobi_backend=backend).convert(source)
        assert result.source_format == source.suffix[1:]
        assert result.conversion is not None
        assert result.conversion["backend"] == ("mobitool" if backend == "auto" else backend)
        assert "EPUB Docling" in result.document.export_to_markdown()
        assert result.document.export_to_dict()["origin"]["filename"] == source.name
