"""The worker process of one request (exec_worker) and the per-person cap of
executor.submit.

A real child process runs in three tests. They use a tiny script as the child,
so no database is needed. tests/test_integration_exec_worker.py runs the real
executor in a child against a real server.
"""
import pickle
import re
import subprocess
import sys
import threading
import time

import pytest

from queryhub import exec_worker as ew
from queryhub import executor as ex
from queryhub import lifecycle


# ---- mode and budget --------------------------------------------------------

def test_env_var_wins_over_bot_config(monkeypatch):
    monkeypatch.setenv("QH_EXEC_ISOLATION", "thread")
    monkeypatch.setattr(ew.cfg, "get_setting", lambda k, d=None: "process")
    assert ew.mode() == ew.THREAD


def test_bot_config_sets_the_mode_without_the_env_var(monkeypatch):
    monkeypatch.delenv("QH_EXEC_ISOLATION", raising=False)
    monkeypatch.setattr(ew.cfg, "get_setting", lambda k, d=None: "thread")
    assert ew.mode() == ew.THREAD


@pytest.mark.parametrize("value", ["process", "", "nonsense"])
def test_any_other_value_means_process(monkeypatch, value):
    monkeypatch.delenv("QH_EXEC_ISOLATION", raising=False)
    monkeypatch.setattr(ew.cfg, "get_setting", lambda k, d=None: value)
    assert ew.mode() == ew.PROCESS


def test_a_failed_config_read_means_process(monkeypatch):
    monkeypatch.delenv("QH_EXEC_ISOLATION", raising=False)

    def boom(*a, **k):
        raise RuntimeError("control DB down")
    monkeypatch.setattr(ew.cfg, "get_setting", boom)
    assert ew.mode() == ew.PROCESS


@pytest.mark.parametrize("budget,lease,expected", [
    (600, 900, 600),     # the defaults
    (5, 900, 60),        # at least 60 s
    (2000, 900, 840),    # 60 s below the lease
])
def test_budget_is_clamped(monkeypatch, budget, lease, expected):
    vals = {"exec_job_budget_sec": budget, "execution_lease_sec": lease}
    monkeypatch.setattr(ew.cfg, "get_int", lambda k, d: vals[k])
    assert ew.budget_sec() == expected


def test_child_env_drops_systemd_and_sizes_the_pool(monkeypatch):
    monkeypatch.setenv("NOTIFY_SOCKET", "/run/systemd/notify")
    monkeypatch.setenv("WATCHDOG_USEC", "60000000")
    env = ew._child_env()
    assert "NOTIFY_SOCKET" not in env and "WATCHDOG_USEC" not in env
    assert env["QH_DB_POOL_MAX"] == "3"
    assert env["QH_EXEC_WORKER"] == "1"


# ---- parent side, with a fake child -----------------------------------------

class _Proc:
    def __init__(self, code=0, hang=False):
        self.code, self.hang, self.pid, self.killed = code, hang, 4242, False

    def wait(self, timeout=None):
        if self.hang and not self.killed:
            raise subprocess.TimeoutExpired("worker", timeout)
        return -9 if self.killed else self.code

    def kill(self):
        self.killed = True


@pytest.fixture
def parent(monkeypatch):
    seen = {"settle": [], "stop": [], "order": []}
    monkeypatch.setattr(ew, "budget_sec", lambda: 60)
    monkeypatch.setattr(ew, "_settle",
                        lambda c, r, a, n: (seen["settle"].append((a, n)),
                                            seen["order"].append("settle")))
    monkeypatch.setattr(ew, "_stop_backend",
                        lambda rid: (seen["stop"].append(rid),
                                     seen["order"].append("stop")))
    return seen


def test_a_clean_exit_settles_nothing(monkeypatch, parent):
    monkeypatch.setattr(ew, "_spawn", lambda r: _Proc(0))
    ew.run({"id": 1}, None)
    assert parent["settle"] == [] and parent["stop"] == []


def test_a_crashed_worker_fails_the_row(monkeypatch, parent):
    monkeypatch.setattr(ew, "_spawn", lambda r: _Proc(-9))
    ew.run({"id": 2}, None)
    assert [a for a, _ in parent["settle"]] == [ew.ACTION_WORKER_DIED]
    assert parent["stop"] == []


def test_a_worker_past_its_budget_is_killed_first_then_the_backend_stops(
        monkeypatch, parent):
    proc = _Proc(hang=True)
    real_kill = ew._kill
    monkeypatch.setattr(ew, "_kill",
                        lambda p: (parent["order"].append("kill"), real_kill(p)))
    monkeypatch.setattr(ew, "_spawn", lambda r: proc)
    ew.run({"id": 3}, None)
    assert proc.killed
    # The kill comes first: a dead worker cannot write the row any more, so the
    # note of the parent is the one the person sees.
    assert parent["order"] == ["kill", "stop", "settle"]
    action, note = parent["settle"][0]
    assert action == ew.ACTION_BUDGET
    assert "60 seconds" in note and "LIMIT" in note


