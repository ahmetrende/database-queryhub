"""The run on the database: the clock, the database error and SQL Server
messages (executor), and how the request card reads them (mapping)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from queryhub import executor
from queryhub.web import mapping

T0 = datetime(2026, 12, 18, 14, 33, 4, 673000, tzinfo=timezone.utc)


def _row(**kw):
    row = {"id": 1, "status": "completed", "created_at": T0,
           "decided_at": T0 + timedelta(seconds=1), "decided_by_slack_id": "U1",
           "decided_by_name": "Jordan Ray",
           "executed_at": T0 + timedelta(seconds=2),
           "completed_at": T0 + timedelta(seconds=5), "query": "SELECT 1"}
    row.update(kw)
    return row


def test_the_finished_step_carries_the_database_time():
    row = _row(db_started_at=T0 + timedelta(seconds=3),
               db_finished_at=T0 + timedelta(seconds=3, milliseconds=359))
    steps = {s["step"]: s for s in mapping.timeline(row)}
    assert steps["started"]["at"] == mapping.iso(row["db_started_at"])
    assert steps["finished"]["at"] == mapping.iso(row["db_finished_at"])
    assert steps["finished"]["ms"] == 359


def test_an_older_request_keeps_its_own_times_and_has_no_duration():
    steps = {s["step"]: s for s in mapping.timeline(_row())}
    assert steps["started"]["at"] == mapping.iso(T0 + timedelta(seconds=2))
    assert steps["finished"]["at"] == mapping.iso(T0 + timedelta(seconds=5))
    assert "ms" not in steps["finished"]


def test_a_dba_approval_carries_the_role():
    steps = {s["step"]: s for s in mapping.timeline(
        _row(), is_dba=lambda uid: uid == "U1")}
    assert steps["decided"]["by"] == "Jordan Ray"
    assert steps["decided"]["role"] == "dba"
    plain = {s["step"]: s for s in mapping.timeline(_row(), is_dba=lambda uid: False)}
    assert "role" not in plain["decided"]


def test_database_notices_are_tagged():
    row = _row(run_notes={"statements": [{"i": 1, "leading": "DROP", "rows": 0}],
                          "notices": [{"i": 1, "severity": "NOTICE",
                                       "text": 'table "t" does not exist, skipping'}]})
    lines = [m for m in mapping.status_messages(row) if m.get("db")]
    assert [m["text"] for m in lines] == ['NOTICE: table "t" does not exist, skipping']


def test_the_clock_records_start_stop_and_error(monkeypatch):
    stored = []

    class _Cur:
        def execute(self, sql, params):
            stored.append(params)

    class _Tx:
        def __enter__(self):
            return _Cur()

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(executor.db, "transaction", lambda: _Tx())
    executor._db_clock_start(9001)
    executor._db_clock_error(9001, RuntimeError("boom 'secret'"))
    executor._store_db_clock(9001)
    start, end, error, rid = stored[0]
    assert rid == 9001 and start is not None and end is not None and end >= start
    assert error.startswith("RuntimeError: boom")
    # The entry is gone: a second store writes nothing.
    executor._store_db_clock(9001)
    assert len(stored) == 1


def test_an_error_before_the_database_has_no_times(monkeypatch):
    stored = []

    class _Tx:
        def __enter__(self):
            return SimpleNamespace(execute=lambda sql, params: stored.append(params))

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(executor.db, "transaction", lambda: _Tx())
    executor._db_clock_error(9002, OSError("connect failed"))
    executor._store_db_clock(9002)
    start, end, error, _ = stored[0]
    assert start is None and end is None and "connect failed" in error


def test_the_postgres_error_text_keeps_its_fields():
    diag = SimpleNamespace(message_primary="duplicate key value violates unique constraint \"u\"",
                           severity_nonlocalized="ERROR", message_detail="Key (id)=(1) already exists.",
                           message_hint=None, context=None, sqlstate="23505")
    text = executor._db_error_text(SimpleNamespace(diag=diag))
    assert text.splitlines() == [
        'ERROR:  duplicate key value violates unique constraint "u"',
        "DETAIL:  Key (id)=(1) already exists.",
        "SQLSTATE: 23505"]


def test_sql_server_messages_lose_the_driver_prefix_and_the_connect_chatter():
    cur = SimpleNamespace(messages=[
        ("[01000] (5701)", "[Microsoft][ODBC Driver 18 for SQL Server][SQL Server]Changed database context to 'x'."),
        ("[01000] (0)", "[Microsoft][ODBC Driver 18 for SQL Server][SQL Server]hello from PRINT"),
    ])
    assert executor._mssql_messages(cur) == [{"severity": "INFO", "text": "hello from PRINT"}]
    res = SimpleNamespace(notices=[])
    executor._add_mssql_messages(res, cur)
    assert res.notices == [{"severity": "INFO", "text": "hello from PRINT"}]
    executor._add_mssql_messages(SimpleNamespace(), cur)   # no notices list: no error
