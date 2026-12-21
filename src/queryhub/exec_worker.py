"""Run one approved request in its own worker process.

Why: on 2026-11-27 one result of 110 cells x 100,000 letters made the e-mail
mask regex hold the GIL for 19 minutes. The query ran inside queryhub-web, so
the web answered no request at all for that time. A worker process has its own
GIL. When a job freezes or runs too long, only that worker is affected, and the
parent can kill it.

The parent side (`run`) is called from an executor pool thread. It starts
`python -m queryhub.exec_worker`, sends the request row on stdin as a
pickle, and waits. The child side (`main`) sets up logging and the metadata
pool, makes its own Slack client and calls `executor._run`. All the work of a
run happens in the child: the claim, the query, masking, the CSV or XLSX file,
the upload and the DMs.

Each job has a time budget (`exec_job_budget_sec`). When the child is still
alive at the end of the budget, the parent stops the database backend, kills
the child and fails the row. When the child ends without a final status (for
example the kernel killed it for memory), the parent fails the row too. So a
row never waits for the lease reconciler.

Cancel needs no change. `cancellation` already works across processes: a
PostgreSQL backend pid is in the requests row, and the SQL Server watch thread
of the child reads `cancel_requested_at`.

The mode comes from the env var QH_EXEC_ISOLATION, else from bot_config
`exec_isolation`: `process` (the default) or `thread` (the old in-process run).

Tab sessions (tab_session.py): a request with a `session_key` goes to a
session worker instead. That worker lives on between runs and keeps the
PostgreSQL connection of one editor tab. It takes one request at a time on
stdin, as a length-prefixed pickle, and answers on stdout when the run has
ended. It ends after `tab_session_idle_sec` without a request, on SIGTERM
between two runs, and when its stdin closes. The parent counts the session
workers and applies the limits; a request over a limit runs in a normal
worker. The budget, the kill and the row settling are the same as for a
normal worker. A killed session worker loses its session.
"""
from __future__ import annotations

import logging
import os
import pickle
import select
import signal
import struct
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from . import config as cfg
from . import db

if TYPE_CHECKING:
    from slack_sdk.web import WebClient

log = logging.getLogger(__name__)

PROCESS = "process"
THREAD = "thread"

#: Seconds the parent waits after SIGKILL for the child to go away.
_KILL_WAIT_SEC = 10
#: Seconds the child waits for a catalog refresh thread after the run.
_REFRESH_JOIN_SEC = 120
#: The metadata pool of one child. A run uses one connection at a time. The
#: SQL Server watch thread and a catalog refresh can each take one more.
_CHILD_POOL_MIN = "1"
_CHILD_POOL_MAX = "3"

#: Audit actions of the two ways the parent ends a job.
ACTION_BUDGET = "execution_budget_exceeded"
ACTION_WORKER_DIED = "execution_worker_died"
_ACTOR = ("SYSTEM", "execution worker")

#: Exit code of a session worker that ended because it had no request for
#: `tab_session_idle_sec`. A request it never read can go to a new worker.
_IDLE_EXIT = 3
#: The parent stops using a session worker this many seconds before the worker
#: would end on its own, so that a request does not arrive as it ends.
_IDLE_MARGIN_SEC = 30
#: Frame header of one request sent to a session worker: the pickle length.
_FRAME = struct.Struct(">Q")
#: What a session worker writes after each run.
_ACK_OK = b"ok\n"
_ACK_ERR = b"err\n"


def mode() -> str:
    """`process` or `thread`. The env var wins over bot_config, so a test run
    or a container can fix the mode. A failed config read gives `process`."""
    raw = (os.environ.get("QH_EXEC_ISOLATION") or "").strip().lower()
    if not raw:
        try:
            raw = (cfg.get_setting("exec_isolation", PROCESS) or "").strip().lower()
        except Exception:  # noqa: BLE001 — never block a run on a config read
            raw = PROCESS
    return THREAD if raw == THREAD else PROCESS


