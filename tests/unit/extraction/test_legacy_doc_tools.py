"""Exercise the optional converters for legacy corpus documents without external tools."""

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from bloginator.extraction import _doc_extractors as extractors


def test_antiword_returns_text_and_reports_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Use the absolute source path and pass stderr back on a failed conversion."""
    source = tmp_path / "legacy notes.doc"
    run = Mock(
        side_effect=[
            subprocess.CompletedProcess([], 0, stdout="Document text"),
            subprocess.CompletedProcess([], 1, stderr="invalid document"),
        ]
    )
    monkeypatch.setattr(extractors.subprocess, "run", run)

    assert extractors.extract_doc_with_antiword(source) == "Document text"
    run.assert_called_once_with(
        ["antiword", str(source)], capture_output=True, text=True, timeout=60
    )
    with pytest.raises(ValueError, match="antiword conversion failed: invalid document"):
        extractors.extract_doc_with_antiword(source)


@pytest.mark.parametrize(
    ("result", "output", "error"),
    [
        (0, "Extracted café notes", None),
        (0, None, "produced no output file"),
        (1, None, "conversion failed: invalid document"),
    ],
)
def test_libreoffice_output_and_failures(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    result: int,
    output: str | None,
    error: str | None,
) -> None:
    """Read UTF-8 text from the converter's temporary output and remove it afterward."""
    source = tmp_path / "notes.doc"
    output_dirs: list[Path] = []

    def convert(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        assert args[:4] == ["soffice", "--headless", "--convert-to", "txt:Text"]
        assert args[-1] == str(source)
        assert kwargs == {"capture_output": True, "text": True, "timeout": 60}
        out_dir = Path(args[args.index("--outdir") + 1])
        output_dirs.append(out_dir)
        if output is not None:
            (out_dir / "notes.txt").write_text(output, encoding="utf-8")
        return subprocess.CompletedProcess(args, result, stderr="invalid document")

    monkeypatch.setattr(extractors.subprocess, "run", convert)
    if error is None:
        assert extractors.extract_doc_with_libreoffice(source) == output
    else:
        with pytest.raises(ValueError, match=error):
            extractors.extract_doc_with_libreoffice(source)
    assert len(output_dirs) == 1
    assert not output_dirs[0].exists()


def test_legacy_conversion_falls_back_in_tool_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Prefer antiword, then LibreOffice, and finally the optional Python converter."""
    source = tmp_path / "notes.doc"
    antiword = Mock(side_effect=["antiword output", OSError("broken"), OSError("broken")])
    libreoffice = Mock(side_effect=["office output", OSError("broken"), OSError("broken")])
    textract = Mock(side_effect=[b"Python output", RuntimeError("unreadable")])
    monkeypatch.setattr(extractors.shutil, "which", lambda name: name)
    monkeypatch.setattr(extractors, "extract_doc_with_antiword", antiword)
    monkeypatch.setattr(extractors, "extract_doc_with_libreoffice", libreoffice)
    monkeypatch.setitem(sys.modules, "textract", SimpleNamespace(process=textract))

    assert extractors.extract_real_doc_file(source) == "antiword output"
    libreoffice.assert_not_called()
    assert extractors.extract_real_doc_file(source) == "office output"
    textract.assert_not_called()
    assert extractors.extract_real_doc_file(source) == "Python output"
    textract.assert_called_once_with(str(source))
    with pytest.raises(ValueError, match="textract failed to extract .*: unreadable"):
        extractors.extract_real_doc_file(source)


def test_legacy_conversion_explains_missing_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Report optional tooling when none of the conversion paths is available."""
    monkeypatch.setattr(extractors.shutil, "which", lambda _: None)
    monkeypatch.setitem(sys.modules, "textract", None)

    with pytest.raises(ValueError, match="Install antiword .* or LibreOffice"):
        extractors.extract_real_doc_file(tmp_path / "notes.doc")
