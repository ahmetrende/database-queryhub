"""ClickHouse super-admin: writes and access management for a super-admin only.

A ClickHouse target stays read-only for everybody else. A super-admin may run
the statements in `engines._CLICKHOUSE_SUPER_LEADING`. They run at the DDL
tier, and the executor enters the role in `super_ddl_role` with SET ROLE.
Some refusals stay for everyone: a password in the SQL text, a change to the
server's query log, SET and USE, and table functions that read outside the
server.
"""
from types import SimpleNamespace

import pytest

from queryhub import ast_safety, clickhouse_exec, engines, executor
from queryhub import config as cfg
from queryhub import query_safety as qs

HASH = "a" * 64


@pytest.fixture(autouse=True)
def _ast_on(monkeypatch):
    real = cfg.get_setting

    def fake(key, default=None):
        if key == "ast_safety_enabled":
            return "on"
        if key.endswith("_blocked_functions"):
            return default
        return real(key, default)
    monkeypatch.setattr(cfg, "get_setting", fake)
    monkeypatch.setattr(qs, "_load_set_allowed", lambda: {})


def analyze(sql, super_admin=True):
    return qs.analyze(sql, engine="clickhouse", unrestricted=super_admin)


# --- classification ------------------------------------------------------------

NEW_DATABASE_SCRIPT = [
    "CREATE DATABASE IF NOT EXISTS pnl2",
    f"CREATE USER IF NOT EXISTS pnl2_appuser IDENTIFIED WITH sha256_hash "
    f"BY '{HASH}' SALT 's1'",
    "GRANT SELECT, INSERT ON pnl2.* TO pnl2_appuser",
    "CREATE TABLE IF NOT EXISTS pnl2.movements (id UInt64, ts DateTime64(3)) "
    "ENGINE = ReplacingMergeTree(ts) ORDER BY id SETTINGS index_granularity = 8192",
    "CREATE VIEW IF NOT EXISTS pnl2.movements_v AS "
    "SELECT id, max(ts) AS ts FROM pnl2.movements GROUP BY id",
]


@pytest.mark.parametrize("sql", NEW_DATABASE_SCRIPT + [
    "INSERT INTO pnl2.movements VALUES (1, now64(3))",
    "ALTER TABLE pnl2.movements DELETE WHERE id = 1",
    "ALTER USER pnl2_appuser DEFAULT ROLE NONE",
    "CREATE ROLE IF NOT EXISTS r1",
    "REVOKE INSERT ON pnl2.* FROM pnl2_appuser",
    "OPTIMIZE TABLE pnl2.movements FINAL",
    "SYSTEM SYNC REPLICA pnl2.movements",
    "KILL QUERY WHERE query_id = 'x' SYNC",
    "EXISTS TABLE pnl2.movements",
    "CHECK TABLE pnl2.movements",
    "UNDROP TABLE pnl2.movements",
    "SHOW GRANTS FOR pnl2_appuser",
])
def test_a_super_admin_runs_writes_and_access_management_at_ddl(sql):
    rep = analyze(sql)
    assert rep.blockers == []
    assert rep.main_tier == "ddl"


def test_the_whole_new_database_script_is_one_ddl_request():
    rep = analyze(";\n".join(NEW_DATABASE_SCRIPT))
    assert rep.blockers == []
    assert rep.main_tier == "ddl"
    assert len(rep.statements) == len(NEW_DATABASE_SCRIPT)


@pytest.mark.parametrize("sql", NEW_DATABASE_SCRIPT[:3] + [
    "INSERT INTO t VALUES (1)", "SYSTEM FLUSH LOGS", "KILL QUERY WHERE 1"])
def test_everybody_else_still_gets_only_reads(sql):
    rep = analyze(sql, super_admin=False)
    assert rep.blockers and "read-only" in rep.blockers[0]


def test_a_read_stays_ro_for_a_super_admin():
    assert analyze("SELECT count() FROM pnl2.movements").main_tier == "ro"


