"""Savepoints, cursors, prepared statements and other session statements that a
super-admin runs, as in a desktop client.

Operator request, 2026-12-20: a super-admin does everything here, except what
was left out for security. Opened for the super-admin path only:

1. PostgreSQL: SAVEPOINT, RELEASE, ROLLBACK TO SAVEPOINT, DECLARE / FETCH /
   MOVE / CLOSE, PREPARE / EXECUTE / DEALLOCATE, NOTIFY / LISTEN / UNLISTEN.
2. SQL Server: DBCC, DECLARE and SET @variable, cursors, PRINT, THROW,
   WAITFOR and BULK INSERT. A script with DECLARE runs as one batch.

Still refused for everyone: a plain ROLLBACK or COMMIT in the middle of a
script, RESET, DISCARD and COPY on PostgreSQL, and BACKUP, RESTORE, SHUTDOWN
and SET options on SQL Server. The tests come in pairs, so neither side can
drift.
"""
import pytest

from queryhub import query_safety as qs, stmt_guard


def _super(sql, engine="postgres"):
    return qs.analyze(sql, engine=engine, unrestricted=True)


# --- 1. PostgreSQL -----------------------------------------------------------

PG_SCRIPTS = [
    "SAVEPOINT a; UPDATE t SET a = 1 WHERE id = 1; ROLLBACK TO SAVEPOINT a",
    "BEGIN; SAVEPOINT a; UPDATE t SET a = 1 WHERE id = 1; "
    "ROLLBACK TRANSACTION TO a; RELEASE SAVEPOINT a; COMMIT",
    'SAVEPOINT "Step 1"; SELECT 1; RELEASE "Step 1"',
    "DECLARE c CURSOR FOR SELECT * FROM t; FETCH 10 FROM c; MOVE NEXT IN c; CLOSE c",
    "DECLARE c NO SCROLL CURSOR WITHOUT HOLD FOR VALUES (1); FETCH ALL c; CLOSE ALL",
    "PREPARE p (int, numeric(10, 2)) AS UPDATE t SET a = $2 WHERE id = $1; "
    "EXECUTE p(1, 2.5); DEALLOCATE p",
    "PREPARE p AS SELECT 1; EXECUTE p; DEALLOCATE PREPARE p",
    "NOTIFY ch, 'it''s done'",
    "LISTEN ch; UNLISTEN *",
    "-- step 1\nSAVEPOINT a; /* note */ SELECT 1",
]


@pytest.mark.parametrize("sql", PG_SCRIPTS)
def test_a_super_admin_runs_them_at_the_top_tier(sql):
    r = _super(sql)
    assert not r.blocked, r.blockers
    assert r.main_tier == "ddl"


@pytest.mark.parametrize("sql", PG_SCRIPTS)
def test_everyone_else_is_still_refused(sql):
    assert qs.analyze(sql).blocked


@pytest.mark.parametrize("sql", [
    "UPDATE t SET a = 1 WHERE id = 1; ROLLBACK; SELECT 1",
    "UPDATE t SET a = 1 WHERE id = 1; COMMIT; SELECT 1",
    "SAVEPOINT a; ROLLBACK AND CHAIN; SELECT 1",
    "SAVEPOINT a; RESET ALL; SELECT 1",
    "SAVEPOINT a; DISCARD ALL; SELECT 1",
    "SAVEPOINT a; COPY t TO '/tmp/x'",
])
def test_the_structural_refusals_stay(sql):
    """A plain ROLLBACK or COMMIT would end QueryHub's transaction. RESET and
    DISCARD would undo the SET LOCAL hardening. COPY reaches a server file."""
    assert _super(sql).blocked, sql


@pytest.mark.parametrize("sql", [
    "PREPARE p AS SELECT pg_read_file('x'); EXECUTE p",
    "PREPARE p AS SELECT 1; EXECUTE p(pg_read_file('x'))",
    "DECLARE c CURSOR FOR SELECT pg_read_file('x'); FETCH c",
    "DECLARE c CURSOR FOR SELECT * FROM dblink('h', 'q') AS x(a int); FETCH c",
])
def test_a_blocked_function_cannot_hide_in_a_cursor_or_a_prepare(sql):
    assert _super(sql).blocked, sql


