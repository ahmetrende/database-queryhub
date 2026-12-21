"""Tab sessions: a super-admin's web editor tab keeps one PostgreSQL
connection between its runs (operator, 2026-12-20: "I ran CREATE TEMP TABLE
in a tab. Some time later I ran a query on it in the same tab.")."""
import os
import pickle
import struct
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest
from psycopg import pq

from queryhub import core_submit, exec_worker as ew, executor as ex, replicas
from queryhub import tab_session as ts
from queryhub.web import mapping


@pytest.fixture(autouse=True)
def _clean():
    ts.close_all()
    ts._run_locks.clear()
    yield
    ts.close_all()
    ts._run_locks.clear()
    with ew._holders_lock:
        gone = list(ew._holders.values())
        ew._holders.clear()
    for h in gone:
        try:
            h.proc.kill()
            h.proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            pass


# ---- keys and limits --------------------------------------------------------

@pytest.mark.parametrize("value,ok", [
    ("3f2b8c1e-9d4a-4c2e-8f1a-2b3c4d5e6f70", True),
    ("abc_DEF-12", True),
    ("short", False),
    ("x" * 65, False),
    ("has space here", False),
    ("key-\u00e9-0001", False),          # letters outside ASCII
    (None, False),
])
def test_valid_key(value, ok):
    assert ts.valid_key(value) is ok


def test_key_of_names_person_tab_target_and_database():
    row = {"session_key": "k" * 10, "requester_slack_id": "U1",
           "target_server_id": 7, "database_name": "app"}
    assert ts.key_of(row) == ("U1", "k" * 10, 7, "app")
    assert ts.key_of({**row, "session_key": None}) is None


def test_cap_refusal(monkeypatch):
    monkeypatch.setattr(ts, "max_per_person", lambda: 2)
    monkeypatch.setattr(ts, "max_total", lambda: 3)
    assert ts.cap_refusal(1, 2) is None
    assert ts.cap_refusal(2, 2) == ts.SKIP_PERSON_CAP
    assert ts.cap_refusal(1, 3) == ts.SKIP_TOTAL_CAP


@pytest.mark.parametrize("kw,kept", [
    ({}, True),
    ({"unrestricted": False}, False),
    ({"engine": "mssql"}, False),
    ({"engine": None}, True),
    ({"run_on": "replica"}, False),
    ({"run_on": "primary"}, True),
    ({"scheduled": True}, False),
])
def test_submit_keeps_the_key_only_for_a_super_admin_run_now_on_postgres(kw, kept):
    args = {"unrestricted": True, "engine": "postgres", "run_on": "auto",
            "scheduled": False, **kw}
    key = "a1b2c3d4e5f6"
    assert core_submit.keep_session_key(key, **args) == (key if kept else None)


def test_submit_drops_a_key_of_the_wrong_shape():
    assert core_submit.keep_session_key(
        "bad key!", unrestricted=True, engine="postgres", run_on="auto",
        scheduled=False) is None


def test_the_row_carries_the_key_to_the_executor():
    assert "session_key" in core_submit.REQUEST_RETURNING


# ---- the connection of a session (Lease) ------------------------------------

class _Conn:
    """Enough of a psycopg connection for Lease."""

    def __init__(self, name="c1"):
        self.name = name
        self.closed = False
        self.broken = False
        self.autocommit = False
        self.sent: list = []
        self.rollbacks = 0
        self.info = SimpleNamespace(transaction_status=pq.TransactionStatus.IDLE)
        self.fail_next = False

    def execute(self, stmt):
        if self.fail_next:
            self.fail_next = False
            raise RuntimeError("server closed the connection")
        self.sent.append((stmt if isinstance(stmt, str) else "composed",
                          self.autocommit))
        return self

    def rollback(self):
        self.rollbacks += 1
        self.info.transaction_status = pq.TransactionStatus.IDLE

    def close(self):
        self.closed = True


KEY = ("U1", "tab-key-0001", 7, "app")


