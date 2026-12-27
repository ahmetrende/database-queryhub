"""The metrics dashboard build writes where METRICS_DASHBOARD_OUT says.

A service user reads the repository through a read-only mount. The build must
then write the page in another folder, and the publish script must upload
that same file.
"""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILDER = ROOT / "scripts" / "build_metrics_dashboard.py"
PUBLISHER = ROOT / "scripts" / "publish_metrics_dashboard.sh"


def _builder():
    spec = importlib.util.spec_from_file_location("build_metrics_dashboard", BUILDER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_default_is_the_repository_folder(monkeypatch):
    monkeypatch.delenv("METRICS_DASHBOARD_OUT", raising=False)
    mod = _builder()
    assert mod.out_path() == ROOT / "metrics_dashboard.html"


def test_empty_value_is_the_default(monkeypatch):
    monkeypatch.setenv("METRICS_DASHBOARD_OUT", "  ")
    mod = _builder()
    assert mod.out_path() == ROOT / "metrics_dashboard.html"


def test_variable_moves_the_file(monkeypatch, tmp_path, capsys):
    target = tmp_path / "page.html"
    monkeypatch.setenv("METRICS_DASHBOARD_OUT", str(target))
    mod = _builder()
    monkeypatch.setattr(mod, "fetch_payload", lambda: {"rows": []})
    monkeypatch.setattr(mod, "render", lambda payload: "<html>ok</html>")

    assert mod.main() == 0

    assert target.read_text(encoding="utf-8") == "<html>ok</html>"
    assert str(target) in capsys.readouterr().out


def test_publish_script_uploads_the_file_that_the_build_wrote():
    text = PUBLISHER.read_text(encoding="utf-8")
    export = 'export METRICS_DASHBOARD_OUT="${METRICS_DASHBOARD_OUT:-${REPO_DIR}/metrics_dashboard.html}"'
    assert export in text
    # The export comes after the env files, so a value in the env file wins,
    # and before the build, so the build sees it.
    assert text.index("dashboard.env ] &&") < text.index(export) < text.index("build_metrics_dashboard.py")
    assert 'DASHBOARD_HTML="$METRICS_DASHBOARD_OUT"' in text