def test_a_row_that_cannot_be_pickled_runs_in_this_process(monkeypatch, parent):
    ran = []
    monkeypatch.setattr(ex, "_run", lambda r, c: ran.append(r["id"]))
    monkeypatch.setattr(ew, "_spawn", lambda r: pytest.fail("spawned"))
    ew.run({"id": 10, "blob": threading.Lock()}, None)
    assert ran == [10]


def test_a_worker_that_cannot_start_runs_in_this_process(monkeypatch, parent):
    ran = []
    monkeypatch.setattr(ex, "_run", lambda r, c: ran.append(r["id"]))

    def no_fork(r):
        raise OSError(11, "Resource temporarily unavailable")
    monkeypatch.setattr(ew, "_spawn", no_fork)
    ew.run({"id": 11}, None)
    assert ran == [11]
    assert parent["settle"] == []


# ---- _settle ----------------------------------------------------------------

@pytest.mark.parametrize("status,fails", [
    ("executing", True), ("approved", True),
    ("completed", False), ("failed", False), ("cancelled", False)])
def test_settle_fails_only_an_open_row(monkeypatch, status, fails):
    failed = []
    monkeypatch.setattr(ew.db, "fetch_one", lambda *a, **k: {"st": status})
    monkeypatch.setattr(ex, "_fail",
                        lambda c, r, m, stopped=None: failed.append((m, stopped)))
    ew._settle(None, {"id": 9}, ew.ACTION_BUDGET, "note")
    assert bool(failed) is fails
    if fails:
        assert failed[0] == ("note", (ew.ACTION_BUDGET, "SYSTEM", "execution worker"))


# ---- child side -------------------------------------------------------------

def test_child_main_runs_the_request_and_ignores_sigterm(monkeypatch):
    ran, sigs = [], {}
    monkeypatch.setattr(ew.signal, "signal", lambda s, h: sigs.__setitem__(s, h))
    monkeypatch.setattr(ew.db, "init_pool", lambda: None)
    monkeypatch.setattr(ew.db, "close_pool", lambda: None)
    monkeypatch.setattr(ex, "_run", lambda r, c: ran.append(r["id"]))
    monkeypatch.setattr(ew.sys, "stdin",
                        type("S", (), {"buffer": __import__("io").BytesIO(
                            pickle.dumps({"id": 77}))})())
    assert ew.main() == 0
    assert ran == [77]
    assert sigs[ew.signal.SIGTERM] is ew.signal.SIG_IGN


def test_child_main_exits_1_when_the_run_raises(monkeypatch):
    monkeypatch.setattr(ew.signal, "signal", lambda s, h: None)
    monkeypatch.setattr(ew.db, "init_pool", lambda: None)
    monkeypatch.setattr(ew.db, "close_pool", lambda: None)

    def boom(r, c):
        raise RuntimeError("x")
    monkeypatch.setattr(ex, "_run", boom)
    monkeypatch.setattr(ew.sys, "stdin",
                        type("S", (), {"buffer": __import__("io").BytesIO(
                            pickle.dumps({"id": 78}))})())
    assert ew.main() == 1


def test_child_waits_for_a_catalog_refresh_thread():
    done = []
    t = threading.Thread(target=lambda: (time.sleep(0.3), done.append(1)),
                         name="catalog-refresh-5", daemon=True)
    t.start()
    ew._join_refresh_threads()
    assert done == [1]


# ---- real child processes ---------------------------------------------------

def _script(code: str):
    return lambda request: subprocess.Popen([sys.executable, "-c", code])


def test_a_real_worker_past_its_budget_dies(monkeypatch, parent):
    monkeypatch.setattr(ew, "budget_sec", lambda: 1)
    monkeypatch.setattr(ew, "_spawn", _script("import time; time.sleep(60)"))
    started = time.monotonic()
    ew.run({"id": 5}, None)
    assert time.monotonic() - started < 10
    assert [a for a, _ in parent["settle"]] == [ew.ACTION_BUDGET]


def test_a_real_worker_that_crashes_is_seen(monkeypatch, parent):
    monkeypatch.setattr(ew, "_spawn", _script("import os; os._exit(3)"))
    ew.run({"id": 6}, None)
    assert [a for a, _ in parent["settle"]] == [ew.ACTION_WORKER_DIED]