@pytest.mark.parametrize("sql,word", [
    ("SAVEPOINT a, b; SELECT 1", "SAVEPOINT"),
    ("RELEASE pg_read_file('x'); SELECT 1", "RELEASE"),
    ("FETCH 10 FROM c, pg_read_file('x'); SELECT 1", "FETCH"),
    ("MOVE FORWARD pg_read_file('x') IN c; SELECT 1", "MOVE"),
    ("CLOSE c, d; SELECT 1", "CLOSE"),
    ("DEALLOCATE p(1); SELECT 1", "DEALLOCATE"),
    # It would also remove what the driver of the executor prepared.
    ("PREPARE p AS SELECT 1; DEALLOCATE ALL; SELECT 1", "DEALLOCATE ALL"),
    ("PREPARE p AS SELECT 1; DEALLOCATE PREPARE ALL; SELECT 1", "DEALLOCATE ALL"),
    ("NOTIFY ch, pg_read_file('x')", "NOTIFY"),
    ("LISTEN (SELECT 1)", "LISTEN"),
    ("DECLARE c CURSOR FOR DELETE FROM t; FETCH c", "DECLARE"),
    ("PREPARE p AS DROP TABLE t; EXECUTE p", "PREPARE"),
    ("EXECUTE p(1) junk; SELECT 1", "EXECUTE"),
])
def test_an_unreadable_statement_is_refused_before_the_parser(sql, word):
    from queryhub import ast_safety
    blockers = ast_safety.opaque_blockers(sql, "postgres")
    assert blockers and word in blockers[0], (sql, blockers)
    assert _super(sql).blocked, sql


@pytest.mark.parametrize("sql,word", [
    ("SAVEPOINT a", "SAVEPOINT"),
    ("RELEASE a", "RELEASE"),
    ("ROLLBACK TO SAVEPOINT a", "ROLLBACK"),
    ("DECLARE c CURSOR WITH HOLD FOR SELECT 1", "DECLARE"),
    ("FETCH ALL FROM c", "FETCH"),
    ("SET work_mem = '64MB'; CLOSE c", "CLOSE"),
    ("PREPARE p AS SELECT 1", "PREPARE"),
    ("EXECUTE p", "EXECUTE"),
    ("DEALLOCATE p", "DEALLOCATE"),
])
def test_alone_in_a_request_it_has_nothing_to_work_on(sql, word):
    """Each request gets a new connection, so nothing from an earlier request
    is left for it."""
    assert _super(sql).blockers == [qs._NEEDS_COMPANY_MSG.format(word=word)]


def test_notify_and_listen_may_stand_alone():
    for sql in ("NOTIFY ch", "LISTEN ch", "UNLISTEN ch"):
        assert not _super(sql).blocked, sql


@pytest.mark.parametrize("sql,word", [
    ("SAVEPOINT a; VACUUM t", "SAVEPOINT"),
    ("VACUUM t; DECLARE c CURSOR FOR SELECT 1; FETCH c", "DECLARE"),
    ("LOCK TABLE t; CREATE INDEX CONCURRENTLY i ON t (a)", "LOCK"),
])
def test_a_script_without_a_transaction_refuses_what_needs_one(sql, word):
    """VACUUM makes the script run in autocommit, where PostgreSQL refuses
    these. A cursor WITH HOLD lives past the transaction, so it may stay."""
    assert _super(sql).blockers == [qs._NEEDS_TXN_IN_SCRIPT_MSG.format(word=word)]
    r = _super("DECLARE c CURSOR WITH HOLD FOR SELECT 1; VACUUM t; FETCH ALL c")
    assert not r.blocked, r.blockers


def test_the_wrapper_check_still_reads_rollback_to_as_not_an_end():
    """A script that starts with BEGIN must end with COMMIT or ROLLBACK, not
    with ROLLBACK TO SAVEPOINT."""
    r = _super("BEGIN; SAVEPOINT a; SELECT 1; ROLLBACK TO a")
    assert r.blockers == [qs._TXN_WRAP_END_MSG]


def test_a_setval_in_a_prepare_still_counts_as_a_sequence_write():
    from queryhub import ast_safety
    assert ast_safety.sequence_write_calls(
        "PREPARE p AS SELECT setval('s', 1)") == {"setval"}


# --- 2. SQL Server -----------------------------------------------------------

MSSQL_SCRIPTS = [
    "DBCC CHECKDB WITH NO_INFOMSGS",
    "DBCC SHRINKFILE (N'app_log', 1)",
    "DBCC CHECKIDENT ('dbo.t', RESEED, 0)",
    "DBCC SQLPERF(LOGSPACE)",
    "PRINT 'started'",
    "PRINT N'rows: ' + CAST(@@ROWCOUNT AS varchar(10))",
    "THROW 50000, N'stop here', 1",
    "WAITFOR DELAY '00:00:05'",
    "BULK INSERT dbo.t FROM 'D:\\in\\x.csv' "
    "WITH (FIELDTERMINATOR = ',', FIRSTROW = 2, CODEPAGE = '65001')",
    "DECLARE @x int = 1; SELECT @x AS x",
    "DECLARE @x int; SET @x = 3; SET @x += 2; PRINT @x",
    "DECLARE @t TABLE (a int); INSERT INTO @t VALUES (1); SELECT a FROM @t",
    "DECLARE @id int; DECLARE c CURSOR LOCAL FAST_FORWARD FOR SELECT id FROM dbo.t "
    "ORDER BY id; OPEN c; FETCH NEXT FROM c INTO @id; CLOSE c; DEALLOCATE c",
    "DECLARE c CURSOR FOR SELECT id FROM dbo.t FOR UPDATE OF id; OPEN c; "
    "CLOSE c; DEALLOCATE c",
]


