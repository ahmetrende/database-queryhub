"""T-SQL control flow, GO batches and session commands that a super-admin runs
on SQL Server, as in SSMS.

Operator request, 2026-12-20 ("her sey"): IF / ELSE, WHILE, BEGIN ... END,
TRY ... CATCH, GO and GO <n>, SET options, SAVE TRANSACTION with ROLLBACK
TRANSACTION <savepoint>, USE, RECONFIGURE, RAISERROR, sp_configure and the
other system procedures. Still refused: SET IMPLICIT_TRANSACTIONS, a plain
ROLLBACK or COMMIT, linked servers, dynamic SQL procedures and the
sp_configure options that let the server run code. The tests come in pairs.
"""
import pytest

from queryhub import query_safety as qs


def _super(sql):
    return qs.analyze(sql, engine="mssql", unrestricted=True)


SCRIPTS = [
    "DECLARE @i int = 0;\nWHILE @i < 3\nBEGIN\n  SET @i += 1;\n  IF @i = 2 BREAK;\nEND\n"
    "SELECT @i AS i",
    "IF EXISTS (SELECT 1 FROM dbo.t WHERE id = 1) PRINT 'yes' ELSE PRINT 'no'",
    "IF OBJECT_ID('dbo.t') IS NOT NULL\nBEGIN\n  DROP TABLE dbo.t;\nEND",
    "BEGIN TRY\n  UPDATE dbo.t SET a = 1 WHERE id = 2;\nEND TRY\nBEGIN CATCH\n"
    "  PRINT ERROR_MESSAGE();\n  THROW;\nEND CATCH",
    "IF OBJECT_ID('dbo.t') IS NOT NULL DROP TABLE dbo.t;\nGO\nCREATE TABLE dbo.t (id int);\nGO",
    "INSERT INTO dbo.t (id) VALUES (1)\nGO 3",
    "SET NOCOUNT ON; SET XACT_ABORT ON; SET IDENTITY_INSERT dbo.t ON; "
    "INSERT INTO dbo.t (id) VALUES (5); SET IDENTITY_INSERT dbo.t OFF",
    "SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED; SELECT 1",
    "SET LOCK_TIMEOUT 5000; SET DATEFORMAT dmy; SET LANGUAGE 'us_english'; SELECT 1",
    "SAVE TRAN s1; UPDATE dbo.t SET a = 1 WHERE id = 2; ROLLBACK TRAN s1",
    "USE master; SELECT name FROM sys.databases",
    "SELECT * FROM otherdb.dbo.t",
    "EXEC otherdb.dbo.p",
    "EXEC sp_configure 'show advanced options', 1; RECONFIGURE",
    "RECONFIGURE WITH OVERRIDE",
    "EXEC sp_who2",
    "EXEC sys.sp_rename 'dbo.t.a', 'b', 'COLUMN'",
    "RAISERROR('step %d', 10, 1, 5) WITH NOWAIT",
]


@pytest.mark.parametrize("sql", SCRIPTS)
def test_a_super_admin_runs_them(sql):
    r = _super(sql)
    assert not r.blocked, r.blockers


@pytest.mark.parametrize("sql", SCRIPTS)
def test_everyone_else_is_still_refused(sql):
    assert qs.analyze(sql, engine="mssql").blocked


@pytest.mark.parametrize("sql,reason", [
    ("SET IMPLICIT_TRANSACTIONS OFF; SELECT 1", "IMPLICIT_TRANSACTIONS"),
    ("UPDATE dbo.t SET a = 1 WHERE id = 2; ROLLBACK TRAN other", "ROLLBACK"),
    ("UPDATE dbo.t SET a = 1 WHERE id = 2; ROLLBACK", "ROLLBACK"),
    ("WHILE 1 = 1 BEGIN TRAN; COMMIT", ""),
    ("SELECT * FROM srv.otherdb.dbo.t", "linked server"),
    ("EXEC srv.otherdb.dbo.p", "linked server"),
    ("EXEC otherdb..p", "empty part"),
    ("EXEC sp_MSforeachtable 'DELETE FROM ?'", "nobody reviewed"),
    ("EXEC sp_addlinkedserver 'x'", "linked server"),
    ("EXEC sp_configure 'xp_cmdshell', 1; RECONFIGURE", "xp_cmdshell"),
    ("EXEC sp_configure 'Ad Hoc  Distributed Queries', 1", "Ad Hoc"),
    ("EXEC sp_configure N'clr enabled', 1", "clr enabled"),
    ("SELECT 1\nGO 5000", "at most 1000"),
    ("BACKUP DATABASE app TO DISK = 'x'", "BACKUP"),
    ("SHUTDOWN", "SHUTDOWN"),
])
def test_what_stays_refused(sql, reason):
    r = _super(sql)
    assert r.blocked, sql
    assert any(reason in b for b in r.blockers), r.blockers