def test_a_regex_that_holds_the_gil_in_a_worker_does_not_stop_the_parent(
        monkeypatch, parent):
    """The 2026-11-27 freeze: one regex held the GIL for minutes. In a worker
    process it holds only the GIL of the worker. The parent keeps running."""
    code = ("import re; re.search(r'(a+)+$', 'a' * 40 + '!')")
    monkeypatch.setattr(ew, "budget_sec", lambda: 2)
    monkeypatch.setattr(ew, "_spawn", _script(code))
    ticks = []
    stop = threading.Event()

    def tick():
        while not stop.is_set():
            ticks.append(time.monotonic())
            time.sleep(0.05)
    t = threading.Thread(target=tick, daemon=True)
    t.start()
    ew.run({"id": 7}, None)
    stop.set()
    t.join()
    gaps = [b - a for a, b in zip(ticks, ticks[1:])]
    assert len(ticks) > 20
    assert max(gaps) < 0.5, "the parent froze while the worker ran"
    assert [a for a, _ in parent["settle"]] == [ew.ACTION_BUDGET]


# ---- per-person cap of executor.submit ---------------------------------------

class _Future:
    def add_done_callback(self, fn):
        pass


@pytest.fixture
def cap(monkeypatch):
    started = []
    monkeypatch.setattr(ex, "_person_running", {})
    monkeypatch.setattr(ex, "_person_waiting", {})
    monkeypatch.setattr(ex._pool, "submit",
                        lambda fn, *a: started.append(a[0]["id"]) or _Future())
    monkeypatch.setattr(lifecycle, "is_draining", lambda: False)
    monkeypatch.setattr(ex, "bundle_run_info", lambda r: None)
    monkeypatch.setattr(ex, "_person_cap", lambda: 2)
    return started


def _req(rid, person="U1"):
    return {"id": rid, "requester_slack_id": person}


def test_a_third_request_of_one_person_waits(cap):
    for rid in (1, 2, 3):
        ex.submit(_req(rid), client=None)
    assert cap == [1, 2]
    assert ex.waiting_count() == 1


def test_another_person_is_not_held_by_the_wait_list(cap):
    for rid in (1, 2, 3):
        ex.submit(_req(rid), client=None)
    ex.submit(_req(4, "U2"), client=None)
    assert cap == [1, 2, 4]


def test_a_finished_request_starts_the_next_one_in_order(cap):
    for rid in (1, 2, 3, 4):
        ex.submit(_req(rid), client=None)
    ex._person_done("U1")
    assert cap == [1, 2, 3]
    ex._person_done("U1")
    assert cap == [1, 2, 3, 4]
    assert ex.waiting_count() == 0


def test_no_waiting_request_starts_during_drain(cap, monkeypatch):
    for rid in (1, 2, 3):
        ex.submit(_req(rid), client=None)
    monkeypatch.setattr(lifecycle, "is_draining", lambda: True)
    ex._person_done("U1")
    assert cap == [1, 2]
    assert ex._person_running == {"U1": 1}


def test_cap_zero_turns_the_cap_off(cap, monkeypatch):
    monkeypatch.setattr(ex, "_person_cap", lambda: 0)
    for rid in (1, 2, 3):
        ex.submit(_req(rid), client=None)
    assert cap == [1, 2, 3]


def test_the_count_is_released_when_the_run_raises(cap, monkeypatch):
    monkeypatch.setattr(ex, "_execute", lambda r, c: (_ for _ in ()).throw(RuntimeError()))
    ex._person_running["U1"] = 1
    with pytest.raises(RuntimeError):
        ex._run_counted(_req(1), None, "U1")
    assert ex._person_running == {}


def test_thread_mode_runs_in_this_thread(monkeypatch):
    ran = []
    monkeypatch.setattr(ex, "_run", lambda r, c: ran.append(r["id"]))
    ex._execute({"id": 1}, None)
    assert ran == [1]


def test_process_mode_uses_the_worker(monkeypatch):
    ran = []
    monkeypatch.setenv("QH_EXEC_ISOLATION", "process")
    monkeypatch.setattr(ew, "run", lambda r, c: ran.append(r["id"]))
    ex._execute({"id": 2}, None)
    assert ran == [2]


def test_regex_in_the_freeze_test_is_really_slow():
    """Guard for the GIL test above: the pattern must take longer than the
    budget there, or that test proves nothing."""
    started = time.monotonic()
    proc = subprocess.Popen([sys.executable, "-c",
                             "import re; re.search(r'(a+)+$', 'a' * 40 + '!')"])
    try:
        proc.wait(timeout=3)
        pytest.fail("the pattern finished in under 3 s")
    except subprocess.TimeoutExpired:
        pass
    finally:
        proc.kill()
        proc.wait()
    assert time.monotonic() - started >= 3
    assert re.compile(r"(a+)+$")
