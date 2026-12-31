"""The two changelog checks find the changelog file without the master key.

`scripts/check_changelog_fresh.py` and `scripts/check_changelog_style.py` ask
the app's module for the path, because a bot setting can move the file. The
import of that module loads the bot configuration, and the configuration tries
to open the master key when the encrypted settings file exists. A run with no
bot database address cannot read the setting, so it must not import the module.
"""
import builtins
import importlib.util
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, _SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(params=["check_changelog_fresh", "check_changelog_style"])
def check(request):
    return _load(request.param)


@pytest.mark.parametrize("value", [None, "", "   "])
def test_no_bot_database_means_no_import_of_the_bot_package(check, monkeypatch, value):
    if value is None:
        monkeypatch.delenv("BOT_DB_HOST", raising=False)
    else:
        monkeypatch.setenv("BOT_DB_HOST", value)
    asked = []
    real_import = builtins.__import__

    def record(name, *args, **kwargs):
        if name.startswith("queryhub"):
            asked.append(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", record)
    assert check._source_path() == check._ROOT.parent / "site" / "changelog.json"
    assert asked == []


def test_with_a_bot_database_the_app_module_gives_the_path(check, monkeypatch):
    from queryhub.web import changelog
    monkeypatch.setenv("BOT_DB_HOST", "db.example.test")
    monkeypatch.setattr(changelog, "_source_path", lambda: Path("/srv/site/moved.json"))
    assert check._source_path() == Path("/srv/site/moved.json")


def test_a_failed_lookup_gives_the_default_path(check, monkeypatch):
    from queryhub.web import changelog

    def fail():
        raise RuntimeError("no database")

    monkeypatch.setenv("BOT_DB_HOST", "db.example.test")
    monkeypatch.setattr(changelog, "_source_path", fail)
    assert check._source_path() == check._ROOT.parent / "site" / "changelog.json"
