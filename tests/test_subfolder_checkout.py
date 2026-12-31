"""The repository tools give correct results when the checkout is a subfolder.

A checkout is usually the top of its git repository. It can also be one folder
of a larger repository. Git then prints paths from the top of that repository,
and `git log` returns the commits of all folders. A tool that expects the usual
layout does not fail there. It gives a wrong result and prints no error.

Each test builds a small repository with this project in the folder `svc/` and
a second project in the folder `other/`.
"""
from __future__ import annotations

import importlib.util
import os
import pathlib
import shutil
import subprocess

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[1]
_SCANNER = _ROOT / "scripts" / "check_repo_clean.py"
_FRESH = _ROOT / "scripts" / "check_changelog_fresh.py"
_EXPORT = _ROOT / "scripts" / "export_independent_repo.py"
_HOOKS = _ROOT / "scripts" / "hooks"
_INSTALL = _ROOT / "scripts" / "install_hooks.sh"
_CHECK_PR = _ROOT / "scripts" / "check_pr.sh"

# Not every copy of this tree has every operator tool. A test for a tool that
# is absent is skipped.
needs_scanner = pytest.mark.skipif(not _SCANNER.exists(),
                                   reason="this tree has no check_repo_clean.py")
needs_fresh = pytest.mark.skipif(not _FRESH.exists(),
                                 reason="this tree has no check_changelog_fresh.py")
needs_export = pytest.mark.skipif(not _EXPORT.exists(),
                                  reason="this tree has no export script")
needs_install = pytest.mark.skipif(not _INSTALL.exists(),
                                   reason="this tree has no install_hooks.sh")
needs_check_pr = pytest.mark.skipif(not _CHECK_PR.exists(),
                                    reason="this tree has no check_pr.sh")


def _load(path: pathlib.Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _git(cwd, *args):
    return subprocess.run(("git", *args), cwd=str(cwd), capture_output=True,
                          text=True, check=True).stdout.strip()


def _commit(repo, rel, text, message):
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", message)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture()
def big_repo(tmp_path):
    """A repository with two folders. `svc/` is the checkout under test."""
    repo = tmp_path / "big"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "T")
    _git(repo, "config", "commit.gpgsign", "false")
    _commit(repo, "svc/src/app.py", "x = 1\n", "add the service")
    _commit(repo, "other/notes.txt", "a\n", "change the other folder")
    return repo


# ---------------------------------------------------------------------------
# check_repo_clean.py
# ---------------------------------------------------------------------------

@needs_scanner
def test_the_scanner_reads_only_the_commits_of_its_folder(big_repo, monkeypatch):
    crc = _load(_SCANNER, "crc_subfolder")
    monkeypatch.delenv("QH_SCAN_REV_RANGE", raising=False)
    monkeypatch.setattr(crc, "SCAN_ROOT", big_repo / "svc")

    assert crc._path_limit() == ["--", "."]
    bodies = [body.strip() for _sha, body in crc._commit_messages()]
    assert bodies == ["add the service"]


@needs_scanner
def test_the_scanner_reads_all_commits_at_the_top(big_repo, monkeypatch):
    """A path limit at the top would drop merge commits. There is none."""
    crc = _load(_SCANNER, "crc_top")
    monkeypatch.delenv("QH_SCAN_REV_RANGE", raising=False)
    monkeypatch.setattr(crc, "SCAN_ROOT", big_repo)

    assert crc._path_limit() == []
    assert len(crc._commit_messages()) == 2


@needs_scanner
def test_the_scanner_accepts_a_subfolder_as_root(big_repo, monkeypatch, capsys):
    crc = _load(_SCANNER, "crc_root")
    monkeypatch.setattr(crc, "SCAN_ROOT", crc.SCAN_ROOT, raising=False)
    monkeypatch.delenv("QH_SCAN_REV_RANGE", raising=False)

    code = crc.main(["--static-only", "--root", str(big_repo / "svc")])
    out = capsys.readouterr().out
    assert code == 0, out
    assert "Scanning 1 files" in out, out
    assert "Scanning 1 commit message(s)." in out, out


@needs_scanner
def test_the_scanner_refuses_a_root_outside_git(tmp_path, monkeypatch, capsys):
    crc = _load(_SCANNER, "crc_nogit")
    monkeypatch.setattr(crc, "SCAN_ROOT", crc.SCAN_ROOT, raising=False)
    plain = tmp_path / "plain"
    plain.mkdir()
    # A parent folder of the temporary directory must not count as a repository.
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))

    assert crc.main(["--static-only", "--root", str(plain)]) == 2
    assert "is not inside a git repository" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# check_changelog_fresh.py
# ---------------------------------------------------------------------------

