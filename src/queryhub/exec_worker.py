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
"""
from __future__ import annotations

import logging
import os
import pickle
import signal
import subprocess
import sys
import threading
import time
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


def run(request: dict, client: WebClient | None) -> None:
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
    budget = budget_sec()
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


def main() -> int:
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
