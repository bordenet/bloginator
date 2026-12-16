"""Tests for source selection and progress reporting during corpus extraction."""

from io import StringIO
from pathlib import Path
from unittest.mock import Mock

import pytest
from rich.console import Console

from bloginator.cli import _extract_config_helpers as helpers
from bloginator.cli.error_reporting import ErrorCategory, ErrorTracker, SkipCategory
from bloginator.corpus_config import CorpusConfig, CorpusSource, ExtractionSettings


@pytest.fixture
def console() -> Console:
    return Console(file=StringIO(), width=120, record=True)


def test_load_config_reports_missing_file(tmp_path: Path, console: Console) -> None:
    """Keep the original exception and show actionable configuration output."""
    with pytest.raises(FileNotFoundError):
        helpers.load_config(tmp_path / "missing.yaml", ErrorTracker(), console)

    assert "Configuration Error" in console.export_text()


def test_load_config_displays_source_tags(tmp_path: Path, console: Console) -> None:
    """Show the first three tags and the count of remaining tags."""
    path = tmp_path / "corpus.yaml"
    path.write_text(
        "sources:\n"
        "  - {name: notes, path: notes, tags: [team, delivery, process, tracking]}\n"
        "  - {name: examples, path: examples}\n",
        encoding="utf-8",
    )
    config = helpers.load_config(path, ErrorTracker(), console)
    helpers.display_sources_table(config.sources, console)
    output = console.export_text()

    assert "notes" in output
    assert "examples" in output
    assert "team, delivery, process +1" in output
    assert "tracking" not in output


def test_resolve_source_uses_shadow_then_reports_missing(
    tmp_path: Path, console: Console, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Use an available shadow copy and record sources absent from both locations."""
    shadow_root = tmp_path / "shadow"
    monkeypatch.setattr(helpers, "SHADOW_COPY_ROOT", shadow_root)
    source = CorpusSource(name="offline notes", path=str(tmp_path / "original"))
    tracker = ErrorTracker()

    assert helpers.resolve_source_path(source, tmp_path, tracker, console) is None
    assert tracker.total_skipped == 1
    assert "offline notes" in tracker.skipped[SkipCategory.PATH_NOT_FOUND][0]

    shadow = shadow_root / "local" / source.path.lstrip("/")
    shadow.mkdir(parents=True)
    assert helpers.resolve_source_path(source, tmp_path, tracker, console) == shadow
    assert "Using shadow copy" in console.export_text()


def test_resolve_source_reports_path_errors(
    tmp_path: Path, console: Console, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep path errors in the tracker so other sources can still be processed."""
    tracker = ErrorTracker()
    source = CorpusSource(name="protected notes", path="private")
    monkeypatch.setattr(CorpusSource, "resolve_path", Mock(side_effect=PermissionError("private")))

    assert helpers.resolve_source_path(source, tmp_path, tracker, console) is None
    assert tracker.total_errors == 1
    assert tracker.errors[ErrorCategory.PERMISSION_DENIED][0][0] == "source 'protected notes'"
    assert "PermissionError" in console.export_text()


def test_collect_files_routes_only_smb_to_mount_resolver(
    tmp_path: Path, console: Console, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Collect mounted files and keep unsupported URLs or failed mounts empty."""
    path = tmp_path / "notes.md"
    path.touch()
    resolver = Mock(side_effect=[None, path])
    monkeypatch.setattr(helpers, "resolve_smb_path", resolver)
    config = CorpusConfig(sources=[])
    tracker = ErrorTracker()
    source = CorpusSource(name="network notes", path="smb://example.test/share", type="url")

    assert helpers.resolve_source_path(source, tmp_path, tracker, console) == source.path
    assert helpers.collect_source_files("https://example.test/notes", config, tracker) == []
    resolver.assert_not_called()
    assert helpers.collect_source_files(source.path, config, tracker) == []
    assert helpers.collect_source_files(source.path, config, tracker) == [path]
    assert resolver.call_count == 2


def test_collect_files_filters_directories_and_single_temporary_files(tmp_path: Path) -> None:
    """Respect extraction rules for mixed sources and ignore marked subtrees."""
    valid = tmp_path / "notes.MD"
    temporary = tmp_path / "~$notes.docx"
    hidden = tmp_path / "hidden"
    hidden.mkdir()
    for path in [
        valid,
        temporary,
        tmp_path / "draft_notes.md",
        tmp_path / "notes.bin",
        hidden / ".bloginator-ignore",
        hidden / "hidden.md",
    ]:
        path.touch()
    config = CorpusConfig(
        sources=[],
        extraction=ExtractionSettings(include_extensions=[".md"], ignore_patterns=["draft_*"]),
    )
    tracker = ErrorTracker()

    assert helpers.collect_source_files(tmp_path, config, tracker) == [valid]
    assert tracker.skipped[SkipCategory.TEMP_FILE] == [temporary.name]
    assert tracker.skipped[SkipCategory.IGNORE_PATTERN] == ["draft_notes.md"]
    assert tracker.skipped[SkipCategory.UNSUPPORTED_EXTENSION] == ["notes.bin (.bin)"]
    assert helpers.collect_source_files(temporary, config, ErrorTracker()) == []


def test_process_sources_totals_files_and_omits_unavailable_sources(
    tmp_path: Path, console: Console, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Aggregate results and pass extraction options through to the file engine."""
    files = [tmp_path / name for name in ("first.txt", "second.txt")]
    for path in files:
        path.touch()
    (tmp_path / "empty").mkdir()
    sources = [CorpusSource(name=path.stem, path=path.name, type="file") for path in files] + [
        CorpusSource(name="empty", path="empty"),
        CorpusSource(name="absent", path="absent"),
    ]
    config = CorpusConfig(sources=sources)
    tracker = ErrorTracker()
    output = tmp_path / "output"
    extract = Mock(side_effect=[(1, 0, 0), (0, 2, 3)])
    monkeypatch.setattr(helpers, "extract_source_files", extract)

    result = helpers.process_all_sources(
        sources, tmp_path, output, config, {}, True, tracker, console, verbose=True
    )

    assert result == (1, 2, 3)
    assert extract.call_count == 2
    for call, path, source in zip(extract.call_args_list, files, sources, strict=False):
        assert call.kwargs["files"] == [path]
        assert call.kwargs["source_cfg"] == source
        assert call.kwargs["output"] == output
        assert call.kwargs["force"] is True
        assert call.kwargs["verbose"] is True
    assert tracker.total_skipped == 1
    assert "No files found in 'empty'" in console.export_text()