@pytest.mark.parametrize("sql", [
    "IF 1 = 1 BEGIN SELECT 1 FROM OPENROWSET('a', 'b', 'c') END",
    "WHILE EXISTS (SELECT 1 FROM OPENQUERY(srv, 'q')) BREAK",
    "IF 1 = 1 EXEC xp_cmdshell 'dir'",
    "BEGIN TRY EXEC ('DROP TABLE t') END TRY BEGIN CATCH PRINT 1 END CATCH",
    "SET LANGUAGE (SELECT 1)",
    "RAISERROR((SELECT TOP 1 a FROM OPENROWSET('a', 'b', 'c')), 10, 1)",
    "SELECT 1\nGO\nEXEC xp_cmdshell 'dir'",
])
def test_nothing_can_hide_in_a_block_or_a_batch(sql):
    assert _super(sql).blocked, sql


def test_each_statement_of_a_block_is_checked_as_its_own_part():
    r = _super("IF EXISTS (SELECT 1 FROM dbo.t) BEGIN UPDATE dbo.t SET a = 1 "
               "WHERE id = 1; DELETE FROM dbo.t WHERE id = 2; END ELSE PRINT 'n'")
    assert [s.raw for s in r.statements] == [
        "SELECT 1 WHERE EXISTS (SELECT 1 FROM dbo.t)",
        "UPDATE dbo.t SET a = 1 WHERE id = 1",
        "DELETE FROM dbo.t WHERE id = 2",
        "PRINT 'n'"]
    assert r.main_tier == "ddl"
    # IF, BEGIN, END and ELSE may each count as a statement on the server.
    assert [(b.count, b.one, b.limit) for b in r.mssql_batches] == [(4, True, 8)]


def test_a_case_expression_and_drop_if_exists_are_not_control_flow():
    r = _super("SELECT CASE WHEN 1 = 1 THEN 'a' ELSE 'b' END AS x; "
               "DROP TABLE IF EXISTS dbo.t")
    assert not r.blocked, r.blockers
    assert not r.mssql_batches
    assert [s.leading for s in r.statements] == ["SELECT", "DROP"]


def test_a_module_body_is_not_split():
    sql = "CREATE PROCEDURE dbo.p AS BEGIN SET NOCOUNT ON; IF 1 = 1 SELECT 1; END"
    r = _super(sql)
    assert not r.blocked, r.blockers
    assert [s.leading for s in r.statements] == ["CREATE"]


def test_go_splits_batches_and_repeats_one():
    r = _super("SELECT 1 AS a;\nGO\n-- GO in a comment\nSELECT 'GO' AS b\nGO 2\n")
    assert [(b.first, b.count, b.one, b.repeat) for b in r.mssql_batches] == [
        (0, 1, False, 1), (1, 1, False, 2)]
    assert [s.raw for s in r.statements] == [
        "SELECT 1 AS a", "-- GO in a comment\nSELECT 'GO' AS b"]


def test_a_go_alone_is_not_a_batch_of_its_own():
    r = _super("SELECT 1\nGO")
    assert not r.blocked and not r.mssql_batches
    assert [s.raw for s in r.statements] == ["SELECT 1"]


@pytest.mark.parametrize("sql,autocommit,asks", [
    ("RECONFIGURE", True, False),
    ("CREATE DATABASE qa_new", True, False),
    ("ALTER DATABASE app SET RECOVERY SIMPLE; SELECT 1", True, True),
    ("DBCC SHRINKFILE (1, 1)", True, False),
    ("SELECT 1; DROP DATABASE qa_new", True, True),
    ("SELECT 1", False, False),
])
def test_statements_that_cannot_run_in_a_transaction_run_in_autocommit(
        sql, autocommit, asks):
    r = _super(sql)
    assert not r.blocked, r.blockers
    assert r.mssql_autocommit is autocommit
    assert (qs._MSSQL_AUTOCOMMIT_COST in r.confirmations) is asks


@pytest.mark.parametrize("sql,msg", [
    ("BEGIN TRAN; RECONFIGURE; COMMIT", qs._MSSQL_AUTOCOMMIT_WRAP_MSG),
    ("SAVE TRAN s; CREATE DATABASE qa_new", qs._MSSQL_AUTOCOMMIT_SAVE_MSG),
])
def test_autocommit_refuses_what_needs_a_transaction(sql, msg):
    assert _super(sql).blockers == [msg]


def test_the_executor_runs_whole_batches_and_repeats():
    from queryhub import executor
    sql = ("DECLARE @i int = 0; WHILE @i < 2 BEGIN SET @i += 1; END\nGO\n"
           "SELECT 1 AS a; SELECT 2 AS b\nGO 2")
    r = _super(sql)
    items, limits = executor._mssql_run_list(r.statements, r)
    assert [i.leading for i in items] == ["BATCH", "SELECT", "SELECT", "SELECT", "SELECT"]
    assert items[0].rewritten == "DECLARE @i int = 0; WHILE @i < 2 BEGIN SET @i += 1; END"
    assert limits == [6, 1, 1, 1, 1]
