"""Freeze watchdog for the bot process and the web process.

On 2026-11-27 one request froze the web process for 19 minutes. A regex held
the GIL, the event loop stopped, and nothing noticed. This module adds three
guards. Each process runs one `Heartbeat`, and the heartbeat drives all three.

1. systemd watchdog. When the unit sets `WatchdogSec=`, systemd puts
   `WATCHDOG_USEC` in the environment. The heartbeat then sends `WATCHDOG=1`
   while the process is healthy. When the pings stop, systemd kills the
   process with SIGABRT and restarts it. Without `WatchdogSec=` the module
   sends nothing, so the code is inert until the unit changes.
2. Stack dump. `faulthandler` writes the stack of each thread to stderr (the
   journal) when the heartbeat stops for `stall_sec`. Its timer thread is C
   code and does not need the GIL, so the dump also comes while a regex holds
   the GIL. `enable_crash_dumps()` also dumps the stacks on the SIGABRT from
   systemd.
3. Stall report. The report goes to the log and as a DM to the admins, once
   per stall. It names the HTTP requests that are open. In the web process a
   monitor thread sends it while the event loop is blocked. When the GIL is
   held, no Python thread runs, so the report comes when the process thaws.

Settings (environment):
    QH_STALL_SEC   seconds without a beat before a stall report (default 30).

Only the standard library.
"""
from __future__ import annotations

import asyncio
import faulthandler
import logging
import os
import socket
import sys
import threading
import time
import traceback
from collections.abc import Callable

log = logging.getLogger(__name__)

STALL_SEC_DEFAULT = 30.0
BEAT_SEC = 1.0             # how often the heartbeat runs
ARM_EVERY_SEC = 5.0        # how often the stack-dump timer is set again
MONITOR_EVERY_SEC = 2.0    # how often the monitor thread looks at the age
DM_COOLDOWN_SEC = 600.0    # at most one stall DM in this time
MAX_LISTED_REQUESTS = 5

Clock = Callable[[], float]


# ---- settings ---------------------------------------------------------------

def stall_sec_from_env() -> float:
    """QH_STALL_SEC, or the default when it is empty or not a positive number."""
    raw = (os.environ.get("QH_STALL_SEC") or "").strip()
    if not raw:
        return STALL_SEC_DEFAULT
    try:
        value = float(raw)
    except ValueError:
        log.warning("QH_STALL_SEC=%r is not a number; using %.0f", raw,
                    STALL_SEC_DEFAULT)
        return STALL_SEC_DEFAULT
    if value <= 0:
        log.warning("QH_STALL_SEC=%r is not positive; using %.0f", raw,
                    STALL_SEC_DEFAULT)
        return STALL_SEC_DEFAULT
    return value


def ping_interval() -> float | None:
    """Seconds between two WATCHDOG=1 pings, or None when systemd wants none.

    The ping goes at a third of WatchdogSec=, so one late ping does not kill
    the process. WATCHDOG_PID, when set, must be this process.
    """
    raw = (os.environ.get("WATCHDOG_USEC") or "").strip()
    if not raw:
        return None
    pid = (os.environ.get("WATCHDOG_PID") or "").strip()
    if pid and pid != str(os.getpid()):
        return None
    try:
        usec = int(raw)
    except ValueError:
        return None
    if usec <= 0:
        return None
    return usec / 1_000_000 / 3


# ---- systemd notify ----------------------------------------------------------

def sd_notify(message: str) -> bool:
    """Send one message to systemd. Return False when there is no socket."""
    addr = os.environ.get("NOTIFY_SOCKET") or ""
    if not addr:
        return False
    if addr.startswith("@"):            # an abstract socket
        addr = "\0" + addr[1:]
    try:
        with socket.socket(socket.AF_UNIX,
                           socket.SOCK_DGRAM | socket.SOCK_CLOEXEC) as sock:
            sock.connect(addr)
            sock.sendall(message.encode())
    except OSError:
        log.warning("sd_notify(%s) failed", message, exc_info=True)
        return False
    return True


# ---- stack dumps --------------------------------------------------------------

def _stderr():
    """The real stderr of the process. faulthandler needs a file descriptor."""
    stream = sys.__stderr__
    if stream is None:
        return None
    try:
        stream.fileno()
    except (OSError, ValueError, AttributeError):
        return None
    return stream


