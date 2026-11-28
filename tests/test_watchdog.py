"""Tests for the freeze watchdog (src/queryhub/watchdog.py)."""
from __future__ import annotations

import asyncio
import logging
import os
import socket
import subprocess
import sys
import textwrap
import threading
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from queryhub import watchdog
from queryhub.web import request_id

SRC = Path(__file__).resolve().parents[1] / "src"


class FakeClock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, sec: float) -> None:
        self.now += sec


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in ("QH_STALL_SEC", "WATCHDOG_USEC", "WATCHDOG_PID",
                 "NOTIFY_SOCKET"):
        monkeypatch.delenv(name, raising=False)
    watchdog._open.clear()
    yield
    watchdog._open.clear()


@pytest.fixture
def notify_socket(tmp_path, monkeypatch):
    """A datagram socket that plays systemd. Returns a function that reads
    the messages it got."""
    path = tmp_path / "notify.sock"
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    sock.bind(str(path))
    sock.setblocking(False)
    monkeypatch.setenv("NOTIFY_SOCKET", str(path))

    def read() -> list[str]:
        got = []
        while True:
            try:
                got.append(sock.recv(4096).decode())
            except BlockingIOError:
                return got

    yield read
    sock.close()


class DmSink:
    """Collects stall DMs. The heartbeat sends them on a new thread."""

    def __init__(self) -> None:
        self.texts: list[str] = []
        self.event = threading.Event()

    def __call__(self, text: str) -> None:
        self.texts.append(text)
        self.event.set()

    def wait(self) -> list[str]:
        assert self.event.wait(5), "no DM was sent"
        self.event.clear()
        return self.texts


# ---- settings -----------------------------------------------------------

def test_stall_sec_default_and_valid(monkeypatch):
    assert watchdog.stall_sec_from_env() == watchdog.STALL_SEC_DEFAULT
    monkeypatch.setenv("QH_STALL_SEC", "12.5")
    assert watchdog.stall_sec_from_env() == 12.5


@pytest.mark.parametrize("raw", ["abc", "0", "-3"])
def test_stall_sec_bad_values_use_default(monkeypatch, raw):
    monkeypatch.setenv("QH_STALL_SEC", raw)
    assert watchdog.stall_sec_from_env() == watchdog.STALL_SEC_DEFAULT


def test_ping_interval_is_a_third_of_watchdog_sec(monkeypatch):
    assert watchdog.ping_interval() is None
    monkeypatch.setenv("WATCHDOG_USEC", "60000000")
    assert watchdog.ping_interval() == pytest.approx(20.0)
    monkeypatch.setenv("WATCHDOG_PID", str(os.getpid()))
    assert watchdog.ping_interval() == pytest.approx(20.0)


@pytest.mark.parametrize("usec,pid", [("abc", None), ("0", None),
                                      ("60000000", "1")])
def test_ping_interval_off(monkeypatch, usec, pid):
    monkeypatch.setenv("WATCHDOG_USEC", usec)
    if pid:
        monkeypatch.setenv("WATCHDOG_PID", pid)
    assert watchdog.ping_interval() is None


# ---- sd_notify ----------------------------------------------------------

def test_sd_notify_without_socket_sends_nothing():
    assert watchdog.sd_notify("WATCHDOG=1") is False


def test_sd_notify_path_socket(notify_socket):
    assert watchdog.sd_notify("WATCHDOG=1") is True
    assert notify_socket() == ["WATCHDOG=1"]


@pytest.mark.skipif(not sys.platform.startswith("linux"),
                    reason="abstract sockets are Linux only")
def test_sd_notify_abstract_socket(monkeypatch):
    name = f"qh-watchdog-test-{os.getpid()}"
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    sock.bind("\0" + name)
    sock.settimeout(2)
    monkeypatch.setenv("NOTIFY_SOCKET", "@" + name)
    try:
        assert watchdog.sd_notify("READY=1") is True
        assert sock.recv(64) == b"READY=1"
    finally:
        sock.close()


def test_sd_notify_dead_socket_returns_false(tmp_path, monkeypatch):
    monkeypatch.setenv("NOTIFY_SOCKET", str(tmp_path / "missing.sock"))
    assert watchdog.sd_notify("WATCHDOG=1") is False


# ---- pings --------------------------------------------------------------

def test_beat_pings_at_the_interval(monkeypatch, notify_socket):
    monkeypatch.setenv("WATCHDOG_USEC", "60000000")
    clock = FakeClock()
    hb = watchdog.Heartbeat("t", stall_sec=30, arm_dumps=False, clock=clock)
    hb.beat()
    assert notify_socket() == ["WATCHDOG=1"]
    clock.advance(10)
    hb.beat()
    assert notify_socket() == []
    clock.advance(10)
    hb.beat()
    assert notify_socket() == ["WATCHDOG=1"]


