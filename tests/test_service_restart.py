"""One DM for one restart.

A deploy restarts the bot and the web app, and each process told the admins
by itself: two DMs for one deploy. Each process now writes its start and
waits. The first one that wakes sends one line for both.
"""
from __future__ import annotations

from queryhub import service_restart
from queryhub.slack_app import notifications


def test_a_deploy_is_one_line_for_both_services():
    text = service_restart.line([{"service": "web", "build": "r1200"},
                                 {"service": "bot", "build": "r1200"}])
    assert text == (":arrows_counterclockwise: *QueryHub* restarted: the bot and "
                    "the web app are online. Build `r1200`.")


def test_a_restart_of_one_service_names_it():
    text = service_restart.line([{"service": "web", "build": "r1200"}])
    assert text == (":arrows_counterclockwise: *QueryHub* restarted: the web app "
                    "is online. Build `r1200`.")


def test_two_builds_show_next_to_their_service():
    text = service_restart.line([{"service": "bot", "build": "r1199"},
                                 {"service": "web", "build": "r1200"}])
    assert "the bot (build `r1199`) and the web app (build `r1200`) are online." in text
    assert not text.endswith("`.")


def test_an_unknown_build_is_left_out():
    text = service_restart.line([{"service": "bot", "build": None}])
    assert text == ":arrows_counterclockwise: *QueryHub* restarted: the bot is online."


def test_no_start_is_no_line():
    assert service_restart.line([]) is None
    assert service_restart.line([{"service": "other", "build": "r1"}]) is None


def test_the_process_that_wakes_second_sends_nothing(monkeypatch):
    waiting = [[{"service": "bot", "build": "r1"}, {"service": "web", "build": "r1"}], []]
    monkeypatch.setattr(service_restart, "take", lambda: waiting.pop(0))
    sent = []
    service_restart.flush(sent.append)
    service_restart.flush(sent.append)
    assert len(sent) == 1 and "the bot and the web app" in sent[0]


def test_a_failed_send_does_not_raise(monkeypatch):
    monkeypatch.setattr(service_restart, "take",
                        lambda: [{"service": "bot", "build": "r1"}])

    def boom(text):
        raise RuntimeError("slack is down")

    service_restart.flush(boom)


def test_a_start_that_cannot_be_written_starts_no_timer(monkeypatch):
    def boom(service, build):
        raise RuntimeError("no database")

    monkeypatch.setattr(service_restart, "record", boom)
    started = []
    monkeypatch.setattr(service_restart.threading, "Timer",
                        lambda *a, **k: started.append(a))
    service_restart.announce("bot", "r1", lambda text: None)
    assert started == []


def test_the_notice_is_off_by_default(monkeypatch):
    """A development host restarts often. It must stay quiet, and it must not
    write a row either."""
    from queryhub import config as cfg
    monkeypatch.setattr(cfg, "get_setting", lambda key, default=None: default)
    called = []
    monkeypatch.setattr(service_restart, "announce",
                        lambda *a, **k: called.append(a))
    notifications.announce_restart(object(), "bot")
    assert called == []


def test_the_notice_goes_through_the_shared_dm_when_on(monkeypatch):
    from queryhub import config as cfg
    from queryhub.web import build_info
    monkeypatch.setattr(cfg, "get_setting", lambda key, default=None: "on")
    monkeypatch.setattr(build_info, "build", lambda: {"version": "r1200"})
    called = []
    monkeypatch.setattr(service_restart, "announce",
                        lambda service, build, send: called.append((service, build)))
    notifications.announce_restart(object(), "web")
    assert called == [("web", "r1200")]