def budget_sec() -> int:
    """The time budget of one job, in seconds.

    At least 60. At most 60 s below `execution_lease_sec`, so the parent fails
    a stuck row with a clear note before the lease reconciler calls it an
    orphan."""
    try:
        lease = cfg.get_int("execution_lease_sec", 900)
        value = cfg.get_int("exec_job_budget_sec", 600)
    except Exception:  # noqa: BLE001
        lease, value = 900, 600
    return max(60, min(value, lease - 60))


def _child_env() -> dict:
    env = dict(os.environ)
    env["QH_DB_POOL_MIN"] = _CHILD_POOL_MIN
    env["QH_DB_POOL_MAX"] = _CHILD_POOL_MAX
    env["QH_EXEC_WORKER"] = "1"
    # The child never talks to systemd. Its own pings would be refused
    # anyway (NotifyAccess=main), but do not let it try.
    env.pop("NOTIFY_SOCKET", None)
    env.pop("WATCHDOG_USEC", None)
    env.pop("WATCHDOG_PID", None)
    return env


def _spawn(request: dict) -> subprocess.Popen:
    """Start the child and hand it the request. Tests replace this."""
    proc = subprocess.Popen(
        [sys.executable, "-m", "queryhub.exec_worker"],
        stdin=subprocess.PIPE, env=_child_env(), close_fds=True)
    assert proc.stdin is not None
    try:
        proc.stdin.write(pickle.dumps(request, protocol=pickle.HIGHEST_PROTOCOL))
        proc.stdin.close()
    except BrokenPipeError:
        pass  # the child died at start; wait() reports its exit code
    return proc


def run(request: dict, client: WebClient) -> None:
    """Run `request` in a worker process and wait for it, within the budget.

    Returns when the child has ended. Never raises for a child that failed:
    the row is failed instead."""
    rid = request.get("id")
    try:
        pickle.dumps(request, protocol=pickle.HIGHEST_PROTOCOL)
    except Exception:  # noqa: BLE001 — a value the child cannot receive
        log.exception("request %s: the row cannot go to a worker; it runs in "
                      "this process", rid)
        from . import executor
        executor._run(request, client)
        return
    # A super-admin may set a statement timeout up to an hour; the budget
    # grows by the same amount, so it does not stop the query first.
    from . import long_run, tab_session
    budget = budget_sec() + long_run.extra_sec(request.get("requester_slack_id"))
    key = tab_session.key_of(request)
    if key is not None:
        try:
            holder, reason = _holder_for(key, request.get("requester_slack_id"))
        except OSError:
            log.exception("request %s: could not start a session worker", rid)
            holder, reason = None, None
        if holder is not None:
            _run_in_session(holder, key, request, client, budget)
            return
        request = {**request, "session_key": None,
                   "_tab_session": {"state": "skipped", "reason": reason}}
    started = time.monotonic()
    try:
        proc = _spawn(request)
    except OSError:
        log.exception("request %s: could not start a worker; it runs in this "
                      "process", rid)
        from . import executor
        executor._run(request, client)
        return
    log.info("request %s: worker pid %s started (budget %s s)", rid, proc.pid, budget)
    try:
        code = proc.wait(timeout=budget)
    except subprocess.TimeoutExpired:
        log.warning("request %s: worker pid %s passed its %s s budget; "
                    "killing the worker and stopping the query",
                    rid, proc.pid, budget)
        # Kill first. A dead worker cannot write the row any more, so the
        # note below is the one the person sees. The backend keeps running
        # after the kill (a server sees a closed client only when it next
        # writes to it), so stop it next.
        _kill(proc)
        _stop_backend(rid)
        limit = (f"{round(budget / 60)} minutes" if budget >= 120
                 else f"{budget} seconds")
        _settle(client, request, ACTION_BUDGET,
                f"QueryHub stopped this request: it ran longer than {limit} "
                f"in total (query, result file and delivery). Make the "
                f"result smaller, for example with a LIMIT, and run it again.")
        return
    took = time.monotonic() - started
    if code == 0:
        log.info("request %s: worker pid %s ended in %.1f s", rid, proc.pid, took)
        return
    log.error("request %s: worker pid %s ended with exit code %s after %.1f s",
              rid, proc.pid, code, took)
    _settle(client, request, ACTION_WORKER_DIED,
            "QueryHub could not finish this request: the process that ran it "
            "stopped unexpectedly. The result may be too large. Run it again "
            "with a smaller result, or ask a DBA.")


