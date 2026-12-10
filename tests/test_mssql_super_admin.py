"""Super-admin elevation on SQL Server: EXECUTE AS LOGIN and KILL.

SQL Server has no SET ROLE. A super-admin's ddl request enters a disabled
sysadmin login with `EXECUTE AS LOGIN = N'<login>' WITH NO REVERT`, and only a
super-admin may send `KILL <session id>`. These tests use fakes. The live
behaviour is in tests/test_integration_mssql.py.
"""
import types

import pytest

from queryhub import executor, mssql_exec, query_safety

# --- the login name -----------------------------------------------------------


@pytest.mark.parametrize("name", ["queryhub_superadmin", "_x", "A1_b2"])
def test_a_plain_login_name_gives_the_execute_as_statement(name):
    assert (mssql_exec.execute_as_login_sql(name)
            == f"EXECUTE AS LOGIN = N'{name}' WITH NO REVERT")


@pytest.mark.parametrize("name", [
    "", "1abc", "DOMAIN\\user", "a'b", "a]b", "[x]", "a b", "a;b", "a-b",
    "x" * 129,
])
def test_any_other_login_name_is_refused(name):
    with pytest.raises(ValueError):
        mssql_exec.execute_as_login_sql(name)


def test_the_grant_hint_names_both_logins():
    assert (mssql_exec.impersonation_grant_hint("sa_like", "ddl_login")
            == "GRANT IMPERSONATE ON LOGIN::[sa_like] TO [ddl_login]")


def test_pooling_is_turned_off_before_a_connect():
    fake = types.SimpleNamespace(pooling=True)
    mssql_exec._pooling_off(fake)
    assert fake.pooling is False
    mssql_exec._pooling_off(fake)                  # a second call is harmless
    assert fake.pooling is False


# --- KILL classification ------------------------------------------------------


@pytest.mark.parametrize("sql, spid", [
    ("KILL 53", 53), ("kill 53;", 53), ("  KILL   7 ; ", 7),
    ("-- end the stuck session\nKILL 120;", 120), ("KILL 32767", 32767),
])
def test_the_kill_form_is_read(sql, spid):
    assert query_safety.mssql_kill_spid(sql) == spid


@pytest.mark.parametrize("sql", [
    "KILL", "KILL 0", "KILL 32768", "KILL -5", "KILL @spid",
    "KILL 53 WITH STATUSONLY", "KILL 'D5499C66-E398-45CA-BF7E-DC9C194B48CF'",
    "KILL STATS JOB 5", "KILL QUERY NOTIFICATION SUBSCRIPTION ALL",
    "KILL 53; SELECT 1", "KILL 5 3",
])
def test_other_kill_forms_are_not_read(sql):
    assert query_safety.mssql_kill_spid(sql) is None


def test_a_super_admin_kill_asks_first_and_runs_at_the_ddl_tier():
    rep = query_safety.analyze("KILL 53;", engine="mssql", unrestricted=True)
    assert not rep.blocked, rep.blockers
    assert rep.main_tier == "ddl"
    assert rep.needs_confirmation
    assert any("KILL 53" in c for c in rep.confirmations)
    assert [s.leading for s in rep.statements] == ["KILL"]


@pytest.mark.parametrize("sql", ["KILL 53", "KILL 53;"])
def test_kill_stays_refused_for_everyone_else(sql):
    rep = query_safety.analyze(sql, engine="mssql")
    assert rep.blocked
    assert rep.blockers == ["KILL is not allowed."]


@pytest.mark.parametrize("sql", [
    "KILL 53 WITH STATUSONLY", "KILL 'D5499C66-E398-45CA-BF7E-DC9C194B48CF'",
    "KILL STATS JOB 5", "KILL QUERY NOTIFICATION SUBSCRIPTION ALL",
])
def test_a_super_admin_gets_only_the_exact_form(sql):
    rep = query_safety.analyze(sql, engine="mssql", unrestricted=True)
    assert rep.blocked
    assert "KILL <session id>" in rep.blockers[0]


@pytest.mark.parametrize("sql", ["SELECT 1; KILL 53;", "KILL 53; KILL 54;"])
def test_a_super_admin_kill_must_be_alone(sql):
    rep = query_safety.analyze(sql, engine="mssql", unrestricted=True)
    assert rep.blocked


def test_kill_is_not_a_super_admin_word_on_postgres():
    assert query_safety.analyze("KILL 53", engine="postgres",
                                unrestricted=True).blocked


@pytest.mark.parametrize("sql", [
    "EXECUTE AS LOGIN = 'sa'", "EXEC AS USER = 'dbo'", "REVERT",
])
def test_user_sql_still_cannot_change_its_own_context(sql):
    assert query_safety.analyze(sql, engine="mssql", unrestricted=True).blocked
    assert query_safety.analyze(sql, engine="mssql").blocked


# --- the executor -------------------------------------------------------------


class _Cur:
    def __init__(self, log, spid=60, fail_on=None):
        self._log, self._spid, self._fail_on = log, spid, fail_on
        self._row = None

    def execute(self, sql, *args):
        self._log.append(sql)
        if self._fail_on and sql.startswith(self._fail_on):
            raise RuntimeError("Cannot execute as the server principal because "
                               "the principal does not exist")
        self._row = (self._spid,) if sql == "SELECT @@SPID" else None
        return self

    def fetchone(self):
        return self._row

    def cancel(self):
        pass


