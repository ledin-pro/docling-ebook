from __future__ import annotations

import json
from pathlib import Path

import jsonschema

from pro.ledin.docling_ebook import cli

from .helpers import make_fb2


ROOT = Path(__file__).parents[1]


def schema(name: str) -> dict:
    return json.loads((ROOT / "schemas" / name).read_text(encoding="utf-8"))


def test_doctor_and_conversion_schemas(tmp_path: Path, capsys) -> None:
    jsonschema.validate(cli.doctor(), schema("doctor-result.schema.json"))
    source = tmp_path / "book.fb2"
    make_fb2(source)
    assert cli.main([str(source), "--images", "skip", "--dry-run"]) == 0
    jsonschema.validate(json.loads(capsys.readouterr().out), schema("conversion-result.schema.json"))


def test_error_schema(tmp_path: Path, capsys) -> None:
    assert cli.main([str(tmp_path / "missing.fb2"), "--images", "skip"]) == 8
    jsonschema.validate(json.loads(capsys.readouterr().err), schema("error.schema.json"))
