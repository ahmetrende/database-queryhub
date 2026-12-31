"""The public tree shows the Warm theme in What's-new screenshots.

The source tree keeps the default-theme copy at docs/whatsnew/<name>.png. A
Warm copy at docs/whatsnew/oss/<name>.png replaces it in the export.
"""
import importlib.util
import pathlib

import pytest

_PATH = (pathlib.Path(__file__).resolve().parents[1]
         / "scripts" / "export_independent_repo.py")
needs_exporter = pytest.mark.skipif(
    not _PATH.exists(), reason="this tree has no export script")


def _exporter():
    spec = importlib.util.spec_from_file_location("_export_repo", _PATH)
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
    except Exception:  # pragma: no cover - dependency missing in this env
        pytest.skip("the exporter needs its own imports")
    return mod


def _overlay():
    return _exporter().whatsnew_overlay


@needs_exporter
def test_a_warm_copy_replaces_the_private_copy():
    files = [
        "docs/whatsnew/a-before.png",
        "docs/whatsnew/oss/a-before.png",
        "docs/whatsnew/b-after.png",
    ]
    skip, dest = _overlay()(files)
    assert skip == {"docs/whatsnew/a-before.png"}
    assert dest == {"docs/whatsnew/oss/a-before.png": "docs/whatsnew/a-before.png"}


@needs_exporter
def test_a_file_without_a_warm_copy_is_exported_as_it_is():
    skip, dest = _overlay()(["docs/whatsnew/README.md", "README.md"])
    assert skip == set()
    assert dest == {}


@needs_exporter
def test_an_image_with_no_public_copy_is_named():
    exp = _exporter()
    files = [
        "docs/whatsnew/a-after.png",
        "docs/whatsnew/oss/a-after.png",
        "docs/whatsnew/b-after.png",
        "docs/whatsnew/c.GIF",
        "docs/whatsnew/README.md",
        "docs/OPERATIONS.md",
    ]
    assert exp.whatsnew_without_copy(files) == [
        "docs/whatsnew/b-after.png", "docs/whatsnew/c.GIF"]


@needs_exporter
def test_every_tracked_image_has_a_public_copy():
    exp = _exporter()
    assert exp.whatsnew_without_copy(exp.tracked_files()) == []


@needs_exporter
def test_the_export_stops_before_it_touches_the_public_tree(tmp_path, monkeypatch, capsys):
    exp = _exporter()
    keep = tmp_path / "keep.txt"
    keep.write_text("x")
    monkeypatch.setattr(exp, "DST", tmp_path)
    monkeypatch.setattr(exp, "tracked_files", lambda: ["docs/whatsnew/b-after.png"])
    # The export stops earlier when the checkout is a subfolder of a larger
    # repository. This test is about the image check, so it skips that stop.
    monkeypatch.setattr(exp, "in_subfolder", lambda: False)
    assert exp.main() == 1
    assert keep.read_text() == "x"
    assert "docs/whatsnew/b-after.png" in capsys.readouterr().err
