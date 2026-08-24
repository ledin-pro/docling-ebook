from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from pro.ledin.docling_ebook import cli

from .helpers import make_fb2


def run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-m", "pro.ledin.docling_ebook", *args], capture_output=True, text=True, check=False)


def test_doctor_and_markdown_export(tmp_path: Path) -> None:
    doctor = run_cli("doctor", "--json")
    assert doctor.returncode == 0
    report = json.loads(doctor.stdout)
    assert report["docling_version"]
    assert report["stock_docling_cli_supports_external_ebook_formats"] is False

    source = tmp_path / "book.fb2"
    output = tmp_path / "out"
    make_fb2(source)
    result = run_cli(str(source), "--to", "md", "--output-dir", str(output), "--image-mode", "embedded")
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    target = Path(payload["results"][0]["output"])
    assert target.is_file()
    assert "Docling Book" in target.read_text(encoding="utf-8")


def test_dry_run_writes_no_output(tmp_path: Path) -> None:
    source = tmp_path / "book.fb2"
    output = tmp_path / "out"
    make_fb2(source)
    result = run_cli(str(source), "--dry-run", "--output-dir", str(output))
    assert result.returncode == 0
    assert output.is_dir()
    assert not list(output.iterdir())


def test_cli_main_json_html_and_errors(tmp_path: Path, capsys) -> None:
    source = tmp_path / "book.fb2"
    make_fb2(source)
    assert cli.main(["doctor", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["supported_formats"]

    output = tmp_path / "out"
    assert cli.main([str(source), "--to", "json", "--output-dir", str(output), "--image-mode", "embedded"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert Path(payload["results"][0]["output"]).suffix == ".json"
    assert cli.main([str(source), "--to", "html", "--output-dir", str(output)]) == 0
    assert Path(json.loads(capsys.readouterr().out)["results"][0]["output"]).suffix == ".html"

    assert cli.main([str(tmp_path / "missing.fb2")]) == 8
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "invalid_input"


def test_package_version_unknown(monkeypatch) -> None:
    from importlib.metadata import PackageNotFoundError

    monkeypatch.setattr(cli, "version", lambda name: (_ for _ in ()).throw(PackageNotFoundError(name)))
    assert cli.package_version("missing") == "unknown"


def test_cli_dry_run_referenced_and_generic_error(tmp_path: Path, capsys, monkeypatch) -> None:
    source = tmp_path / "book.fb2"
    make_fb2(source)
    output = tmp_path / "out"
    assert cli.main([str(source), "--dry-run", "--output-dir", str(output)]) == 0
    assert json.loads(capsys.readouterr().out)["dry_run"] is True
    assert cli.main([str(source), "--to", "md", "--image-mode", "referenced", "--output-dir", str(output)]) == 0
    assert Path(json.loads(capsys.readouterr().out)["results"][0]["output"]).is_file()

    monkeypatch.setattr(cli.EbookConverter, "convert", lambda self, source: (_ for _ in ()).throw(RuntimeError("boom")))
    assert cli.main([str(source), "--output-dir", str(output)]) == 6
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "conversion_failed"


def test_cli_requires_input() -> None:
    import pytest

    with pytest.raises(SystemExit):
        cli.parse_args([])