# ---------------------------------------------------------------------------
# Session workers (parent side)
# ---------------------------------------------------------------------------

@dataclass
class _Holder:
    """One session worker: the process of one editor tab."""
    proc: subprocess.Popen
    person: str | None
    lock: threading.Lock
    last_used: float


_holders: dict[tuple, _Holder] = {}
_holders_lock = threading.Lock()


def _spawn_session() -> subprocess.Popen:
    """Start a session worker. Tests replace this."""
    return subprocess.Popen(
        [sys.executable, "-m", "queryhub.exec_worker", "--session"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=_child_env(),
        close_fds=True)


def _retire(h: _Holder) -> None:
    """Close the stdin of a session worker. It ends when it next looks."""
    try:
        if h.proc.stdin is not None:
            h.proc.stdin.close()
    except OSError:
        pass


def _prune_locked(now: float) -> None:
    """Forget the session workers that ended, and retire the ones that are
    about to end because they are idle. Call with `_holders_lock` held."""
    from . import tab_session
    idle = tab_session.idle_sec()
    for k, h in list(_holders.items()):
        if h.proc.poll() is not None:
            _holders.pop(k, None)
        elif (not h.lock.locked()
              and now - h.last_used >= idle - _IDLE_MARGIN_SEC):
            _holders.pop(k, None)
            _retire(h)


def _holder_for(key: tuple, person: str | None) -> tuple[_Holder | None, str | None]:
    """The session worker of `key`, a new one, or (None, why not)."""
    from . import tab_session
    with _holders_lock:
        _prune_locked(time.monotonic())
        h = _holders.get(key)
        if not tab_session.enabled():
            # Turned off: an open session ends at its next run.
            if h is not None:
                _holders.pop(key, None)
                _retire(h)
            return None, tab_session.SKIP_OFF
        if h is not None:
            return h, None
        reason = tab_session.cap_refusal(
            sum(1 for x in _holders.values() if x.person == person),
            len(_holders))
        if reason is not None:
            log.info("tab session for %s not opened: %s", person, reason)
            return None, reason
        h = _Holder(proc=_spawn_session(), person=person,
                    lock=threading.Lock(), last_used=time.monotonic())
        _holders[key] = h
        log.info("tab session worker pid %s started for %s", h.proc.pid, person)
        return h, None


def _forget_holder(key: tuple, h: _Holder) -> None:
    with _holders_lock:
        if _holders.get(key) is h:
            _holders.pop(key, None)


def session_count(person: str | None = None) -> int:
    with _holders_lock:
        return sum(1 for h in _holders.values()
                   if h.proc.poll() is None
                   and (person is None or h.person == person))


def close_sessions() -> None:
    """Retire every session worker. Each ends after its current run."""
    with _holders_lock:
        gone = list(_holders.values())
        _holders.clear()
    for h in gone:
        _retire(h)


def _send(proc: subprocess.Popen, request: dict) -> None:
    body = pickle.dumps(request, protocol=pickle.HIGHEST_PROTOCOL)
    assert proc.stdin is not None
    proc.stdin.write(_FRAME.pack(len(body)) + body)
    proc.stdin.flush()


def _wait_ack(proc: subprocess.Popen, timeout: float) -> bytes | None:
    """The answer line of a session worker; b"" when it ended first, None
    when the time ran out."""
    assert proc.stdout is not None
    fd = proc.stdout.fileno()
    deadline = time.monotonic() + timeout
    buf = b""
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            return None
        ready, _, _ = select.select([fd], [], [], left)
        if not ready:
            return None
        chunk = os.read(fd, 64)
        if not chunk:
            return b""
        buf += chunk
        if buf.endswith(b"\n"):
            return buf


def _row_unclaimed(rid) -> bool:
    try:
        row = db.fetch_one("SELECT status::text AS st FROM requests WHERE id = %s",
                           (rid,))
    except Exception:  # noqa: BLE001
        return False
    return row is not None and row["st"] == "approved"


def _run_in_session(h: _Holder, key: tuple, request: dict, client,
                    budget: int, retried: bool = False) -> None:
    """Send `request` to the session worker `h` and wait for its answer."""
    rid = request.get("id")
    lost = False
    with h.lock:
        started = time.monotonic()
        try:
            if h.proc.poll() is not None:
                raise BrokenPipeError
            _send(h.proc, request)
            answer = _wait_ack(h.proc, budget)
        except (BrokenPipeError, OSError):
            answer = b""
        h.last_used = time.monotonic()
        if answer is None:
            log.warning("request %s: session worker pid %s passed its %s s "
                        "budget; killing the worker and stopping the query",
                        rid, h.proc.pid, budget)
            _forget_holder(key, h)
            _kill(h.proc)
            _stop_backend(rid)
            limit = (f"{round(budget / 60)} minutes" if budget >= 120
                     else f"{budget} seconds")
            _settle(client, request, ACTION_BUDGET,
                    f"QueryHub stopped this request: it ran longer than {limit} "
                    f"in total (query, result file and delivery). Make the "
                    f"result smaller, for example with a LIMIT, and run it "
                    f"again. The session of this tab ended too.")
            return
        if answer == _ACK_OK:
            log.info("request %s: session worker pid %s ended the run in %.1f s",
                     rid, h.proc.pid, time.monotonic() - started)
            return
        if answer == _ACK_ERR:
            _settle(client, request, ACTION_WORKER_DIED,
                    "QueryHub could not finish this request. Run it again, "
                    "or ask a DBA.")
            return
        # The worker ended without an answer.
        _forget_holder(key, h)
        try:
            code = h.proc.wait(timeout=_KILL_WAIT_SEC)
        except subprocess.TimeoutExpired:
            _kill(h.proc)
            code = None
        lost = True
    if lost and not retried and _row_unclaimed(rid):
        # It ended before it read the request (idle end, or it died between
        # two runs). The request never started, so a new worker can run it.
        log.info("request %s: session worker ended (code %s) before the run; "
                 "starting a new one", rid, code)
        try:
            h2, reason = _holder_for(key, request.get("requester_slack_id"))
        except OSError:
            h2, reason = None, None
        if h2 is not None:
            _run_in_session(h2, key, request, client, budget, retried=True)
            return
        from . import executor
        executor._run({**request, "session_key": None,
                       "_tab_session": {"state": "skipped", "reason": reason}},
                      client)
        return
    log.error("request %s: session worker pid %s ended with exit code %s",
              rid, h.proc.pid, code)
    _settle(client, request, ACTION_WORKER_DIED,
            "QueryHub could not finish this request: the process that ran it "
            "stopped unexpectedly. The session of this tab ended too. The "
            "result may be too large. Run it again with a smaller result, or "
            "ask a DBA.")


def _stop_backend(request_id) -> None:
    """Stop the database side, so that a killed worker leaves no query
    running on the target. Best effort."""
    if request_id is None:
        return
    try:
        from . import cancellation
        outcome = cancellation.stop_backend(int(request_id))
        log.info("request %s: backend stop before the kill: %s", request_id, outcome)
    except Exception:  # noqa: BLE001
        log.exception("request %s: could not stop the backend", request_id)


def _kill(proc: subprocess.Popen) -> None:
    try:
        proc.kill()
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=_KILL_WAIT_SEC)
    except subprocess.TimeoutExpired:
        log.error("worker pid %s did not end after SIGKILL", proc.pid)


