"""Keep one PostgreSQL connection per web editor tab of a super-admin.

A desktop client keeps its connection open between runs. A temp table, a SET
value or a WITH HOLD cursor of one run is there for the next run. Before this
module, every QueryHub run opened its own connection and closed it at the end,
so the second run of

    CREATE TEMP TABLE t AS SELECT ...;     -- run 1
    SELECT * FROM t;                       -- run 2, same tab

failed with `relation "t" does not exist`.

Who gets a session: a super-admin's request from the web editor, on a
PostgreSQL target, that runs now and is not sent to a read replica. The web
stores the random key of the tab in `requests.session_key` (migration 238).
Every other request runs on its own connection, as before.

The rules of a session:

1. One connection per key: requester + tab key + target + database.
2. The connection uses the DDL login and the super-admin role of the target,
   for every tier. So a temp table that a DDL run made is there for a
   read-only run. A read-only run sets `default_transaction_read_only = on`
   before its transaction starts. The audit keeps the tier of each request.
3. Every run ends with COMMIT or ROLLBACK. An open transaction never stays
   between two runs.
4. The connection closes after `tab_session_idle_sec` without a run (900 s).
5. A service restart closes every session.

Where the connection lives: in the process that runs `executor._run`. With
`exec_isolation = process` that is one long-lived worker process per session
(exec_worker). The parent counts the sessions and applies the limits. With
`exec_isolation = thread` it is the service process, and this module applies
the limits.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from . import config as cfg

log = logging.getLogger(__name__)

#: The engine that has sessions.
ENGINE = "postgres"
#: Longest tab key that the web may send.
MAX_KEY_LEN = 64

#: Reasons that a request with a tab key ran on its own connection. The web
#: shows one line for each (web/mapping.py).
SKIP_PERSON_CAP = "person_cap"
SKIP_TOTAL_CAP = "total_cap"
SKIP_REPLICA = "replica"
SKIP_NO_ROLE = "no_role"
SKIP_OFF = "off"


def enabled() -> bool:
    try:
        return (cfg.get_setting("tab_session_enabled", "on") or "").strip().lower() != "off"
    except Exception:  # noqa: BLE001 — a config read never blocks a run
        return False


def idle_sec() -> int:
    try:
        return max(60, cfg.get_int("tab_session_idle_sec", 900))
    except Exception:  # noqa: BLE001
        return 900


def max_per_person() -> int:
    try:
        return max(0, cfg.get_int("tab_session_max_per_person", 3))
    except Exception:  # noqa: BLE001
        return 3


def max_total() -> int:
    try:
        return max(0, cfg.get_int("tab_session_max_total", 6))
    except Exception:  # noqa: BLE001
        return 6


def valid_key(value: str | None) -> bool:
    """A tab key is 8 to 64 letters, digits, `-` or `_`."""
    if not value or not (8 <= len(value) <= MAX_KEY_LEN):
        return False
    return all(c.isascii() and (c.isalnum() or c in "-_") for c in value)


def key_of(request: dict) -> tuple | None:
    """The session key of a request row, or None when it has none."""
    sk = request.get("session_key")
    if not sk:
        return None
    return (request.get("requester_slack_id"), sk,
            request.get("target_server_id"), request.get("database_name"))


def cap_refusal(person_open: int, total_open: int) -> str | None:
    """Why one more session cannot open, or None when it can."""
    if person_open >= max_per_person():
        return SKIP_PERSON_CAP
    if total_open >= max_total():
        return SKIP_TOTAL_CAP
    return None


# ---------------------------------------------------------------------------
# The connections of this process
# ---------------------------------------------------------------------------

@dataclass
class _Held:
    conn: Any
    last_used: float
    person: str | None


_held: dict[tuple, _Held] = {}
_lock = threading.Lock()
# One run at a time per session. With exec_isolation = process the parent
# already waits; with `thread` two runs of one tab would share a connection.
_run_locks: dict[tuple, threading.Lock] = {}


def _run_lock(key: tuple) -> threading.Lock:
    with _lock:
        lk = _run_locks.get(key)
        if lk is None:
            lk = _run_locks[key] = threading.Lock()
        return lk
_reaper_started = False


def _usable(conn) -> bool:
    return conn is not None and not conn.closed and not getattr(conn, "broken", False)


def _close(conn) -> None:
    try:
        conn.close()
    except Exception:  # noqa: BLE001
        pass


def open_count(person: str | None = None) -> int:
    with _lock:
        return sum(1 for k, h in _held.items()
                   if person is None or h.person == person)


def close_idle(now: float | None = None) -> int:
    """Close every connection that has had no run for `idle_sec`. Returns
    how many closed."""
    limit = idle_sec()
    now = time.monotonic() if now is None else now
    with _lock:
        old = [k for k, h in _held.items() if now - h.last_used >= limit]
        gone = [_held.pop(k) for k in old]
    for h in gone:
        _close(h.conn)
    if gone:
        log.info("closed %s idle tab session(s)", len(gone))
    return len(gone)


def drop(key: tuple) -> bool:
    """Close the connection of `key` now, after any run that uses it. Used
    when the requester is no longer a super-admin. True when one closed."""
    with _run_lock(key):
        with _lock:
            h = _held.pop(key, None)
        if h is not None:
            _close(h.conn)
            log.info("tab session closed: its requester may no longer use it")
    return h is not None


def close_all() -> None:
    with _lock:
        gone = list(_held.values())
        _held.clear()
    for h in gone:
        _close(h.conn)


def _start_reaper() -> None:
    """In thread mode the service process holds the connections, so a thread
    closes the idle ones. A session worker process closes on its own."""
    global _reaper_started
    with _lock:
        if _reaper_started:
            return
        _reaper_started = True

    def loop() -> None:
        while True:
            time.sleep(60)
            try:
                close_idle()
            except Exception:  # noqa: BLE001
                log.exception("tab session reaper failed")

    threading.Thread(target=loop, name="tab-session-reaper", daemon=True).start()


@dataclass
class Lease:
    """The connection of one session for one run.

    `__enter__` gives the held connection, or a new one from `connect`. It
    first sets the values of this run (read-only on or off, the application
    name) outside a transaction, then the autocommit mode that the run asks
    for. `__exit__` ends any open transaction with ROLLBACK. A broken
    connection is closed and forgotten, so the next run opens a new one."""

    key: tuple
    person: str | None
    connect: Callable[[], Any]
    autocommit: bool
    read_only: bool
    app_name: str
    #: Run once, in autocommit, when the connection opens.
    open_sql: list = field(default_factory=list)
    new: bool = False
    _conn: Any = None
    _on_release: list = field(default_factory=list)
    _lk: Any = None

    def on_release(self, fn: Callable[[], None]) -> None:
        self._on_release.append(fn)

    def __enter__(self):
        self._lk = _run_lock(self.key)
        self._lk.acquire()
        try:
            return self._enter()
        except BaseException:
            self._lk.release()
            raise

    def _enter(self):
        with _lock:
            held = _held.get(self.key)
        conn = held.conn if held is not None else None
        if _usable(conn):
            self._conn = conn
            try:
                self._setup(conn)
                return conn
            except Exception:  # noqa: BLE001 — the server ended it; open a new one
                log.info("tab session: the held connection no longer works; "
                         "opening a new one", exc_info=True)
                self._forget()
        elif held is not None:
            self._conn = conn
            self._forget()
        conn = self.connect()
        self.new = True
        self._conn = conn
        with _lock:
            _held[self.key] = _Held(conn, time.monotonic(), self.person)
        from . import exec_worker
        if exec_worker.mode() == exec_worker.THREAD:
            _start_reaper()
        try:
            self._setup(conn)
        except Exception:
            self._forget()
            raise
        return conn

    def _setup(self, conn) -> None:
        """The values of this run, set outside a transaction."""
        from psycopg import sql as pgsql
        conn.autocommit = True
        if self.new:
            for stmt in self.open_sql:
                conn.execute(stmt)
        conn.execute("SET default_transaction_read_only = "
                     + ("on" if self.read_only else "off"))
        conn.execute(pgsql.SQL("SET application_name = {}").format(
            pgsql.Literal(self.app_name)))
        conn.autocommit = self.autocommit

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            self._exit()
        finally:
            self._lk.release()

    def _exit(self) -> None:
        conn = self._conn
        for fn in self._on_release:
            try:
                fn()
            except Exception:  # noqa: BLE001
                pass
        if not _usable(conn):
            self._forget()
            return
        try:
            from psycopg import pq
            if conn.info.transaction_status != pq.TransactionStatus.IDLE:
                if conn.autocommit:
                    # The script's own BEGIN, left open by a failed statement.
                    conn.execute("ROLLBACK")
                else:
                    conn.rollback()
        except Exception:  # noqa: BLE001 — a connection we cannot clean is dropped
            log.warning("tab session: could not end the open transaction; "
                        "closing the connection", exc_info=True)
            self._forget()
            return
        with _lock:
            held = _held.get(self.key)
            if held is not None and held.conn is conn:
                held.last_used = time.monotonic()

    def _forget(self) -> None:
        conn = self._conn
        with _lock:
            held = _held.get(self.key)
            if held is not None and held.conn is conn:
                _held.pop(self.key, None)
        if conn is not None:
            _close(conn)


def held_here(key: tuple) -> bool:
    """True when this process holds a connection for `key`."""
    with _lock:
        h = _held.get(key)
    return h is not None and _usable(h.conn)