@needs_fresh
def test_the_changelog_check_sees_a_user_facing_commit_in_a_subfolder(
        big_repo, monkeypatch):
    """Paths from the top of the repository match no pattern of the check.

    `svc/tests/test_x.py` is not `tests/*`, so an internal commit looked
    user-facing. `--relative` gives `tests/test_x.py`.
    """
    fresh = _load(_FRESH, "fresh_subfolder")
    monkeypatch.setattr(fresh, "_ROOT", big_repo / "svc")
    _commit(big_repo, "svc/tests/test_x.py", "pass\n", "add a test")
    shown = _commit(big_repo, "svc/src/app.py", "x = 2\n", "show the new value")

    found = fresh.commits_since("HEAD", "2000-01-01")
    subjects = [subject for _sha, _date, subject in found]
    assert subjects == ["show the new value", "add the service"], found
    assert shown.startswith(found[0][0])


# ---------------------------------------------------------------------------
# the hooks
# ---------------------------------------------------------------------------

def _install_stub_checkout(repo, hook_name):
    """Put one hook and a scanner that prints its own path into `svc/`."""
    hooks = repo / "svc" / "scripts" / "hooks"
    hooks.mkdir(parents=True, exist_ok=True)
    shutil.copy(_HOOKS / hook_name, hooks / hook_name)
    (hooks / hook_name).chmod(0o755)
    stub = repo / "svc" / "scripts" / "check_repo_clean.py"
    stub.write_text("import os, sys\n"
                    "print('SCANNER', os.path.abspath(__file__))\n"
                    "print('CWD', os.getcwd())\n")
    return hooks / hook_name


def _run_hook(hook, cwd, home, *args):
    env = {"PATH": os.environ["PATH"], "HOME": str(home),
           # No denylist file and no environment file: the stub needs neither.
           "QH_DENYLIST_ENV": str(home / "absent.env")}
    return subprocess.run([str(hook), *args], cwd=str(cwd), env=env,
                          capture_output=True, text=True)


@pytest.mark.parametrize("hook_name", ["commit-msg", "pre-push"])
def test_a_hook_runs_the_scanner_of_its_own_checkout(big_repo, tmp_path, hook_name):
    if not (_HOOKS / hook_name).exists():
        pytest.skip(f"this tree has no {hook_name} hook")
    hook = _install_stub_checkout(big_repo, hook_name)
    message = tmp_path / "msg"
    message.write_text("a message\n")

    # Git starts a hook at the top of the repository.
    done = _run_hook(hook, big_repo, tmp_path, str(message))
    assert done.returncode == 0, done.stderr
    scanner = big_repo / "svc" / "scripts" / "check_repo_clean.py"
    assert f"SCANNER {scanner}" in done.stdout, done.stdout + done.stderr
    if hook_name == "pre-push":
        assert f"CWD {big_repo / 'svc'}" in done.stdout, done.stdout


@needs_install
def test_install_hooks_stops_in_a_subfolder(big_repo, tmp_path):
    scripts = big_repo / "svc" / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    shutil.copy(_INSTALL, scripts / "install_hooks.sh")
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "QH_FORCE": "1"}

    done = subprocess.run(["bash", str(scripts / "install_hooks.sh")],
                          cwd=str(big_repo), env=env, capture_output=True, text=True)
    assert done.returncode == 1, done.stdout + done.stderr
    assert "subfolder of a larger repository" in done.stdout
    unset = subprocess.run(["git", "config", "--get", "core.hooksPath"],
                           cwd=str(big_repo), capture_output=True, text=True)
    assert unset.stdout.strip() == ""
    assert not (tmp_path / ".config").exists()


# ---------------------------------------------------------------------------
# check_pr.sh and the export
# ---------------------------------------------------------------------------

@needs_check_pr
def test_check_pr_reads_paths_from_its_own_checkout():
    """Source checks: the script needs a remote and a denylist to run."""
    body = _CHECK_PR.read_text(encoding="utf-8")
    assert "git rev-parse --show-toplevel" not in body
    assert 'PREFIX=$(git rev-parse --show-prefix)' in body
    assert '--root "$WT/$PREFIX"' in body
    for line in body.splitlines():
        if "git diff " in line and not line.lstrip().startswith("#"):
            assert "--relative" in line, line


@needs_export
def test_the_export_does_not_run_in_a_subfolder(big_repo, monkeypatch, capsys):
    try:
        export = _load(_EXPORT, "export_subfolder")
    except Exception:  # pragma: no cover - an import of the script is missing
        pytest.skip("the export script needs its own imports")
    monkeypatch.setattr(export, "SRC", big_repo / "svc")
    monkeypatch.setattr(export, "DST", big_repo / "database-copy")

    assert export.in_subfolder() is True
    assert export.main() == 1
    assert "subfolder of a larger repository" in capsys.readouterr().err
    assert not (big_repo / "database-copy").exists()


@needs_export
def test_the_export_sees_a_usual_checkout(big_repo, monkeypatch):
    try:
        export = _load(_EXPORT, "export_top")
    except Exception:  # pragma: no cover - an import of the script is missing
        pytest.skip("the export script needs its own imports")
    monkeypatch.setattr(export, "SRC", big_repo)
    assert export.in_subfolder() is False