def _lease(connect, *, autocommit=False, read_only=False, key=KEY):
    return ts.Lease(key=key, person=key[0], connect=connect,
                    autocommit=autocommit, read_only=read_only,
                    app_name="queryhub req=1 by=x",
                    open_sql=["SET search_path = public, pg_catalog"])


def test_the_second_run_gets_the_same_connection():
    made = []

    def connect():
        made.append(_Conn(f"c{len(made) + 1}"))
        return made[-1]

    with _lease(connect) as c1:
        pass
    first = _lease(connect)
    assert first.new is False
    with _lease(connect) as c2:
        pass
    assert c1 is c2 and len(made) == 1
    # search_path is set once, when the connection opens. A SET of the
    # person stays.
    assert [s for s, _ in c1.sent].count("SET search_path = public, pg_catalog") == 1


def test_values_of_the_run_are_set_outside_a_transaction():
    conn = _Conn()
    with _lease(lambda: conn, read_only=True) as c:
        assert c.autocommit is False
    sets = [(s, ac) for s, ac in conn.sent if s.startswith("SET default_")]
    assert sets == [("SET default_transaction_read_only = on", True)]
    with _lease(lambda: conn, read_only=False, autocommit=True) as c:
        assert c.autocommit is True
    assert ("SET default_transaction_read_only = off", True) in conn.sent


def test_an_open_transaction_never_stays_between_two_runs():
    conn = _Conn()
    with _lease(lambda: conn) as c:
        c.info.transaction_status = pq.TransactionStatus.INTRANS
    assert conn.rollbacks == 1 and not conn.closed


def test_a_script_block_left_open_is_rolled_back():
    conn = _Conn()
    with _lease(lambda: conn, autocommit=True) as c:
        c.info.transaction_status = pq.TransactionStatus.INERROR
    assert ("ROLLBACK", True) in conn.sent


def test_a_failed_run_keeps_the_session():
    conn = _Conn()
    with pytest.raises(ValueError):
        with _lease(lambda: conn) as c:
            c.info.transaction_status = pq.TransactionStatus.INERROR
            raise ValueError("relation does not exist")
    assert conn.rollbacks == 1 and not conn.closed
    assert ts.held_here(KEY)


def test_a_broken_connection_is_replaced():
    made = []

    def connect():
        made.append(_Conn())
        return made[-1]

    with _lease(connect) as c:
        c.broken = True
    assert not ts.held_here(KEY)
    lease = _lease(connect)
    with lease:
        pass
    assert lease.new and len(made) == 2


def test_a_connection_the_server_ended_is_replaced_at_the_next_run():
    made = []

    def connect():
        made.append(_Conn())
        return made[-1]

    with _lease(connect):
        pass
    made[0].fail_next = True       # terminated while idle
    lease = _lease(connect)
    with lease as c:
        assert c is made[1]
    assert lease.new and made[0].closed


def test_notice_handlers_are_removed_after_the_run():
    conn = _Conn()
    removed = []
    with _lease(lambda: conn) as lease_conn:
        pass
    lease = _lease(lambda: conn)
    with lease:
        lease.on_release(lambda: removed.append(1))
    assert removed == [1] and lease_conn is conn


def test_idle_sessions_close(monkeypatch):
    conn = _Conn()
    with _lease(lambda: conn):
        pass
    monkeypatch.setattr(ts, "idle_sec", lambda: 900)
    assert ts.close_idle(now=time.monotonic() + 10) == 0
    assert ts.close_idle(now=time.monotonic() + 901) == 1
    assert conn.closed and not ts.held_here(KEY)


def test_open_count_is_per_person():
    for i, person in enumerate(["U1", "U1", "U2"]):
        key = (person, f"tab-key-000{i}", 7, "app")
        with _lease(lambda: _Conn(), key=key):
            pass
    assert ts.open_count("U1") == 2 and ts.open_count() == 3


# ---- which run gets a session (executor) ------------------------------------

_TARGET = SimpleNamespace(id=7, engine="postgres")
_ROW = {"session_key": "tab-key-0001", "requester_slack_id": "U1",
        "target_server_id": 7, "database_name": "app"}