class _Conn:
    def __init__(self, spid=60, fail_on=None):
        self.sql, self.calls = [], []
        self.autocommit = False
        self.autocommit_at_first_sql = None
        self._spid, self._fail_on = spid, fail_on

    def cursor(self):
        if self.autocommit_at_first_sql is None:
            self.autocommit_at_first_sql = self.autocommit
        return _Cur(self.sql, self._spid, self._fail_on)

    def commit(self):
        self.calls.append("commit")

    def rollback(self):
        self.calls.append("rollback")

    def close(self):
        self.calls.append("close")


class _Result:
    csv_path = None
    has_result_set = False
    rowcount = 1


TARGET = type("T", (), {"id": 5, "alias": "legacy-sql", "engine": "mssql",
                        "host": "listener.example.test", "port": 1433})()
REQUEST = {"id": 78, "database_name": "app", "wants_result": False,
           "requester_slack_id": "U0EXAMPLE001", "query": "x"}


@pytest.fixture
def env(monkeypatch):
    state = {"conn": _Conn(), "finalized": None, "failed": None, "ran": []}

    def fake_main(cur, s, i, *a, **k):
        state["ran"].append(s.rewritten)
        return _Result()

    monkeypatch.setattr(mssql_exec, "connect", lambda *a, **k: state["conn"])
    monkeypatch.setattr(mssql_exec, "describe_columns", lambda *a: None)
    monkeypatch.setattr(mssql_exec, "resolve_ro_endpoint", lambda *a, **k: None)
    monkeypatch.setattr(mssql_exec, "open_transactions", lambda cur: 1)
    monkeypatch.setattr(executor, "_execute_main_statement", fake_main)
    monkeypatch.setattr(executor, "_more_mssql_results", lambda *a, **k: [])
    monkeypatch.setattr(executor.sql_audit_comment, "for_request", lambda r: "")
    monkeypatch.setattr(executor, "_finalize",
                        lambda c, r, results, *a, **k:
                        state.__setitem__("finalized", results))
    monkeypatch.setattr(executor, "_fail",
                        lambda c, r, msg, **k: state.__setitem__("failed", msg))
    return state


def _run(sql, mode="ddl", super_login=None, unrestricted=True):
    rep = query_safety.analyze(sql, engine="mssql", unrestricted=unrestricted)
    assert not rep.blocked, rep.blockers
    executor._run_mssql(None, dict(REQUEST), TARGET, mode, rep, "ddl_login",
                        "p", 30, 100, 10 ** 6, super_login=super_login)


def test_the_super_path_enters_the_login_before_the_user_sql(env):
    _run("CREATE TABLE dbo.t (id int)", super_login="queryhub_superadmin")
    assert env["conn"].sql[0] == ("EXECUTE AS LOGIN = N'queryhub_superadmin' "
                                  "WITH NO REVERT")
    assert env["ran"] == ["CREATE TABLE dbo.t (id int)"]
    assert env["conn"].calls == ["commit", "close"]


def test_without_the_super_path_there_is_no_execute_as(env):
    _run("CREATE TABLE dbo.t (id int)", unrestricted=False)
    assert not any("EXECUTE AS" in s for s in env["conn"].sql)
    assert env["ran"] == ["CREATE TABLE dbo.t (id int)"]


def test_a_failed_execute_as_fails_the_request_and_names_the_grant(env):
    env["conn"] = _Conn(fail_on="EXECUTE AS")
    _run("CREATE TABLE dbo.t (id int)", super_login="queryhub_superadmin")
    assert env["ran"] == []
    assert env["finalized"] is None
    assert ("GRANT IMPERSONATE ON LOGIN::[queryhub_superadmin] TO "
            "[ddl_login]") in env["failed"]
    assert env["conn"].calls == ["close"]


def test_a_bad_login_name_fails_before_the_connect(env, monkeypatch):
    def no_connect(*a, **k):
        raise AssertionError("connected")
    monkeypatch.setattr(mssql_exec, "connect", no_connect)
    _run("CREATE TABLE dbo.t (id int)", super_login="bad'name")
    assert "super_ddl_role" in env["failed"]


def test_kill_runs_in_autocommit_after_execute_as(env):
    _run("KILL 53;", super_login="queryhub_superadmin")
    conn = env["conn"]
    assert conn.autocommit is True
    assert conn.autocommit_at_first_sql is True
    assert conn.sql == [
        "EXECUTE AS LOGIN = N'queryhub_superadmin' WITH NO REVERT",
        "SELECT @@SPID", "KILL 53"]
    assert env["ran"] == []                         # not the shared runner
    assert "commit" not in conn.calls
    (result,) = env["finalized"]
    assert result.leading == "KILL"


def test_kill_of_the_own_session_is_refused(env):
    env["conn"] = _Conn(spid=53)
    with pytest.raises(executor.MssqlKillRefused):
        _run("KILL 53", super_login="queryhub_superadmin")
    assert "KILL 53" not in env["conn"].sql


def test_a_write_still_runs_in_a_transaction(env):
    _run("CREATE TABLE dbo.t (id int)", super_login="queryhub_superadmin")
    assert env["conn"].autocommit is False