def test_no_ping_without_watchdog_usec(notify_socket):
    hb = watchdog.Heartbeat("t", stall_sec=30, arm_dumps=False,
                            clock=FakeClock())
    hb.beat()
    assert hb.ping_every is None
    assert notify_socket() == []


def test_unhealthy_stops_the_pings(monkeypatch, notify_socket, caplog):
    monkeypatch.setenv("WATCHDOG_USEC", "3000000")       # ping every 1 s
    clock = FakeClock()
    state = {"ok": True}
    hb = watchdog.Heartbeat("t", stall_sec=30, arm_dumps=False, clock=clock,
                            healthy=lambda: state["ok"])
    hb.beat()
    assert notify_socket() == ["WATCHDOG=1"]
    state["ok"] = False
    with caplog.at_level(logging.ERROR, logger="queryhub.watchdog"):
        for _ in range(3):
            clock.advance(1)
            hb.beat()
    assert notify_socket() == []
    assert sum("health check failed" in r.message for r in caplog.records) == 1
    state["ok"] = True
    clock.advance(1)
    hb.beat()
    assert notify_socket() == ["WATCHDOG=1"]


def test_health_check_that_raises_counts_as_unhealthy(monkeypatch,
                                                      notify_socket):
    monkeypatch.setenv("WATCHDOG_USEC", "3000000")

    def boom() -> bool:
        raise RuntimeError("x")

    hb = watchdog.Heartbeat("t", stall_sec=30, arm_dumps=False,
                            clock=FakeClock(), healthy=boom)
    hb.beat()
    assert notify_socket() == []


# ---- stack-dump timer ---------------------------------------------------

def test_dump_timer_is_armed_every_few_seconds(monkeypatch):
    calls = []
    monkeypatch.setattr(watchdog.faulthandler, "dump_traceback_later",
                        lambda timeout, exit, file: calls.append(timeout))
    clock = FakeClock()
    hb = watchdog.Heartbeat("t", stall_sec=30, clock=clock)
    hb.beat()
    clock.advance(1)
    hb.beat()
    assert calls == [30]
    clock.advance(watchdog.ARM_EVERY_SEC)
    hb.beat()
    assert calls == [30, 30]


# ---- stall reports ------------------------------------------------------

def test_monitor_reports_a_running_stall_once(caplog):
    clock = FakeClock()
    dms = DmSink()
    hb = watchdog.Heartbeat("QueryHub web", stall_sec=30, arm_dumps=False,
                            clock=clock, notify_admins=dms)
    watchdog.request_started("abc123", "GET", "/api/queries/1/result",
                             clock=clock)
    hb.beat()
    clock.advance(29)
    assert hb.check_stall() is False
    clock.advance(2)
    with caplog.at_level(logging.ERROR, logger="queryhub.watchdog"):
        assert hb.check_stall() is True
        assert hb.check_stall() is False
    text = dms.wait()[0]
    assert "no heartbeat for 31 s" in text
    assert "GET /api/queries/1/result" in text and "abc123" in text
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "Thread stacks" in logged
    # The beat comes back: a log line, no second report.
    with caplog.at_level(logging.WARNING, logger="queryhub.watchdog"):
        clock.advance(10)
        hb.beat()
    assert any("heartbeat back after 41 s" in r.getMessage()
               for r in caplog.records)
    assert len(dms.texts) == 1


def test_gap_without_monitor_is_reported_after_the_thaw():
    """The GIL case: no Python thread ran, so only the next beat sees it."""
    clock = FakeClock()
    dms = DmSink()
    hb = watchdog.Heartbeat("QueryHub bot", stall_sec=30, arm_dumps=False,
                            clock=clock, notify_admins=dms)
    hb.beat()
    clock.advance(1150)
    hb.beat()
    assert "QueryHub bot was frozen for 1150 s" in dms.wait()[0]


def test_stall_dms_have_a_cooldown():
    clock = FakeClock()
    dms = DmSink()
    hb = watchdog.Heartbeat("t", stall_sec=30, arm_dumps=False, clock=clock,
                            notify_admins=dms)
    hb.beat()
    clock.advance(40)
    hb.beat()
    dms.wait()
    clock.advance(40)
    hb.beat()                          # second stall, 40 s after the first DM
    clock.advance(watchdog.DM_COOLDOWN_SEC)
    hb.beat()                          # third stall, after the cooldown
    dms.wait()
    assert len(dms.texts) == 2


def test_a_failing_dm_does_not_break_the_beat(caplog):
    clock = FakeClock()
    done = threading.Event()

    def bad_dm(_text: str) -> None:
        done.set()
        raise RuntimeError("slack down")

    hb = watchdog.Heartbeat("t", stall_sec=30, arm_dumps=False, clock=clock,
                            notify_admins=bad_dm)
    hb.beat()
    clock.advance(40)
    hb.beat()
    assert done.wait(5)


# ---- open requests ------------------------------------------------------