@pytest.fixture
def role(monkeypatch):
    monkeypatch.setattr(ex, "_super_role_for", lambda p, t, m=None: "dba_owner")
    monkeypatch.setattr(ts, "enabled", lambda: True)


def test_a_super_admin_run_gets_the_session(role):
    key, r, why = ex._tab_session_for(_ROW, _TARGET, True, replicas.AUTO)
    assert key == ts.key_of(_ROW) and r == "dba_owner" and why is None


@pytest.mark.parametrize("row,target,unrestricted,why", [
    ({**_ROW, "session_key": None}, _TARGET, True, None),
    (_ROW, _TARGET, False, None),
    (_ROW, SimpleNamespace(id=7, engine="mssql"), True, None),
])
def test_no_session_and_no_note(role, row, target, unrestricted, why):
    assert ex._tab_session_for(row, target, unrestricted, replicas.AUTO) == (None, None, why)


def test_a_chosen_replica_has_no_session(role):
    chosen = replicas.parse_run_on("replica:12")
    assert ex._tab_session_for(_ROW, _TARGET, True, chosen)[2] == ts.SKIP_REPLICA


def test_a_target_without_a_super_role_has_no_session(monkeypatch):
    monkeypatch.setattr(ts, "enabled", lambda: True)
    monkeypatch.setattr(ex, "_super_role_for", lambda p, t, m=None: None)
    assert ex._tab_session_for(_ROW, _TARGET, True, replicas.AUTO)[2] == ts.SKIP_NO_ROLE


def test_off_switch(monkeypatch, role):
    monkeypatch.setattr(ts, "enabled", lambda: False)
    assert ex._tab_session_for(_ROW, _TARGET, True, replicas.AUTO)[2] == ts.SKIP_OFF


def test_the_session_role_is_the_ddl_one(monkeypatch):
    asked = []
    monkeypatch.setattr(ts, "enabled", lambda: True)
    monkeypatch.setattr(ex, "_super_role_for",
                        lambda p, t, m=None: asked.append(m) or "dba_owner")
    ex._tab_session_for(_ROW, _TARGET, True, replicas.AUTO)
    assert asked == ["ddl"]


# ---- the Messages line --------------------------------------------------------

def test_messages_line():
    assert "opened a new session" in mapping._session_note_text({"state": "new"})
    assert "15 minutes" in mapping._session_note_text({"state": "new"})
    assert mapping._session_note_text({"state": "reused"}) == \
        "This ran in the session of this tab."
    text = mapping._session_note_text({"state": "skipped", "reason": "person_cap"})
    assert "its own connection" in text and "most tab sessions" in text
    assert mapping._session_note_text({"state": "skipped", "reason": "?"}) is None


# ---- the session worker loop (child side) -----------------------------------

def _frame(request: dict) -> bytes:
    body = pickle.dumps(request)
    return struct.pack(">Q", len(body)) + body


def test_the_loop_runs_each_request_and_answers():
    r_in, w_in = os.pipe()
    r_ack, w_ack = os.pipe()
    ran = []

    def run_one(req):
        ran.append(req["id"])
        if req["id"] == 2:
            raise RuntimeError("boom")

    os.write(w_in, _frame({"id": 1}) + _frame({"id": 2}))
    os.close(w_in)
    code = ew._session_loop(r_in, w_ack, run_one, threading.Event(), lambda: 60)
    os.close(w_ack)
    assert code == 0 and ran == [1, 2]
    assert os.read(r_ack, 64) == ew._ACK_OK + ew._ACK_ERR


def test_the_loop_ends_when_idle():
    r_in, _w_in = os.pipe()
    _r_ack, w_ack = os.pipe()
    started = time.monotonic()
    code = ew._session_loop(r_in, w_ack, lambda r: None, threading.Event(),
                            lambda: 0.2)
    assert code == ew._IDLE_EXIT and time.monotonic() - started < 3


def test_the_loop_ends_on_stop_between_runs():
    r_in, _w_in = os.pipe()
    _r_ack, w_ack = os.pipe()
    stop = threading.Event()
    stop.set()
    assert ew._session_loop(r_in, w_ack, lambda r: None, stop, lambda: 60) == 0