def _settle(client, request: dict, action: str, note: str) -> None:
    """Fail the row when the child left it without a final status.

    The child is dead here, so nothing else writes this row. A row that the
    child already completed, failed or closed keeps its state."""
    rid = request.get("id")
    if rid is None:
        return
    try:
        row = db.fetch_one("SELECT status::text AS st FROM requests WHERE id = %s",
                           (rid,))
    except Exception:  # noqa: BLE001
        log.exception("request %s: could not read the row after the worker ended", rid)
        return
    if not row or row["st"] not in ("approved", "executing"):
        return
    from . import executor
    try:
        executor._fail(client, request, note, stopped=(action, *_ACTOR))
    except Exception:  # noqa: BLE001
        log.exception("request %s: could not fail the row after the worker ended", rid)


# ---------------------------------------------------------------------------
# Child side
# ---------------------------------------------------------------------------

def _join_refresh_threads() -> None:
    """Wait for a schema catalog refresh that the run started. It runs in a
    daemon thread, and the child exit would end it."""
    deadline = time.monotonic() + _REFRESH_JOIN_SEC
    for t in threading.enumerate():
        if t.name.startswith("catalog-refresh-"):
            t.join(timeout=max(0.0, deadline - time.monotonic()))


def _read_exact(fd: int, n: int) -> bytes | None:
    """`n` bytes from `fd`, or None at end of file."""
    out = bytearray()
    while len(out) < n:
        chunk = os.read(fd, n - len(out))
        if not chunk:
            return None
        out += chunk
    return bytes(out)