def test_drop_and_truncate_ask_first():
    for sql in ("DROP TABLE pnl2.movements", "TRUNCATE TABLE pnl2.movements",
                "DROP DATABASE IF EXISTS pnl2"):
        rep = analyze(sql)
        assert rep.blockers == [] and rep.confirmations, sql


def test_a_settings_clause_is_allowed_only_for_a_super_admin():
    sql = "SELECT count() FROM t SETTINGS max_threads = 2"
    assert analyze(sql).blockers == []
    assert analyze(sql, super_admin=False).blockers


# --- what stays refused for everybody ---------------------------------------------

@pytest.mark.parametrize("sql", [
    "CREATE USER u IDENTIFIED BY 'plain'",
    "CREATE USER u IDENTIFIED WITH sha256_password BY 'plain'",
    "ALTER USER u IDENTIFIED WITH plaintext_password BY 'plain'",
    "CREATE USER u IDENTIFIED WITH bcrypt_password BY 'plain'",
])
def test_a_password_in_the_text_is_refused(sql):
    for who in (True, False):
        rep = analyze(sql, super_admin=who)
        assert rep.blockers and "password in the SQL text" in rep.blockers[0]


@pytest.mark.parametrize("sql", [
    "ALTER USER u SETTINGS log_queries = 0",
    "CREATE SETTINGS PROFILE p SETTINGS log_queries = 0 TO u",
    "SELECT 1 SETTINGS log_queries = 0",
    "TRUNCATE TABLE system.query_log",
    "DROP TABLE IF EXISTS system.session_log",
    "ALTER TABLE system.query_log DELETE WHERE 1",
    "RENAME TABLE system.query_log TO system.x",
])
def test_the_server_query_log_cannot_be_turned_off_or_deleted(sql):
    rep = analyze(sql)
    assert rep.blockers and "super-admins included" in rep.blockers[0]


@pytest.mark.parametrize("sql", [
    "SELECT 1; CREATE USER u IDENTIFIED BY 'plain'",
    "SELECT 1; ALTER USER u SETTINGS log_queries = 0",
    "SELECT 1; TRUNCATE TABLE system.query_log",
])
def test_every_statement_is_checked_not_only_the_first(sql):
    assert analyze(sql).blockers


def test_a_password_word_in_a_comment_or_a_literal_is_not_refused():
    sql = ("-- IDENTIFIED BY 'x' is not allowed\n"
           "SELECT 'IDENTIFIED BY x' AS note")
    assert analyze(sql).blockers == []


def test_the_exact_password_form_set_is_fixed():
    assert "IDENTIFIED WITH sha256_hash BY" not in [
        m.group(0) for m in [qs._CH_PLAIN_PASSWORD_RE.search(
            f"CREATE USER u IDENTIFIED WITH sha256_hash BY '{HASH}'")] if m]
    assert analyze("CREATE USER u IDENTIFIED WITH no_password").blockers == []


def test_reading_the_query_log_is_still_fine():
    assert analyze("SELECT query FROM system.query_log LIMIT 1").blockers == []


@pytest.mark.parametrize("sql", ["SET ROLE NONE", "SET max_threads = 1", "USE pnl2",
                                 "BACKUP DATABASE pnl2 TO Disk('b', 'x')"])
def test_session_and_backup_statements_stay_refused(sql):
    assert analyze(sql).blockers


@pytest.mark.parametrize("sql", [
    "CREATE TABLE t2 ENGINE = Memory AS SELECT * FROM remote('h', db.t)",
    "SELECT * FROM mysql('h:3306', 'db', 't', 'u', 'p')",
    "SELECT * FROM file('x.csv')",
    "KILL QUERY WHERE query_id IN (SELECT q FROM remote('h', db.t))",
])
def test_another_server_and_server_files_stay_refused(sql):
    """Object storage, URLs and dictionaries open for a super-admin on
    2026-12-19 (tests/test_clickhouse_super_admin_functions.py). Another
    database server and the server's files stay refused."""
    assert analyze(sql).blockers