# ---- session workers (parent side), with real child processes ---------------

_ECHO = r"""
import os, struct, sys
def rd(n):
    b = b""
    while len(b) < n:
        c = os.read(0, n - len(b))
        if not c:
            sys.exit(0)
        b += c
    return b
while True:
    n = struct.unpack(">Q", rd(8))[0]
    rd(n)
    os.write(1, b"ok\n")
"""


def _spawner(*codes):
    """Start the scripts in order; the last one repeats."""
    made = []

    def spawn():
        code = codes[min(len(made), len(codes) - 1)]
        made.append(subprocess.Popen([sys.executable, "-c", code],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE))
        return made[-1]
    return spawn, made


@pytest.fixture
def parent(monkeypatch):
    seen = {"settle": [], "stop": []}
    monkeypatch.setattr(ew, "budget_sec", lambda: 30)
    monkeypatch.setattr(ew, "_settle",
                        lambda c, r, a, n: seen["settle"].append((a, n)))
    monkeypatch.setattr(ew, "_stop_backend", lambda rid: seen["stop"].append(rid))
    monkeypatch.setattr(ts, "enabled", lambda: True)
    import queryhub.long_run as lr
    monkeypatch.setattr(lr, "extra_sec", lambda r: 0)
    return seen


def _row(rid, tab="tab-key-0001", person="U1"):
    return {"id": rid, "session_key": tab, "requester_slack_id": person,
            "target_server_id": 7, "database_name": "app"}


def test_runs_of_one_tab_share_one_worker(monkeypatch, parent):
    spawn, made = _spawner(_ECHO)
    monkeypatch.setattr(ew, "_spawn_session", spawn)
    monkeypatch.setattr(ew, "_spawn", lambda r: pytest.fail("normal worker"))
    ew.run(_row(1), None)
    ew.run(_row(2), None)
    assert len(made) == 1 and parent["settle"] == []
    ew.run(_row(3, tab="tab-key-0002"), None)
    assert len(made) == 2 and ew.session_count("U1") == 2


def test_over_the_limit_runs_in_a_normal_worker(monkeypatch, parent):
    spawn, made = _spawner(_ECHO)
    monkeypatch.setattr(ew, "_spawn_session", spawn)
    monkeypatch.setattr(ts, "max_per_person", lambda: 1)
    sent = []

    class _Done:
        pid = 1

        def wait(self, timeout=None):
            return 0
    monkeypatch.setattr(ew, "_spawn", lambda r: sent.append(r) or _Done())
    ew.run(_row(1), None)
    ew.run(_row(2, tab="tab-key-0002"), None)
    assert len(made) == 1
    assert sent[0]["session_key"] is None
    assert sent[0]["_tab_session"] == {"state": "skipped", "reason": ts.SKIP_PERSON_CAP}


def test_a_worker_that_ended_idle_is_replaced_and_the_run_goes_on(monkeypatch, parent):
    spawn, made = _spawner("import sys; sys.exit(3)", _ECHO)
    monkeypatch.setattr(ew, "_spawn_session", spawn)
    monkeypatch.setattr(ew, "_row_unclaimed", lambda rid: True)
    made_holder, _ = ew._holder_for(ts.key_of(_row(1)), "U1")
    made_holder.proc.wait(timeout=10)
    # _holder_for forgets an ended worker, so the race is forced here: the
    # request goes to the worker that has just ended.
    ew._run_in_session(made_holder, ts.key_of(_row(1)), _row(1), None, 30)
    assert len(made) == 2 and parent["settle"] == []


def test_a_worker_past_its_budget_is_killed_and_the_session_ends(monkeypatch, parent):
    spawn, made = _spawner("import time; time.sleep(60)")
    monkeypatch.setattr(ew, "_spawn_session", spawn)
    monkeypatch.setattr(ew, "budget_sec", lambda: 1)
    started = time.monotonic()
    ew.run(_row(5), None)
    assert time.monotonic() - started < 10
    assert [a for a, _ in parent["settle"]] == [ew.ACTION_BUDGET]
    assert "session of this tab ended" in parent["settle"][0][1]
    assert parent["stop"] == [5]
    assert made[0].poll() is not None and ew.session_count() == 0