def _session_main() -> int:
    """A session worker: run the requests of one editor tab, one at a time.

    It ends with 0 when stdin closes or on SIGTERM between two runs, and
    with `_IDLE_EXIT` after `tab_session_idle_sec` without a request."""
    stop = threading.Event()
    # A service stop: finish the current run, then end. Never mid-run.
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    # The answers go on the real stdout. Anything else that prints goes to
    # stderr, so it cannot break the answer line.
    ack_fd = os.dup(1)
    os.dup2(2, 1)
    from .logging_setup import configure
    configure(level=cfg.ENV.log_level)
    client: Any = None
    if cfg.ENV.slack_enabled:
        from slack_sdk import WebClient
        client = WebClient(token=cfg.ENV.slack_bot_token)
    db.init_pool()
    from . import executor, tab_session

    def run_one(request: dict) -> None:
        executor._run(request, client)
        _join_refresh_threads()

    try:
        return _session_loop(0, ack_fd, run_one, stop, tab_session.idle_sec)
    finally:
        tab_session.close_all()
        try:
            db.close_pool()
        except Exception:  # noqa: BLE001
            pass


def _session_loop(in_fd: int, ack_fd: int, run_one, stop: threading.Event,
                  idle_sec) -> int:
    """Read requests from `in_fd` and run them one by one. Answer each on
    `ack_fd`. See _session_main for the exit codes."""
    deadline = time.monotonic() + idle_sec()
    while True:
        if stop.is_set():
            return 0
        wait = deadline - time.monotonic()
        if wait <= 0:
            log.info("tab session worker idle; ending")
            return _IDLE_EXIT
        ready, _, _ = select.select([in_fd], [], [], min(1.0, wait))
        if not ready:
            continue
        head = _read_exact(in_fd, _FRAME.size)
        if head is None:
            return 0
        body = _read_exact(in_fd, _FRAME.unpack(head)[0])
        if body is None:
            return 0
        request = pickle.loads(body)
        answer = _ACK_OK
        try:
            run_one(request)
        except Exception:  # noqa: BLE001 — the parent fails the row
            log.exception("request %s: session worker run failed",
                          request.get("id"))
            answer = _ACK_ERR
        os.write(ack_fd, answer)
        deadline = time.monotonic() + idle_sec()


def main() -> int:
    if "--session" in sys.argv[1:]:
        return _session_main()
    # A service stop sends SIGTERM to every process of the unit. The parent
    # drains: it waits for this child. So the child must not end on SIGTERM.
    # systemd sends SIGKILL when TimeoutStopSec runs out.
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    from .logging_setup import configure
    configure(level=cfg.ENV.log_level)
    request = pickle.load(sys.stdin.buffer)
    rid = request.get("id")
    # None in the vanilla profile: the executor then sends no Slack message.
    client: Any = None
    if cfg.ENV.slack_enabled:
        from slack_sdk import WebClient
        client = WebClient(token=cfg.ENV.slack_bot_token)
    db.init_pool()
    try:
        from . import executor
        executor._run(request, client)
        _join_refresh_threads()
    except Exception:  # noqa: BLE001 — the parent fails the row
        log.exception("request %s: worker failed", rid)
        return 1
    finally:
        try:
            db.close_pool()
        except Exception:  # noqa: BLE001
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
