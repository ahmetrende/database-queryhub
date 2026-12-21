"""Tab sessions with the real executor, in real session workers, against a
real PostgreSQL server.

The operator's case (2026-12-20): a temp table made in one run of an editor
tab is there for a later run of the same tab.

1. Run 1 (DDL tier) makes a temp table. Run 2 (RO tier) reads it. Both
   complete, in one worker process and one server backend.
2. A SET of one run stays for the next run of the tab.
3. Another tab does not see the temp table.
4. A failed run inside the script's own BEGIN leaves no open transaction:
   the next run of the tab completes.

The target is the test server itself, so the test runs only against a control
database on this host.
"""
import os
import secrets
import time

import psycopg
import pytest
from psycopg import sql

from queryhub import config as cfg
from queryhub import db, exec_worker
from queryhub.config import ENV
from queryhub.crypto import encrypt

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.environ.get("QH_RUN_INTEGRATION"),
        reason="set QH_RUN_INTEGRATION=1 (with a reachable control DB) to run"),
    pytest.mark.skipif(
        ENV.bot_db_host not in ("127.0.0.1", "localhost", "::1"),
        reason="makes roles and a target: runs only on a scratch control "
               "database on this host"),
]

_LOGIN = "qh_it_tabs_ddl"
_OWNER = "qh_it_tabs_owner"
_ALIAS = "integration-tab-session"
_ADMIN_ID = "U0ITTABS01"


def _admin():
    dsn = os.environ.get("QH_TARGET_ADMIN_DSN")
    if dsn:
        return psycopg.connect(dsn, autocommit=True, connect_timeout=10)
    conn = psycopg.connect(
        host=ENV.bot_db_host, port=ENV.bot_db_port, dbname=ENV.bot_db_name,
        user=ENV.bot_db_user, password=ENV.bot_db_password, autocommit=True,
        connect_timeout=10, **ENV.bot_db_ssl_kwargs())
    row = conn.execute(
        "SELECT rolsuper FROM pg_roles WHERE rolname = current_user").fetchone()
    if not (row and row[0]):
        conn.close()
        pytest.skip("the control login cannot make roles: set "
                    "QH_TARGET_ADMIN_DSN to a superuser conninfo")
    return conn


def _drop_roles(admin) -> None:
    admin.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                  " WHERE usename = %s", (_LOGIN,))
    deadline = time.monotonic() + 10
    while admin.execute("SELECT count(*) FROM pg_stat_activity WHERE usename = %s",
                        (_LOGIN,)).fetchone()[0]:
        assert time.monotonic() < deadline, "a test session did not end"
        time.sleep(0.1)
    for r in (_LOGIN, _OWNER):
        admin.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(r)))


def _wipe(admin) -> None:
    t = [r["id"] for r in db.fetch_all(
        "SELECT id FROM target_servers WHERE alias = %s", (_ALIAS,))]
    admin.execute("DELETE FROM audit_log WHERE request_id IN "
                  "(SELECT id FROM requests WHERE requester_slack_id = %s)",
                  (_ADMIN_ID,))
    db.execute("DELETE FROM requests WHERE requester_slack_id = %s", (_ADMIN_ID,))
    db.execute("DELETE FROM admins WHERE slack_user_id = %s", (_ADMIN_ID,))
    # A DDL run refreshes the schema catalog of the target.
    for table in ("schema_tables", "schema_functions"):
        admin.execute(sql.SQL("DELETE FROM {} WHERE target_server_id = ANY(%s)")
                      .format(sql.Identifier(table)), (t,))
    db.execute("DELETE FROM target_servers WHERE id = ANY(%s)", (t,))


@pytest.fixture(autouse=True)
def live_config(monkeypatch, tmp_path):
    def get_setting(key, default=None):
        row = db.fetch_one("SELECT value FROM bot_config WHERE key = %s", (key,))
        if row is None:
            if default is None:
                raise KeyError(key)
            return default
        return row["value"]
    monkeypatch.setattr(cfg, "get_setting", get_setting)
    monkeypatch.setattr(cfg, "target_ssl_kwargs",
                        lambda host=None: {"sslmode": "prefer"})
    monkeypatch.setenv("SLACK_BOT_TOKEN", "")
    monkeypatch.setenv("SLACK_APP_TOKEN", "")
    monkeypatch.setenv("QH_RESULTS_DIR", str(tmp_path))
    yield
    exec_worker.close_sessions()


