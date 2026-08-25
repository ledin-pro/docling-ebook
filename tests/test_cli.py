from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from pro.ledin.docling_ebook import cli

from .helpers import make_fb2


def run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-m", "pro.ledin.docling_ebook", *args], capture_output=True, text=True, check=False)


def test_doctor_skip_and_referenced_exports(tmp_path: Path) -> None:
    doctor = run_cli("doctor", "--json")
    assert doctor.returncode == 0
    report = json.loads(doctor.stdout)
    assert report["ocr"]["default_timeout"] == 300
    assert "secret" not in json.dumps(report)

    source = tmp_path / "book.fb2"
    make_fb2(source)
    skipped = run_cli(str(source), "--images", "skip", "--to", "md", "--output-dir", str(tmp_path / "skip"))
    assert skipped.returncode == 0, skipped.stderr
    skip_output = Path(json.loads(skipped.stdout)["results"][0]["output"])
    assert skip_output.is_file() and "![" not in skip_output.read_text(encoding="utf-8")

    referenced = run_cli(str(source), "--images", "referenced", "--to", "md", "--output-dir", str(tmp_path / "ref"))
    assert referenced.returncode == 0, referenced.stderr
    ref_output = Path(json.loads(referenced.stdout)["results"][0]["output"])
    assert "book_artifacts/cover.png" in ref_output.read_text(encoding="utf-8")
    assert (ref_output.parent / "book_artifacts" / "cover.png").is_file()


def test_cli_contract_and_prompt_validation(tmp_path: Path) -> None:
    source = tmp_path / "book.fb2"
    make_fb2(source)
    rejected = [
        [str(source)],
        [str(source), "--images", "import"],
        [str(source), "--images", "referenced", "--image-mode", "embedded"],
        [str(source), "--images", "ocr"],
        [str(source), "--images", "skip", "--ocr-prompt", "x"],
    ]
    for args in rejected:
        with pytest.raises(SystemExit):
            cli.parse_args(args)
    prompt_file = tmp_path / "prompt.txt"
    prompt_file.write_text("Recognize faithfully", encoding="utf-8")
    args = cli.parse_args([str(source), "--images", "ocr", "--ocr-prompt-file", str(prompt_file)])
    assert args.images == "ocr"
    with pytest.raises(SystemExit):
        cli.parse_args([str(source), "--images", "ocr", "--ocr-prompt", "x", "--ocr-prompt-file", str(prompt_file)])


def test_dry_run_semantics_and_errors(tmp_path: Path, capsys, monkeypatch) -> None:
    source = tmp_path / "book.fb2"
    output = tmp_path / "out"
    make_fb2(source)
    assert cli.main([str(source), "--images", "referenced", "--dry-run", "--output-dir", str(output)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["results"][0]["images_mode"] == "referenced"
    assert not list(output.iterdir())

    assert cli.main([str(tmp_path / "missing.fb2"), "--images", "skip"]) == 8
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "invalid_input"
    monkeypatch.setattr(cli.EbookConverter, "convert", lambda self, source: (_ for _ in ()).throw(RuntimeError("boom")))
    assert cli.main([str(source), "--images", "skip", "--output-dir", str(output)]) == 6
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "conversion_failed"


def test_cli_dry_run_ocr_and_non_ocr_output_modes(tmp_path: Path, capsys, monkeypatch) -> None:
    source = tmp_path / "book.fb2"
    make_fb2(source)
    module = tmp_path / "callback_plugin.py"
    module.write_text(
        "from pro.ledin.docling_ebook import OcrImageResult\n"
        "class Callback:\n"
        "    configuration_fingerprint = 'plugin-v1'\n"
        "    def recognize(self, request): return OcrImageResult('OCR TEXT')\n"
        "def factory(context): return Callback()\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    output = tmp_path / "dry"
    assert cli.main([
        str(source), "--images", "ocr", "--ocr-prompt", "prompt", "--ocr-callback", "callback_plugin:factory",
        "--dry-run", "--output-dir", str(output),
    ]) == 0
    dry = json.loads(capsys.readouterr().out)["results"][0]
    assert dry["ocr_status"] == "new" and dry["checkpoint"].endswith("book.json")
    assert not list(output.iterdir())

    for images_mode in ("skip", "referenced"):
        for output_format in ("json", "html"):
            target_dir = tmp_path / f"{images_mode}-{output_format}"
            assert cli.main([
                str(source), "--images", images_mode, "--to", output_format, "--output-dir", str(target_dir),
            ]) == 0
            result = json.loads(capsys.readouterr().out)["results"][0]
            assert Path(result["output"]).is_file()


def test_cli_rejects_invalid_ocr_values_and_empty_prompt_file(tmp_path: Path, capsys) -> None:
    source = tmp_path / "book.fb2"
    make_fb2(source)
    with pytest.raises(SystemExit):
        cli.parse_args([str(source), "--images", "ocr", "--ocr-timeout", "0", "--ocr-prompt", "x"])
    capsys.readouterr()
    with pytest.raises(SystemExit):
        cli.parse_args([str(source), "--images", "ocr", "--ocr-max-attempts", "0", "--ocr-prompt", "x"])
    capsys.readouterr()
    prompt = tmp_path / "empty.txt"
    prompt.write_text("  ", encoding="utf-8")
    assert cli.main([
        str(source), "--images", "ocr", "--ocr-prompt-file", str(prompt), "--output-dir", str(tmp_path / "out")
    ]) == 7
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "ocr_failed"


def test_custom_callback_cli_ocr_all_formats(tmp_path: Path, capsys, monkeypatch) -> None:
    source = tmp_path / "book.fb2"
    make_fb2(source)
    module = tmp_path / "callback_plugin.py"
    module.write_text(
        "from pro.ledin.docling_ebook import OcrImageResult\n"
        "class Callback:\n"
        "    configuration_fingerprint = 'plugin-v1'\n"
        "    def recognize(self, request): return OcrImageResult('OCR TEXT', provider='offline', model='fixture', version='1')\n"
        "def factory(context): return Callback()\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    for output_format in ("md", "json", "html"):
        output = tmp_path / output_format
        assert cli.main([
            str(source), "--images", "ocr", "--ocr-prompt", "faithful", "--ocr-callback", "callback_plugin:factory",
            "--to", output_format, "--output-dir", str(output),
        ]) == 0
        payload = json.loads(capsys.readouterr().out)
        item = payload["results"][0]
        assert item["ocr_status"] == "completed"
        assert item["image_occurrences"] == 2 and item["unique_images"] == 1
        target = Path(item["output"])
        content = target.read_text(encoding="utf-8")
        assert "OCR TEXT" in content
        assert "data:image" not in content
        assert Path(item["checkpoint"]).is_file()


def test_package_version_unknown(monkeypatch) -> None:
    from importlib.metadata import PackageNotFoundError

    monkeypatch.setattr(cli, "version", lambda name: (_ for _ in ()).throw(PackageNotFoundError(name)))
    assert cli.package_version("missing") == "unknown"


def test_cli_requires_input_and_handles_duplicate_stems(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        cli.parse_args([])
    assert cli._base_output(tmp_path, "book", set()) == "book"
    assert cli._base_output(tmp_path, "book", {"book"}) == "book-2"
