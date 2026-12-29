"""A local settings file that the current account cannot read.

`config` reads the settings file of the checkout at import. The file can belong
to the service account, and then a developer account on the same host imports
`config` for the repository scan. That account has its own connection in the
environment, so the file must not stop it.
"""
import os
from functools import partial

import pytest

from queryhub import config

def _settings_file_raises(monkeypatch, error):
    def load():
        raise error

    monkeypatch.setattr(config, "load_dotenv", load)


def test_an_unreadable_settings_file_does_not_stop_the_import(monkeypatch, caplog):
    """The scan and the commit hook run as an account that cannot read the
    service's settings. They bring their own connection in the environment."""
    _settings_file_raises(monkeypatch, PermissionError(13, "Permission denied", "/x/settings"))
    with caplog.at_level("WARNING"):
        config._load_settings_file()
    assert "/x/settings" in caplog.text


def test_a_missing_setting_still_stops_after_an_unreadable_file(monkeypatch):
    _settings_file_raises(monkeypatch, PermissionError(13, "Permission denied", "/x/settings"))
    monkeypatch.delenv("BOT_DB_HOST", raising=False)
    config._load_settings_file()
    with pytest.raises(RuntimeError, match="BOT_DB_HOST"):
        config.EnvConfig.from_env()


def test_another_error_of_the_settings_file_is_not_hidden(monkeypatch):
    _settings_file_raises(monkeypatch, UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad"))
    with pytest.raises(UnicodeDecodeError):
        config._load_settings_file()


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read each file")
def test_a_real_file_with_no_read_permission(tmp_path, monkeypatch, caplog):
    path = tmp_path / "settings"
    path.write_text("QH_TEST_SETTING=1\n")
    path.chmod(0)
    monkeypatch.setattr(config, "load_dotenv", partial(config.load_dotenv, path))
    monkeypatch.delenv("PYTHON_DOTENV_DISABLED", raising=False)
    with caplog.at_level("WARNING"):
        config._load_settings_file()
    assert str(path) in caplog.text
    assert "QH_TEST_SETTING" not in os.environ