def _set_config(key: str, value: str | None) -> None:
    if value is None:
        db.execute("DELETE FROM bot_config WHERE key = %s", (key,))
    else:
        db.execute("INSERT INTO bot_config (key, value) VALUES (%s, %s) "
                   "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                   (key, value))


@pytest.fixture(scope="module")
def world():
    """A DDL login that can enter an owner role, a target on the test server
    with that role as its super role, and a super-admin (legacy admins row)."""
    admin = _admin()
    keys = ("target_ssl_mode", "tab_session_enabled")
    before = {k: (db.fetch_one("SELECT value FROM bot_config WHERE key = %s", (k,))
                  or {}).get("value") for k in keys}
    _set_config("target_ssl_mode", "prefer")
    _set_config("tab_session_enabled", "on")
    _wipe(admin)
    _drop_roles(admin)
    password = secrets.token_urlsafe(18)
    admin.execute(sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER PASSWORD {}").format(
        sql.Identifier(_LOGIN), sql.Literal(password)))
    admin.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(_OWNER)))
    admin.execute(sql.SQL("GRANT {} TO {} WITH INHERIT FALSE, SET TRUE").format(
        sql.Identifier(_OWNER), sql.Identifier(_LOGIN)))
    admin.execute(sql.SQL("GRANT pg_read_all_stats TO {}").format(sql.Identifier(_LOGIN)))
    where = {"host": admin.info.host, "port": admin.info.port,
             "dbname": admin.info.dbname}
    enc = encrypt(password)
    with db.transaction() as cur:
        cur.execute(
            "INSERT INTO target_servers (alias, host, port, default_database, "
            " secrets_provider, username, password_encrypted, username_rw, "
            " password_rw_encrypted, username_ddl, password_ddl_encrypted, "
            " super_ddl_role, enabled) "
            "VALUES (%s, %s, %s, %s, NULL, %s, %s, %s, %s, %s, %s, %s, TRUE) "
            "RETURNING id",
            (_ALIAS, where["host"], where["port"], where["dbname"],
             _LOGIN, enc, _LOGIN, enc, _LOGIN, enc, _OWNER))
        target_id = cur.fetchone()["id"]
        cur.execute("INSERT INTO admins (slack_user_id, name, enabled) "
                    "VALUES (%s, 'IT Tab Session Admin', TRUE)", (_ADMIN_ID,))
    try:
        yield {"admin": admin, "where": where, "target": target_id}
    finally:
        exec_worker.close_sessions()
        _wipe(admin)
        _drop_roles(admin)
        for k, v in before.items():
            _set_config(k, v)
        admin.close()


def _run(world: dict, query: str, tab: str) -> dict:
    rid = db.insert_returning(
        "INSERT INTO requests (requester_slack_id, requester_name, target_server_id, "
        "  database_name, query, status, session_key) "
        "VALUES (%s, 'IT Tab Session Admin', %s, %s, %s, 'approved', %s) "
        "RETURNING id",
        (_ADMIN_ID, world["target"], world["where"]["dbname"], query, tab))["id"]
    exec_worker.run(db.fetch_one("SELECT * FROM requests WHERE id = %s", (rid,)), None)
    return db.fetch_one(
        "SELECT id, status::text AS st, error_message, executed_tier, run_notes, "
        "       backend_pid FROM requests WHERE id = %s", (rid,))


def _session(row: dict) -> dict | None:
    notes = row["run_notes"] or {}
    return notes.get("session") if isinstance(notes, dict) else None


def test_a_temp_table_of_one_run_is_there_for_the_next_run(world):
    tab = "it-tab-" + secrets.token_hex(6)
    first = _run(world, "CREATE TEMP TABLE it_t AS SELECT 41 AS a", tab)
    assert first["st"] == "completed", first["error_message"]
    assert first["executed_tier"] == "ddl"
    assert _session(first) == {"state": "new"}

    second = _run(world, "SELECT a + 1 AS answer FROM it_t", tab)
    assert second["st"] == "completed", second["error_message"]
    assert second["executed_tier"] == "ro"
    assert _session(second) == {"state": "reused"}
    assert second["backend_pid"] == first["backend_pid"]
    assert exec_worker.session_count(_ADMIN_ID) >= 1


def test_a_set_stays_for_the_next_run(world):
    tab = "it-tab-" + secrets.token_hex(6)
    first = _run(world, "SET work_mem = '7MB'; SELECT 1 AS one", tab)
    assert first["st"] == "completed", first["error_message"]
    row = _run(world, "DO $$ BEGIN IF current_setting('work_mem') <> '7MB' THEN "
                      "RAISE EXCEPTION 'work_mem is %', current_setting('work_mem'); "
                      "END IF; END $$", tab)
    assert row["st"] == "completed", row["error_message"]


def test_another_tab_does_not_see_the_temp_table(world):
    tab_a = "it-tab-" + secrets.token_hex(6)
    tab_b = "it-tab-" + secrets.token_hex(6)
    first = _run(world, "CREATE TEMP TABLE it_only_a AS SELECT 1 AS a", tab_a)
    assert first["st"] == "completed", first["error_message"]
    row = _run(world, "SELECT * FROM it_only_a", tab_b)
    assert row["st"] == "failed"
    assert "it_only_a" in (row["error_message"] or "")


def test_a_failed_run_leaves_no_open_transaction(world):
    tab = "it-tab-" + secrets.token_hex(6)
    first = _run(world, "CREATE TEMP TABLE it_f (a int)", tab)
    assert first["st"] == "completed", first["error_message"]
    bad = _run(world, "BEGIN; INSERT INTO it_f VALUES (1); COMMIT; "
                      "BEGIN; INSERT INTO it_f VALUES (1/0); COMMIT;", tab)
    assert bad["st"] == "failed"
    row = _run(world, "SELECT count(*) AS n FROM it_f", tab)
    assert row["st"] == "completed", row["error_message"]
    assert _session(row) == {"state": "reused"}


def test_a_set_alone_and_a_cursor_with_hold_carry_to_the_next_run(world):
    tab = "it-tab-" + secrets.token_hex(6)
    first = _run(world, "SET work_mem = '9MB'", tab)
    assert first["st"] == "completed", first["error_message"]
    row = _run(world, "DO $$ BEGIN IF current_setting('work_mem') <> '9MB' THEN "
                      "RAISE EXCEPTION 'work_mem is %', current_setting('work_mem'); "
                      "END IF; END $$", tab)
    assert row["st"] == "completed", row["error_message"]
    cur = _run(world, "DECLARE it_c CURSOR WITH HOLD FOR "
                      "SELECT g FROM generate_series(1, 5) AS g", tab)
    assert cur["st"] == "completed", cur["error_message"]
    fetch = _run(world, "FETCH 2 FROM it_c", tab)
    assert fetch["st"] == "completed", fetch["error_message"]
    assert _session(fetch) == {"state": "reused"}