@pytest.mark.parametrize("sql", MSSQL_SCRIPTS)
def test_a_super_admin_runs_them_on_sql_server(sql):
    r = _super(sql, "mssql")
    assert not r.blocked, r.blockers
    assert r.main_tier == "ddl"


@pytest.mark.parametrize("sql", MSSQL_SCRIPTS)
def test_everyone_else_is_still_refused_on_sql_server(sql):
    assert qs.analyze(sql, engine="mssql").blocked


@pytest.mark.parametrize("sql", [
    "BACKUP DATABASE app TO DISK = 'x'",
    "RESTORE DATABASE app FROM DISK = 'x'",
    "SHUTDOWN",
    "SET IMPLICIT_TRANSACTIONS OFF; SELECT 1",
    "SELECT * FROM srv.otherdb.dbo.t",
])
def test_what_stays_refused_on_sql_server(sql):
    assert _super(sql, "mssql").blocked, sql


@pytest.mark.parametrize("sql", [
    "PRINT (SELECT TOP 1 a FROM OPENROWSET('x', 'y', 'z'))",
    "DECLARE @x varchar(10) = (SELECT TOP 1 a FROM OPENQUERY(srv, 'q'))",
    "DECLARE @x int; SET @x = (SELECT TOP 1 a FROM OPENROWSET('x', 'y', 'z'))",
    "DECLARE c CURSOR FOR SELECT a FROM OPENROWSET('x', 'y', 'z'); OPEN c",
    "DECLARE c CURSOR FOR SELECT a FROM srv.otherdb.dbo.t; OPEN c",
])
def test_a_blocked_function_cannot_hide_in_a_t_sql_statement(sql):
    assert _super(sql, "mssql").blocked, sql


@pytest.mark.parametrize("sql,word", [
    ("DBCC CHECKDB (fn())", "DBCC"),
    ("THROW 50000, dbo.msg(), 1", "THROW"),
    ("WAITFOR (RECEIVE * FROM q)", "WAITFOR"),
    ("BULK INSERT otherdb.dbo.t FROM 'x'", "BULK INSERT"),
    ("DECLARE c CURSOR FOR DELETE FROM t; OPEN c", "cursor"),
    ("DECLARE @x int; FETCH NEXT FROM c INTO dbo.fn()", "FETCH"),
    ("OPEN c, d", "OPEN"),
])
def test_an_unreadable_t_sql_statement_is_refused_before_the_parser(sql, word):
    from queryhub import ast_safety
    blockers = ast_safety.opaque_blockers(sql, "mssql")
    assert blockers and word in blockers[0], (sql, blockers)
    assert _super(sql, "mssql").blocked, sql


def test_a_script_with_declare_runs_as_one_batch():
    """A T-SQL variable lives for one batch."""
    r = _super("DECLARE @x int = 1; SELECT @x AS x; PRINT 'done'", "mssql")
    assert [(b.first, b.count, b.one, b.limit) for b in r.mssql_batches] == [
        (0, 3, True, 3)]
    assert not _super("PRINT 'a'; SELECT 1", "mssql").mssql_batches
    assert not _super("SAVEPOINT a; SELECT 1").mssql_batches


def test_the_executor_sends_the_batch_as_written():
    from queryhub import executor
    sql = "DECLARE @x int = 1;\nSELECT @x AS x;  -- note\nPRINT 'done'"
    r = _super(sql, "mssql")
    items, limits = executor._mssql_run_list(r.statements, r)
    assert [i.rewritten for i in items] == [sql]
    assert (items[0].kind, items[0].leading, limits) == ("ddl", "BATCH", [3])
    assert "BATCH" in executor._MSSQL_NO_EXEMPTION


@pytest.mark.parametrize("found,limit,refused", [
    (1, 1, False), (2, 1, True), (3, 3, False), (4, 3, True)])
def test_the_statement_count_limit(monkeypatch, found, limit, refused):
    monkeypatch.setitem(stmt_guard._RESOLVERS, "mssql", lambda cur, sql: found)
    if refused:
        with pytest.raises(stmt_guard.TooManyStatements):
            stmt_guard.check(None, "x", engine="mssql", max_statements=limit)
    else:
        stmt_guard.check(None, "x", engine="mssql", max_statements=limit)