def test_open_requests_oldest_first_and_slow_log(caplog):
    clock = FakeClock()
    watchdog.request_started("a", "GET", "/one", clock=clock)
    clock.advance(5)
    watchdog.request_started("b", "POST", "/two", clock=clock)
    clock.advance(1)
    rows = watchdog.open_requests(clock)
    assert [r["trace_id"] for r in rows] == ["a", "b"]
    assert rows[0]["age_sec"] == 6.0
    with caplog.at_level(logging.WARNING, logger="queryhub.watchdog"):
        assert watchdog.request_finished("a", slow_sec=5, clock=clock) == 6.0
        assert watchdog.request_finished("b", slow_sec=5, clock=clock) == 1.0
    assert [r.getMessage() for r in caplog.records] == [
        "slow HTTP request: GET /one took 6.0 s (trace id a)"]
    assert watchdog.open_requests(clock) == []
    assert watchdog.request_finished("a", clock=clock) is None


def test_requests_text_caps_the_list():
    rows = [{"trace_id": str(i), "method": "GET", "path": f"/{i}",
             "age_sec": 1.0} for i in range(8)]
    text = watchdog._requests_text(rows)
    assert text.count("\n") == watchdog.MAX_LISTED_REQUESTS
    assert text.endswith("and 3 more")
    assert watchdog._requests_text([]) == "no open HTTP requests"


def test_middleware_tracks_the_request_while_it_runs():
    seen = {}
    app = FastAPI()

    @app.get("/probe")
    def probe():
        seen["open"] = watchdog.open_requests()
        return {"ok": True}

    client = TestClient(request_id.RequestIdMiddleware(app))
    resp = client.get("/probe?secret=1")
    assert resp.status_code == 200
    (row,) = seen["open"]
    assert row["path"] == "/probe"            # no query string
    assert row["method"] == "GET"
    assert row["trace_id"] == resp.headers[request_id.HEADER]
    assert watchdog.open_requests() == []


# ---- runners ------------------------------------------------------------

def test_start_thread_beats_until_stopped(monkeypatch):
    monkeypatch.setattr(watchdog, "BEAT_SEC", 0.01)
    beats = []
    hb = watchdog.Heartbeat("t", stall_sec=30, arm_dumps=False)
    monkeypatch.setattr(hb, "beat", lambda: beats.append(1))
    stop = threading.Event()
    thread = watchdog.start_thread(hb, stop)
    while len(beats) < 3:
        pass
    stop.set()
    thread.join(2)
    assert not thread.is_alive()


def test_run_async_beats_until_cancelled(monkeypatch):
    monkeypatch.setattr(watchdog, "BEAT_SEC", 0.01)
    beats = []
    stopped = []
    hb = watchdog.Heartbeat("t", stall_sec=30, arm_dumps=False)
    monkeypatch.setattr(hb, "beat", lambda: beats.append(1))
    monkeypatch.setattr(hb, "stop", lambda: stopped.append(1))

    async def main() -> None:
        task = asyncio.create_task(watchdog.run_async(hb))
        await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(main())
    assert len(beats) >= 3
    assert stopped == [1]


def test_monitor_thread_calls_check_stall(monkeypatch):
    monkeypatch.setattr(watchdog, "MONITOR_EVERY_SEC", 0.01)
    called = threading.Event()
    hb = watchdog.Heartbeat("t", stall_sec=30, arm_dumps=False)
    monkeypatch.setattr(hb, "check_stall", called.set)
    stop = threading.Event()
    thread = watchdog.start_monitor(hb, stop)
    assert called.wait(2)
    stop.set()
    thread.join(2)
    assert not thread.is_alive()


# ---- a real freeze ------------------------------------------------------

def test_a_regex_that_holds_the_gil_is_caught(tmp_path):
    """The 2026-11-27 shape: C regex code holds the GIL for seconds.

    faulthandler dumps the stacks during the freeze (its timer does not need
    the GIL), and the next beat reports the freeze."""
    script = tmp_path / "freeze.py"
    script.write_text(textwrap.dedent("""
        import logging, re, threading, time
        from queryhub import watchdog
        logging.basicConfig(level=logging.INFO)
        hb = watchdog.Heartbeat("probe", stall_sec=0.5)
        stop = threading.Event()
        watchdog.start_thread(hb, stop)
        time.sleep(0.2)
        re.match(r"(a+)+$", "a" * 26 + "b")   # holds the GIL for seconds
        time.sleep(1.5)
        stop.set()
    """))
    env = {**os.environ, "PYTHONPATH": str(SRC)}
    env.pop("NOTIFY_SOCKET", None)
    env.pop("WATCHDOG_USEC", None)
    out = subprocess.run([sys.executable, str(script)], env=env,
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    assert "Thread 0x" in out.stderr                # the faulthandler dump
    assert "freeze.py" in out.stderr                # names the frozen line
    assert "probe was frozen for" in out.stderr     # the report after the thaw