def enable_crash_dumps() -> None:
    """Dump the stack of each thread on SIGABRT, SIGSEGV and similar signals.

    systemd sends SIGABRT when the watchdog expires, so the journal then shows
    where each thread was."""
    stream = _stderr()
    if stream is None:
        return
    try:
        faulthandler.enable(file=stream, all_threads=True)
    except (OSError, ValueError, RuntimeError):
        log.warning("faulthandler.enable failed", exc_info=True)


def thread_stacks() -> str:
    """The Python stack of each thread, as text."""
    names = {t.ident: t.name for t in threading.enumerate()}
    parts = []
    for ident, frame in sys._current_frames().items():
        parts.append(f'Thread "{names.get(ident, "?")}" ({ident}):\n'
                     + "".join(traceback.format_stack(frame)))
    return "\n".join(parts)


# ---- open HTTP requests -------------------------------------------------------

_open: dict[str, tuple[str, str, float]] = {}
_open_lock = threading.Lock()


def request_started(trace_id: str, method: str, path: str,
                    clock: Clock = time.monotonic) -> None:
    """Record an open HTTP request. Store the path only: a query string can
    hold personal data."""
    with _open_lock:
        _open[trace_id] = (method, path, clock())


def request_finished(trace_id: str, slow_sec: float | None = None,
                     clock: Clock = time.monotonic) -> float | None:
    """Forget an open HTTP request and return its duration in seconds.

    A request that took `slow_sec` or more gets a warning line, so a stall
    report that came late can be matched to its request."""
    with _open_lock:
        entry = _open.pop(trace_id, None)
    if entry is None:
        return None
    method, path, started = entry
    took = clock() - started
    limit = stall_sec_from_env() if slow_sec is None else slow_sec
    if took >= limit:
        log.warning("slow HTTP request: %s %s took %.1f s (trace id %s)",
                    method, path, took, trace_id)
    return took


def open_requests(clock: Clock = time.monotonic) -> list[dict]:
    """The open HTTP requests, the oldest first."""
    now = clock()
    with _open_lock:
        items = list(_open.items())
    items.sort(key=lambda item: item[1][2])        # by start time
    return [{"trace_id": rid, "method": m, "path": p,
             "age_sec": round(now - t, 1)} for rid, (m, p, t) in items]


def _requests_text(rows: list[dict]) -> str:
    if not rows:
        return "no open HTTP requests"
    lines = [f"{r['method']} {r['path']} open {r['age_sec']:.0f} s "
             f"(trace id {r['trace_id']})" for r in rows[:MAX_LISTED_REQUESTS]]
    if len(rows) > MAX_LISTED_REQUESTS:
        lines.append(f"and {len(rows) - MAX_LISTED_REQUESTS} more")
    return "\n".join(lines)


# ---- heartbeat ----------------------------------------------------------------