def test_the_ast_pass_does_not_drop_a_statement_after_a_kill():
    sql = "KILL QUERY WHERE query_id = 'x'; SELECT * FROM remote('h', db.t)"
    assert ast_safety.check(sql, engine="clickhouse", unrestricted=True)


def test_the_engine_flags():
    spec = engines.spec("clickhouse")
    assert spec.read_only and spec.super_admin_writes
    assert "SET" not in spec.super_admin_leading
    assert "USE" not in spec.super_admin_leading
    assert not engines.spec("postgres").super_admin_writes


# --- the cursor enters the role --------------------------------------------------

class FakeClient:
    def __init__(self):
        self.calls = []

    def execute(self, sql, *a, **k):
        self.calls.append(("execute", sql))
        return []

    def execute_iter(self, sql, params=None, with_column_types=False, query_id=None,
                     settings=None):
        self.calls.append(("execute_iter", sql))

        def gen():
            return
            yield
        return gen()

    def disconnect(self):
        pass


def _cursor(monkeypatch, fake, **kw):
    monkeypatch.setattr(clickhouse_exec, "client", lambda *a, **k: fake)
    return clickhouse_exec.ClickHouseCursor("h", 9440, "pnl2", "u", "p", **kw)


def test_the_cursor_sets_the_role_before_each_statement(monkeypatch):
    fake = FakeClient()
    cur = _cursor(monkeypatch, fake, role="queryhub_superadmin")
    cur.execute("CREATE DATABASE pnl2")
    assert cur.description is None
    cur.execute("GRANT SELECT ON pnl2.* TO r1")
    cur.close()
    assert fake.calls == [
        ("execute", "SET ROLE `queryhub_superadmin`"),
        ("execute_iter", "CREATE DATABASE pnl2"),
        ("execute", "SET ROLE `queryhub_superadmin`"),
        ("execute_iter", "GRANT SELECT ON pnl2.* TO r1"),
    ]


def test_the_cursor_sends_no_set_role_without_a_role(monkeypatch):
    fake = FakeClient()
    cur = _cursor(monkeypatch, fake)
    cur.execute("SELECT 1")
    cur.close()
    assert fake.calls == [("execute_iter", "SELECT 1")]


@pytest.mark.parametrize("role", ["a`; DROP", "x y", "", "1abc", "r" * 64])
def test_a_role_name_that_is_not_a_plain_identifier_is_refused(monkeypatch, role):
    with pytest.raises(ValueError):
        _cursor(monkeypatch, FakeClient(), role=role)


def test_the_executor_hands_the_role_to_the_cursor(monkeypatch):
    seen = {}

    class Cursor:
        def __init__(self, *a, **kw):
            seen.update(kw)

        def close(self):
            pass

    monkeypatch.setattr(clickhouse_exec, "ClickHouseCursor", Cursor)
    monkeypatch.setattr(executor, "_execute_main_statement",
                        lambda *a, **k: SimpleNamespace(csv_path=None))
    monkeypatch.setattr(executor, "_finalize", lambda *a, **k: None)
    request = {"id": 1, "database_name": "pnl2", "wants_result": False,
               "requester_slack_id": "U1", "result_format": "csv"}
    report = SimpleNamespace(statements=[SimpleNamespace(kind="ddl", rewritten="x")])
    target = SimpleNamespace(id=9, host="h", port=9440, engine="clickhouse",
                             alias="ch")
    monkeypatch.setattr(executor.sql_audit_comment, "for_request", lambda r: "")
    executor._run_clickhouse(None, request, target, report, "queryhub_ddl", "p",
                             30, 10, 10, role="queryhub_superadmin")
    assert seen["role"] == "queryhub_superadmin"