def test_a_failed_run_fails_the_row_and_keeps_the_worker(monkeypatch, parent):
    err = _ECHO.replace('b"ok\\n"', 'b"err\\n"')
    spawn, made = _spawner(err)
    monkeypatch.setattr(ew, "_spawn_session", spawn)
    ew.run(_row(6), None)
    assert [a for a, _ in parent["settle"]] == [ew.ACTION_WORKER_DIED]
    assert made[0].poll() is None


def test_close_sessions_lets_the_workers_end(monkeypatch, parent):
    spawn, made = _spawner(_ECHO)
    monkeypatch.setattr(ew, "_spawn_session", spawn)
    ew.run(_row(1), None)
    ew.close_sessions()
    assert made[0].wait(timeout=10) == 0


def test_turning_it_off_ends_an_open_session_at_its_next_run(monkeypatch, parent):
    spawn, made = _spawner(_ECHO)
    monkeypatch.setattr(ew, "_spawn_session", spawn)

    class _Done:
        pid = 1

        def wait(self, timeout=None):
            return 0
    sent = []
    monkeypatch.setattr(ew, "_spawn", lambda r: sent.append(r) or _Done())
    ew.run(_row(1), None)
    monkeypatch.setattr(ts, "enabled", lambda: False)
    ew.run(_row(2), None)
    assert made[0].wait(timeout=10) == 0
    assert sent[0]["_tab_session"] == {"state": "skipped", "reason": ts.SKIP_OFF}


def test_a_requester_who_lost_super_admin_loses_the_held_connection(role):
    conn = _Conn()
    key = ts.key_of(_ROW)
    with _lease(lambda: conn, key=key):
        pass
    assert ts.held_here(key)
    assert ex._tab_session_for(_ROW, _TARGET, False, replicas.AUTO) == (None, None, None)
    assert conn.closed and not ts.held_here(key)


def test_the_key_holds_the_requester_so_another_person_gets_another_session():
    other = {**_ROW, "requester_slack_id": "U2"}
    assert ts.key_of(other) != ts.key_of(_ROW)


# ---- what a run in a session may hold (query_safety) -------------------------

def _an(sql, session=True, unrestricted=True, engine="postgres"):
    from queryhub import query_safety
    return query_safety.analyze(sql, engine=engine, unrestricted=unrestricted,
                                session=session)


def test_a_session_run_may_hold_set_statements_only():
    rep = _an("SET work_mem = '64MB'")
    assert not rep.blocked, rep.blockers
    assert rep.main_tier == "ro"
    assert _an("SET work_mem = '64MB'", session=False).blocked
    assert _an("SET work_mem = '64MB'", unrestricted=False).blocked


@pytest.mark.parametrize("sql", [
    "FETCH 10 FROM c", "MOVE 5 IN c", "CLOSE c",
    "DECLARE c CURSOR WITH HOLD FOR SELECT 1",
    "PREPARE p AS SELECT 1", "EXECUTE p", "DEALLOCATE p"])
def test_a_session_run_may_use_a_cursor_or_a_prepared_statement_alone(sql):
    assert not _an(sql).blocked
    assert _an(sql, session=False).blocked


@pytest.mark.parametrize("sql", [
    "DECLARE c CURSOR FOR SELECT 1", "SAVEPOINT a", "RELEASE a",
    "ROLLBACK TO SAVEPOINT a"])
def test_alone_these_have_nothing_to_work_on_even_in_a_session(sql):
    rep = _an(sql)
    assert rep.blocked
    assert "Each run ends with COMMIT or ROLLBACK" in rep.blockers[0]


def test_the_messages_line_is_a_detail_of_its_step():
    row = {"run_notes": {"statements": [], "session": {"state": "reused"}}}
    lines = [m for m in mapping._run_note_messages(row, "t")
             if "session" in m.get("text", "")]
    assert lines and lines[0]["detail"] is True and lines[0]["step"] == "started"