class Heartbeat:
    """One per process. `beat()` runs about once a second.

    `healthy` decides if the beat may ping systemd. When it returns False the
    pings stop, and systemd restarts the process after WatchdogSec=.
    `notify_admins` sends a stall DM. It runs on a new thread, so a slow Slack
    call never blocks the caller.

    Only one heartbeat per process may use `arm_dumps`: faulthandler has one
    timer per process.
    """

    def __init__(self, name: str, *, stall_sec: float | None = None,
                 healthy: Callable[[], bool] | None = None,
                 notify_admins: Callable[[str], None] | None = None,
                 arm_dumps: bool = True,
                 clock: Clock = time.monotonic) -> None:
        self.name = name
        self.stall_sec = stall_sec_from_env() if stall_sec is None else stall_sec
        self.ping_every = ping_interval()
        self._healthy = healthy
        self._notify_admins = notify_admins
        self._arm_dumps = arm_dumps
        self._clock = clock
        self._lock = threading.Lock()
        self._last = clock()
        self._last_ping: float | None = None
        self._last_arm: float | None = None
        self._last_dm: float | None = None
        self._reported = False       # the monitor reported the current stall
        self._was_healthy = True

    # -- the beat ----------------------------------------------------------

    def beat(self) -> None:
        """Record that the process is alive. Never raises."""
        try:
            self._beat()
        except Exception:
            log.exception("watchdog beat failed")

    def _beat(self) -> None:
        now = self._clock()
        with self._lock:
            gap = now - self._last
            self._last = now
            reported = self._reported
            self._reported = False
        if gap >= self.stall_sec:
            if reported:
                log.warning("%s: heartbeat back after %.0f s", self.name, gap)
            else:
                # No Python thread ran during the stall: the GIL was held.
                # faulthandler wrote the stacks to the journal at the time.
                self._report(f"{self.name} was frozen for {gap:.0f} s and "
                             "runs again. The stack of each thread at the "
                             "freeze is in the journal (faulthandler).",
                             with_stacks=False)
        if self._arm_dumps and (self._last_arm is None
                                or now - self._last_arm >= ARM_EVERY_SEC):
            self._arm(now)
        if self.ping_every is not None and (
                self._last_ping is None
                or now - self._last_ping >= self.ping_every):
            if self._is_healthy():
                sd_notify("WATCHDOG=1")
                self._last_ping = now

    def _arm(self, now: float) -> None:
        stream = _stderr()
        if stream is None:
            self._arm_dumps = False
            return
        try:
            faulthandler.dump_traceback_later(self.stall_sec, exit=False,
                                              file=stream)
        except (OSError, ValueError, RuntimeError):
            log.warning("faulthandler timer failed; stack dumps are off",
                        exc_info=True)
            self._arm_dumps = False
            return
        self._last_arm = now

    def _is_healthy(self) -> bool:
        if self._healthy is None:
            return True
        try:
            ok = bool(self._healthy())
        except Exception:
            log.exception("%s: health check raised", self.name)
            ok = False
        if not ok and self._was_healthy:
            log.error("%s: health check failed; systemd watchdog pings stop, "
                      "so systemd restarts the process", self.name)
        elif ok and not self._was_healthy:
            log.warning("%s: health check passes again; pings resume",
                        self.name)
        self._was_healthy = ok
        return ok

    # -- the monitor -------------------------------------------------------

    def check_stall(self) -> bool:
        """Report a stall that is still going on. Return True on a new report.

        The web process calls this from a monitor thread. It can run while
        the event loop is blocked and the GIL is free."""
        now = self._clock()
        with self._lock:
            age = now - self._last
            if age < self.stall_sec or self._reported:
                return False
            self._reported = True
        self._report(f"{self.name}: no heartbeat for {age:.0f} s. The event "
                     "loop is blocked.", with_stacks=True)
        return True

    def stop(self) -> None:
        """Stop the stack-dump timer."""
        if self._arm_dumps:
            try:
                faulthandler.cancel_dump_traceback_later()
            except Exception:
                log.debug("cancel_dump_traceback_later failed", exc_info=True)

    # -- reporting ---------------------------------------------------------

    def _report(self, headline: str, *, with_stacks: bool) -> None:
        requests = _requests_text(open_requests(self._clock))
        body = f"{headline}\nOpen HTTP requests:\n{requests}"
        if with_stacks:
            log.error("%s\nThread stacks:\n%s", body, thread_stacks())
        else:
            log.error("%s", body)
        if self._notify_admins is None:
            return
        now = self._clock()
        with self._lock:
            if (self._last_dm is not None
                    and now - self._last_dm < DM_COOLDOWN_SEC):
                return
            self._last_dm = now
        text = (f":rotating_light: *QueryHub freeze watchdog*\n{headline}\n"
                f"```{requests}```")
        threading.Thread(target=self._send_dm, args=(text,),
                         name="watchdog-dm", daemon=True).start()

    def _send_dm(self, text: str) -> None:
        try:
            self._notify_admins(text)  # type: ignore[misc]
        except Exception:
            log.exception("%s: stall DM failed", self.name)


# ---- runners ------------------------------------------------------------------

def start_thread(hb: Heartbeat, stop: threading.Event) -> threading.Thread:
    """Run the heartbeat on its own daemon thread until `stop` is set.

    For the bot process, which has no event loop. A Python thread stops only
    when the GIL is held, so this detects a frozen process."""
    def _run() -> None:
        while True:
            hb.beat()
            if stop.wait(BEAT_SEC):
                break
        hb.stop()

    thread = threading.Thread(target=_run, name="watchdog", daemon=True)
    thread.start()
    return thread


async def run_async(hb: Heartbeat) -> None:
    """Beat from the event loop until the task is cancelled."""
    try:
        while True:
            hb.beat()
            await asyncio.sleep(BEAT_SEC)
    finally:
        hb.stop()


def start_monitor(hb: Heartbeat, stop: threading.Event) -> threading.Thread:
    """Watch the age of the heartbeat from a daemon thread."""
    def _run() -> None:
        while not stop.wait(MONITOR_EVERY_SEC):
            try:
                hb.check_stall()
            except Exception:
                log.exception("watchdog monitor failed")

    thread = threading.Thread(target=_run, name="watchdog-monitor",
                              daemon=True)
    thread.start()
    return thread
