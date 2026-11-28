"""The real executor in a worker process, against a real PostgreSQL server.

tests/test_exec_worker.py checks the parent side with a tiny child script.
This test starts `python -m queryhub.exec_worker` as production does:

1. A plain SELECT runs in the worker and completes. The worker exits 0, and
   the parent writes nothing.
2. A `pg_sleep` that is longer than the job budget: the parent kills the
   worker, stops the backend and fails the row with the budget note. The
   target has no query of the test left.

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
        reason="enables a target and runs pg_sleep on it: runs only on a "
               "scratch control database on this host"),
]

_LOGIN = "qh_it_worker_ro"
_ALIAS = "integration-exec-worker"
_REQUESTER = "U0ITWORK01"
_SLEEP = 8          # below the pg_sleep limit of ast_safety (10 s)
_BUDGET = 3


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


def _sessions(admin) -> int:
    return admin.execute("SELECT count(*) FROM pg_stat_activity WHERE usename = %s",
                         (_LOGIN,)).fetchone()[0]


def _drop_login(admin) -> None:
    admin.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                  " WHERE usename = %s", (_LOGIN,))
    deadline = time.monotonic() + 10
    while _sessions(admin):
        assert time.monotonic() < deadline, "a test session did not end"
        time.sleep(0.1)
    admin.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(_LOGIN)))


def _wipe(admin) -> None:
    """Delete every row of this person and this target, in both access models."""
    t = [r["id"] for r in db.fetch_all(
        "SELECT id FROM target_servers WHERE alias = %s", (_ALIAS,))]
    # The split runtime login may only add to audit_log.
    admin.execute("DELETE FROM audit_log WHERE request_id IN "
                  "(SELECT id FROM requests WHERE requester_slack_id = %s)",
                  (_REQUESTER,))
    db.execute("DELETE FROM requests WHERE requester_slack_id = %s", (_REQUESTER,))
    db.execute("DELETE FROM user_target_grants WHERE slack_user_id = %s", (_REQUESTER,))
    db.execute("DELETE FROM requesters WHERE slack_user_id = %s", (_REQUESTER,))
    p = [r["principal_id"] for r in db.fetch_all(
        "SELECT principal_id FROM principal_identity "
        " WHERE provider = 'slack' AND external_id = %s", (_REQUESTER,))]
    db.execute("DELETE FROM access_grant WHERE principal_id = ANY(%s) "
               "   OR target_id = ANY(%s)", (p, t))
    db.execute("DELETE FROM role_assignment WHERE principal_id = ANY(%s)", (p,))
    db.execute("DELETE FROM principal_setting WHERE principal_id = ANY(%s)", (p,))
    db.execute("DELETE FROM team_member WHERE principal_id = ANY(%s)", (p,))
    db.execute("DELETE FROM principal_identity WHERE principal_id = ANY(%s)", (p,))
    db.execute("DELETE FROM principal WHERE id = ANY(%s)", (p,))
    db.execute("DELETE FROM target_servers WHERE id = ANY(%s)", (t,))


def _set_config(key: str, value: str | None) -> None:
    if value is None:
        db.execute("DELETE FROM bot_config WHERE key = %s", (key,))
    else:
        db.execute("INSERT INTO bot_config (key, value) VALUES (%s, %s) "
                   "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                   (key, value))


@pytest.fixture(autouse=True)
def live_config(monkeypatch, tmp_path):
    """bot_config as production reads it, in the parent. The worker reads the
    database anyway. No Slack in the worker, results in a scratch dir."""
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


@pytest.fixture(scope="module")
def world():
    """One RO login, one enabled target on the test server, one requester with
    an RO grant on it. The access model is the production one. The worker
    connects to the local server without TLS."""
    admin = _admin()
    keys = ("access_model_v2", "target_ssl_mode")
    before = {k: (db.fetch_one("SELECT value FROM bot_config WHERE key = %s", (k,))
                  or {}).get("value") for k in keys}
    _set_config("access_model_v2", "on")
    _set_config("target_ssl_mode", "prefer")
    _wipe(admin)
    _drop_login(admin)
    password = secrets.token_urlsafe(18)
    admin.execute(sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER PASSWORD {}").format(
        sql.Identifier(_LOGIN), sql.Literal(password)))
    admin.execute(sql.SQL("GRANT pg_read_all_stats TO {}").format(sql.Identifier(_LOGIN)))
    where = {"host": admin.info.host, "port": admin.info.port,
             "dbname": admin.info.dbname}
    with db.transaction() as cur:
        cur.execute(
            "INSERT INTO target_servers (alias, host, port, default_database, "
            " secrets_provider, username, password_encrypted, enabled) "
            "VALUES (%s, %s, %s, %s, NULL, %s, %s, TRUE) RETURNING id",
            (_ALIAS, where["host"], where["port"], where["dbname"],
             _LOGIN, encrypt(password)))
        target_id = cur.fetchone()["id"]
        cur.execute("INSERT INTO requesters (slack_user_id, name, enabled) "
                    "VALUES (%s, 'IT Worker Requester', TRUE)", (_REQUESTER,))
        cur.execute("INSERT INTO user_target_grants (slack_user_id, target_server_id, mode) "
                    "VALUES (%s, %s, 'ro')", (_REQUESTER, target_id))
    try:
        yield {"admin": admin, "where": where, "target": target_id}
    finally:
        _wipe(admin)
        _drop_login(admin)
        for k, v in before.items():
            _set_config(k, v)
        admin.close()


def _approved_request(world: dict, query: str) -> dict:
    rid = db.insert_returning(
        "INSERT INTO requests (requester_slack_id, requester_name, target_server_id, "
        "  database_name, query, status) "
        "VALUES (%s, 'IT Worker Requester', %s, %s, %s, 'approved') RETURNING id",
        (_REQUESTER, world["target"], world["where"]["dbname"], query))["id"]
    return db.fetch_one("SELECT * FROM requests WHERE id = %s", (rid,))


def _actions(rid: int) -> list[str]:
    return [r["action"] for r in db.fetch_all(
        "SELECT action FROM audit_log WHERE request_id = %s ORDER BY id", (rid,))]


def test_a_select_completes_in_a_worker(world, monkeypatch):
    settled = []
    monkeypatch.setattr(exec_worker, "_settle", lambda *a: settled.append(a))
    request = _approved_request(world, "SELECT 1 AS one")
    exec_worker.run(request, None)
    row = db.fetch_one("SELECT status::text AS st, error_message FROM requests "
                       " WHERE id = %s", (request["id"],))
    assert row["st"] == "completed", row["error_message"]
    assert settled == [], "the worker did not exit 0"


def test_a_worker_past_its_budget_is_killed_and_the_row_fails(world, monkeypatch):
    monkeypatch.setattr(exec_worker, "budget_sec", lambda: _BUDGET)
    request = _approved_request(world, f"SELECT pg_sleep({_SLEEP})")
    started = time.monotonic()
    exec_worker.run(request, None)
    took = time.monotonic() - started
    assert took < _SLEEP, "the parent waited for the query to end by itself"

    row = db.fetch_one("SELECT status::text AS st, error_message FROM requests "
                       " WHERE id = %s", (request["id"],))
    assert row["st"] == "failed"
    assert f"ran longer than {_BUDGET} seconds" in row["error_message"]
    assert _actions(request["id"]).count(exec_worker.ACTION_BUDGET) == 1
    # The backend stop ended pg_sleep on the target.
    deadline = time.monotonic() + 10
    while world["admin"].execute(
            "SELECT count(*) FROM pg_stat_activity WHERE usename = %s "
            "   AND query LIKE '%%pg_sleep%%' AND state = 'active'",
            (_LOGIN,)).fetchone()[0]:
        assert time.monotonic() < deadline, "pg_sleep still runs on the target"
        time.sleep(0.1)
