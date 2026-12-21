"""A super-admin's script in BEGIN ... COMMIT or BEGIN ... ROLLBACK, on every engine."""
import pytest

from queryhub import executor, query_safety


def _super(sql: str) -> query_safety.SafetyReport:
    return query_safety.analyze(sql, engine="postgres", unrestricted=True)


def _user(sql: str) -> query_safety.SafetyReport:
    return query_safety.analyze(sql, engine="postgres", unrestricted=False)


@pytest.mark.parametrize("sql,wrapper,count", [
    ("BEGIN; UPDATE t SET a = 1 WHERE id = 1; DELETE FROM t WHERE id = 2; COMMIT;", "commit", 2),
    ("begin;\nupdate t set a = 1 where id = 1;\ncommit", "commit", 1),
    ("BEGIN WORK; UPDATE t SET a = 1 WHERE id = 1; COMMIT WORK;", "commit", 1),
    ("BEGIN TRANSACTION; UPDATE t SET a = 1 WHERE id = 1; END TRANSACTION;", "commit", 1),
    ("START TRANSACTION; INSERT INTO t VALUES (1); END;", "commit", 1),
    ("BEGIN; UPDATE t SET a = 1 WHERE id = 1; ROLLBACK;", "rollback", 1),
    ("BEGIN; UPDATE t SET a = 1 WHERE id = 1; ABORT;", "rollback", 1),
    ("-- why\nBEGIN; /* step */ UPDATE t SET a = 1 WHERE id = 1; COMMIT;", "commit", 1),
])
def test_wrapper_is_taken_off(sql, wrapper, count):
    rep = _super(sql)
    assert not rep.blocked, rep.blockers
    assert rep.txn_wrapper == wrapper
    assert len(rep.statements) == count
    assert all(s.leading not in ("BEGIN", "START", "COMMIT", "END", "ROLLBACK", "ABORT")
               for s in rep.statements)
    assert rep.main_tier == "rw"


def test_set_local_after_begin_stays_a_prelude():
    rep = _super("BEGIN; SET LOCAL statement_timeout = '5s'; "
                 "UPDATE t SET a = 1 WHERE id = 1; COMMIT;")
    assert not rep.blocked, rep.blockers
    assert [s.kind for s in rep.statements][0] == "set"


def test_rollback_tells_the_super_admin():
    rep = _super("BEGIN; UPDATE t SET a = 1 WHERE id = 1; ROLLBACK;")
    assert any("ROLLBACK" in w for w in rep.warnings)


@pytest.mark.parametrize("sql", [
    "BEGIN; UPDATE t SET a = 1 WHERE id = 1; COMMIT;",
    "BEGIN; UPDATE t SET a = 1 WHERE id = 1; ROLLBACK;",
])
def test_everyone_else_is_still_refused(sql):
    rep = _user(sql)
    assert rep.blocked
    assert rep.txn_wrapper == ""


@pytest.mark.parametrize("sql,needle", [
    ("BEGIN; UPDATE t SET a = 1 WHERE id = 1;", "must end with COMMIT or ROLLBACK"),
    ("BEGIN; COMMIT;", "no statement between BEGIN"),
    ("BEGIN; CREATE INDEX CONCURRENTLY i ON t (a); COMMIT;", "cannot run in a transaction"),
    # COMMIT in the middle is a script of blocks (test_super_admin_txn_segments).
    ("BEGIN; UPDATE t SET a = 1 WHERE id = 1; COMMIT; DELETE FROM t WHERE id = 3; COMMIT;",
     "no open transaction"),
    ("UPDATE t SET a = 1 WHERE id = 1; COMMIT;", "no open transaction"),
])
def test_super_admin_refusals(sql, needle):
    rep = _super(sql)
    assert rep.blocked
    assert any(needle in b for b in rep.blockers), rep.blockers


@pytest.mark.parametrize("sql,wrapper,leading", [
    ("BEGIN TRAN; UPDATE t SET a = 1 WHERE id = 1; COMMIT;", "commit", ["UPDATE"]),
    ("BEGIN TRANSACTION fix1\nUPDATE t SET a = 1 WHERE id = 1;\n"
     "DELETE FROM t WHERE id = 2;\nCOMMIT TRANSACTION fix1", "commit", ["UPDATE", "DELETE"]),
    ("BEGIN TRAN\nUPDATE t SET a = 1 WHERE id = 1\nROLLBACK", "rollback", ["UPDATE"]),
])
def test_sql_server_wrapper_is_taken_off(sql, wrapper, leading):
    rep = query_safety.analyze(sql, engine="mssql", unrestricted=True)
    assert not rep.blocked, rep.blockers
    assert rep.txn_wrapper == wrapper
    assert [s.leading for s in rep.statements] == leading
    assert query_safety.analyze(sql, engine="mssql", unrestricted=False).blocked


@pytest.mark.parametrize("sql,needle", [
    ("BEGIN TRAN; UPDATE t SET a = 1 WHERE id = 1;", "must end with COMMIT or ROLLBACK"),
    ("BEGIN TRAN; COMMIT;", "no statement between BEGIN"),
    ("BEGIN TRAN; UPDATE t SET a = 1 WHERE id = 1; COMMIT; "
     "UPDATE t SET a = 2 WHERE id = 1; COMMIT;", "COMMIT"),
])
def test_sql_server_refusals(sql, needle):
    rep = query_safety.analyze(sql, engine="mssql", unrestricted=True)
    assert rep.blocked
    assert any(needle in b for b in rep.blockers), rep.blockers


@pytest.mark.parametrize("engine", ["clickhouse", "athena"])
def test_engines_without_transactions(engine):
    ok = query_safety.analyze("BEGIN; SELECT 1; COMMIT;", engine=engine,
                              unrestricted=True)
    assert not ok.blocked, ok.blockers
    assert ok.txn_wrapper == ""
    assert any("no transactions" in c for c in ok.confirmations)
    undo = query_safety.analyze("BEGIN; SELECT 1; ROLLBACK;", engine=engine,
                                unrestricted=True)
    assert undo.blocked
    assert any("cannot roll back" in b for b in undo.blockers)


def test_a_wrapped_script_always_runs_in_a_transaction():
    one = [object()]
    assert executor._txn_mode(one, [], True) == "autocommit"
    assert executor._txn_mode(one, [], True, wrapped=True) == "transaction"
    assert executor._txn_mode(one + one, [], True, wrapped=True) == "transaction"
