"""A SQL try on a real PostgreSQL server: what it shows and what it leaves.

The scratch control database is also the target. The test makes an admin role
and one table, and removes both.
"""
import json
import os
import threading
import time

import psycopg
import pytest

from queryhub import crypto, db, service_sql, targets
from queryhub.config import ENV
from queryhub.service_keys import ServicePrincipal

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.environ.get("QH_RUN_INTEGRATION"),
        reason="set QH_RUN_INTEGRATION=1 (with a reachable control DB) to run"),
    pytest.mark.skipif(
        ENV.bot_db_host not in ("127.0.0.1", "localhost", "::1"),
        reason="makes a role and a table: runs only on a scratch control "
               "database on this host"),
]

SVC = ServicePrincipal(id=1, name="qh-it-sql", key_prefix="1a2b3c4d",
                       scopes=frozenset({"sql:write"}))


def _admin_login() -> tuple[str, str]:
    """A login that can make a role. The split runtime login cannot, so CI
    gives a superuser then."""
    dsn = os.environ.get("QH_TARGET_ADMIN_DSN")
    if dsn:
        parts = psycopg.conninfo.conninfo_to_dict(dsn)
        return str(parts["user"]), str(parts["password"])
    return ENV.bot_db_user, ENV.bot_db_password


def _direct(autocommit=True):
    user, password = _admin_login()
    return psycopg.connect(
        host=ENV.bot_db_host, port=ENV.bot_db_port, dbname=ENV.bot_db_name,
        user=user, password=password, connect_timeout=10,
        autocommit=autocommit, **ENV.bot_db_ssl_kwargs())


@pytest.fixture
def target(monkeypatch):
    db.init_pool()
    monkeypatch.setattr(targets, "get_credentials",
                        lambda tid, mode: _admin_login())
    monkeypatch.setattr(service_sql.cfg, "target_ssl_kwargs",
                        lambda host=None: ENV.bot_db_ssl_kwargs())
    tid = db.insert_returning(
        "INSERT INTO target_servers (alias, host, port, default_database, username, "
        "                            password_encrypted) "
        "VALUES ('qh-it-sql', %s, %s, %s, 'x', 'x') RETURNING id",
        (ENV.bot_db_host, ENV.bot_db_port, ENV.bot_db_name))["id"]
    with _direct() as c:
        c.execute("CREATE ROLE qh_it_admin")
        c.execute("GRANT CREATE, USAGE ON SCHEMA public TO qh_it_admin")
        c.execute("CREATE TABLE public.qh_it_sql (id int PRIMARY KEY, v text)")
        c.execute("ALTER TABLE public.qh_it_sql OWNER TO qh_it_admin")
        c.execute("INSERT INTO public.qh_it_sql VALUES (1, 'a'), (2, 'b')")
    try:
        yield {"id": tid, "alias": "qh-it-sql", "host": ENV.bot_db_host,
               "port": ENV.bot_db_port, "username_ddl": _admin_login()[0],
               "super_ddl_role": "qh_it_admin"}
    finally:
        with _direct() as c:
            c.execute("DROP TABLE IF EXISTS public.qh_it_sql")
            c.execute("DROP OWNED BY qh_it_admin")
            c.execute("DROP ROLE qh_it_admin")
            # The split runtime login may only add to audit_log.
            c.execute("DELETE FROM audit_log WHERE actor_slack_id = %s", (SVC.actor_id,))
        db.execute("DELETE FROM target_servers WHERE id = %s", (tid,))


def _try(target, sql):
    return service_sql.try_sql(SVC, target, ENV.bot_db_name, service_sql.plan(sql), {})


def _row(run_id):
    return db.fetch_one("SELECT * FROM service_sql_run WHERE id = %s", (run_id,))


def _values():
    with _direct() as c:
        return c.execute("SELECT id, v FROM public.qh_it_sql ORDER BY id").fetchall()


def test_a_try_shows_the_effect_and_leaves_nothing(target):
    out = _try(target, "UPDATE qh_it_sql SET v = 'x'; CREATE TABLE qh_it_new (i int);"
                       "SELECT v FROM qh_it_sql")
    assert [s["result"] for s in out["statements"]] == [
        "UPDATE 2", "CREATE TABLE", "SELECT 2"]
    assert _values() == [(1, "a"), (2, "b")]
    with _direct() as c:
        assert c.execute("SELECT to_regclass('public.qh_it_new')").fetchone()[0] is None
    row = _row(out["runId"])
    assert row["status"] == "tried" and row["used_at"] is None
    assert len(json.loads(crypto.decrypt(row["sql_secret"]))) == 3
    assert abs((row["expires_at"] - row["created_at"]).total_seconds() - 3600) < 30


def test_the_try_runs_as_the_admin_role_in_public(target):
    out = _try(target, "DO $$ BEGIN NULL; END $$")
    assert out["ran"] is False
    result = service_sql.run_and_roll_back(target, ENV.bot_db_name, [
        "DO $$ BEGIN RAISE NOTICE '% %', current_user, "
        "current_setting('search_path'); END $$"])
    assert result["notices"][0]["text"] == "qh_it_admin public"
    assert result["notices"][0]["statement"] == 1


def test_a_failed_statement_is_named_and_nothing_stays(target):
    with pytest.raises(service_sql.RunFailed) as e:
        _try(target, "UPDATE qh_it_sql SET v = 'x'; INSERT INTO qh_it_sql VALUES (1, 'z')")
    assert e.value.statement == 2 and e.value.sqlstate == "23505"
    assert _values() == [(1, "a"), (2, "b")]
    row = db.fetch_one("SELECT status, sql_secret, expires_at FROM service_sql_run "
                       " WHERE service_name = %s ORDER BY id DESC LIMIT 1", (SVC.name,))
    assert row == {"status": "try_failed", "sql_secret": None, "expires_at": None}


def test_a_commit_that_the_checks_miss_is_found(target):
    """`run_and_roll_back` gets its statements from `plan`, which refuses a
    COMMIT. The run has its own check."""
    with pytest.raises(service_sql.RunFailed, match="ended the transaction"):
        service_sql.run_and_roll_back(target, ENV.bot_db_name, ["COMMIT"])
    with pytest.raises(service_sql.RunFailed) as e:
        service_sql.run_and_roll_back(target, ENV.bot_db_name,
                                      ["UPDATE qh_it_sql SET v = 'x'; COMMIT"])
    assert e.value.sqlstate == "42601"
    assert _values() == [(1, "a"), (2, "b")]


def test_the_time_limit_of_the_whole_try(target, monkeypatch):
    monkeypatch.setattr(service_sql, "TRY_TOTAL_SEC", 1)
    with pytest.raises(service_sql.RunFailed, match="more than 1 seconds"):
        service_sql.run_and_roll_back(target, ENV.bot_db_name, [
            "SET statement_timeout = 0", "SELECT pg_sleep(20)"])


def test_a_locked_table_fails_the_try_quickly(target):
    with _direct(autocommit=False) as c:
        c.execute("LOCK TABLE public.qh_it_sql IN ACCESS EXCLUSIVE MODE")
        with pytest.raises(service_sql.RunFailed) as e:
            _try(target, "UPDATE qh_it_sql SET v = 'x'")
        c.rollback()
    assert e.value.sqlstate == "55P03"


def test_the_sweep_removes_the_secret_and_the_old_rows(target):
    kept, ended, old = (_try(target, "SELECT 1")["runId"] for _ in range(3))
    db.execute("UPDATE service_sql_run SET expires_at = NOW() - interval '1 second' "
               " WHERE id = %s", (ended,))
    db.execute("UPDATE service_sql_run SET created_at = NOW() - interval '8 days' "
               " WHERE id = %s", (old,))
    assert service_sql.sweep() >= 2
    assert _row(kept)["sql_secret"] and _row(ended)["sql_secret"] is None
    assert _row(old) is None


def test_the_hourly_limit_counts_rows(target, monkeypatch):
    monkeypatch.setattr(service_sql, "max_per_hour", lambda: 1)
    _try(target, "SELECT 1")
    with pytest.raises(service_sql.Refused) as e:
        _try(target, "SELECT 1")
    assert e.value.code == "rate_limited"


def test_a_key_with_sql_and_another_scope_is_refused_by_the_db():
    db.init_pool()
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute(
            "INSERT INTO service_principal (name, key_prefix, key_sha256, scopes, created_by) "
            "VALUES ('qh-it-two', 'ffffffff', %s, ARRAY['sql:write', 'access:read'], 'x')",
            ("0" * 64,))


def test_the_connection_is_found_and_listed(target):
    """The queries of `find_target` and `connections` on the real table."""
    db.execute("UPDATE target_servers SET host = 'db.example.invalid', enabled = TRUE, "
               "       username_ddl = 'queryhub_ddl', super_ddl_role = 'qh_it_admin' "
               " WHERE id = %s", (target["id"],))
    row = service_sql.find_target("qh-it-sql")
    assert row["id"] == target["id"] and row["super_ddl_role"] == "qh_it_admin"
    assert {"name": "qh-it-sql", "defaultDatabase": ENV.bot_db_name} in \
        service_sql.connections()

    # The same row on the server of the metadata db.
    db.execute("UPDATE target_servers SET host = %s WHERE id = %s",
               (ENV.bot_db_host, target["id"]))
    with pytest.raises(service_sql.Refused) as e:
        service_sql.find_target("qh-it-sql")
    assert e.value.status == 403
    assert "qh-it-sql" not in [c["name"] for c in service_sql.connections()]


# ---- the apply ------------------------------------------------------------------------

@pytest.fixture
def applies(target, monkeypatch):
    """Real pools of this test: another test can end the ones of the module."""
    from concurrent.futures import ThreadPoolExecutor
    pool, dm_pool = ThreadPoolExecutor(4), ThreadPoolExecutor(1)
    monkeypatch.setattr(service_sql, "_apply_pool", pool)
    monkeypatch.setattr(service_sql, "_dm_pool", dm_pool)
    monkeypatch.setattr(service_sql, "_dm", lambda *a: None)
    monkeypatch.setattr(service_sql.lifecycle, "is_draining", lambda: False)
    monkeypatch.setattr(service_sql, "_lost_marked", threading.Event())
    yield target
    pool.shutdown()
    dm_pool.shutdown()


def _apply(target, sql):
    return service_sql.start_apply(SVC, target, ENV.bot_db_name, service_sql.plan(sql), {})


def _wait(run_id, seconds=15):
    deadline = time.monotonic() + seconds
    while True:
        state = service_sql.run_state(SVC, run_id)
        if state["status"] != "running" or time.monotonic() > deadline:
            return state
        time.sleep(0.05)


def _audit(run_id):
    return [(r["action"], r["details"].get("result")) for r in db.fetch_all(
        "SELECT action, details FROM audit_log WHERE actor_slack_id = %s "
        "   AND (details->>'run_id')::bigint = %s ORDER BY id", (SVC.actor_id, run_id))]


def test_an_apply_changes_the_server_once(applies):
    sql = "UPDATE qh_it_sql SET v = v || 'x'"
    with pytest.raises(service_sql.Refused, match="no open try"):
        _apply(applies, sql)
    older = _try(applies, sql)["runId"]
    newest = _try(applies, sql)["runId"]
    assert _apply(applies, sql + " ;") == newest
    state = _wait(newest)
    assert state["status"] == "ok" and state["finishedAt"], state
    assert state["statements"] == [{"sql": sql, "result": "UPDATE 2"}]
    assert _values() == [(1, "ax"), (2, "bx")]
    assert _audit(newest) == [("opsql_try", None), ("opsql_apply_started", None),
                              ("opsql_apply", "ok")]
    # One yes, one apply: the older try of the same SQL is closed too.
    assert _row(newest)["sql_secret"] is None and _row(older)["sql_secret"] is None
    with pytest.raises(service_sql.Refused, match="no open try"):
        _apply(applies, sql)


def test_a_try_does_not_open_another_database_or_service(applies):
    _try(applies, "SELECT 1")
    p = service_sql.plan("SELECT 1")
    other = ServicePrincipal(2, "qh-it-other", "1a2b3c4e", frozenset({"sql:write"}))
    for svc, database, admin_role in [(SVC, "postgres", "qh_it_admin"),
                                      (other, ENV.bot_db_name, "qh_it_admin"),
                                      (SVC, ENV.bot_db_name, "qh_it_new_role")]:
        with pytest.raises(service_sql.Refused, match="no open try"):
            service_sql.start_apply(svc, {**applies, "super_ddl_role": admin_role},
                                    database, p, {})


def test_two_applies_at_the_same_time_run_one(applies):
    sql = "UPDATE qh_it_sql SET v = v || 'x'"
    _try(applies, sql)
    results = []

    def call():
        try:
            results.append(_apply(applies, sql))
        except service_sql.Refused as e:
            results.append(e.code)

    threads = [threading.Thread(target=call) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    [run_id] = [r for r in results if isinstance(r, int)]
    assert sorted(r for r in results if r != run_id) == ["no_try"] * 3
    assert _wait(run_id)["status"] == "ok"
    assert _values() == [(1, "ax"), (2, "bx")]


def test_a_failed_apply_keeps_nothing(applies):
    sql = "UPDATE qh_it_sql SET v = 'x'; INSERT INTO qh_it_sql VALUES (3, 'c')"
    _try(applies, sql)
    with _direct() as c:
        c.execute("INSERT INTO public.qh_it_sql VALUES (3, 'z')")
    run_id = _apply(applies, sql)
    state = _wait(run_id)
    assert (state["status"], state["statement"], state["sqlstate"]) == ("failed", 2, "23505")
    assert _values() == [(1, "a"), (2, "b"), (3, "z")]
    assert _audit(run_id)[-1] == ("opsql_apply", "failed")


def test_an_autocommit_apply_keeps_the_statements_before_the_failure(applies):
    sql = ("CREATE INDEX CONCURRENTLY qh_it_i ON qh_it_sql (v); VACUUM qh_it_sql;"
           "CREATE INDEX CONCURRENTLY qh_it_i ON qh_it_sql (v)")
    assert _try(applies, sql)["ran"] is False
    state = _wait(_apply(applies, sql))
    assert (state["status"], state["statement"]) == ("failed", 3), state
    assert "stay committed" in state["error"]
    with _direct() as c:
        assert c.execute("SELECT to_regclass('public.qh_it_i')").fetchone()[0] == "qh_it_i"


def test_a_lost_connection_in_a_transaction_is_a_rollback(applies):
    sql = "UPDATE qh_it_sql SET v = 'x'; SELECT pg_sleep(20)"
    out = service_sql.plan(sql)
    result = {}
    t = threading.Thread(target=lambda: result.update(end=service_sql.run_and_commit(
        applies, ENV.bot_db_name, out.parts, False)))
    t.start()
    with _direct() as c:
        for _ in range(100):
            if c.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                         " WHERE application_name = 'queryhub:service-sql-apply' "
                         "   AND query LIKE '%%pg_sleep%%'").fetchone():
                break
            time.sleep(0.05)
    t.join(15)
    status, detail = result["end"]
    assert status == "failed" and "rolled back" in detail["error"], detail
    assert _values() == [(1, "a"), (2, "b")]


def test_a_connection_lost_in_the_commit_reads_the_state_of_the_transaction(
        applies, monkeypatch):
    """The server commits, and the answer does not arrive."""
    real = service_sql._connect

    def connect(*a, name="try", **kw):
        conn = real(*a, name=name, **kw)
        if name == "apply":
            commit = conn.commit

            def commit_and_lose():
                commit()
                conn.close()
                raise psycopg.OperationalError("the connection is lost")

            conn.commit = commit_and_lose
        return conn

    monkeypatch.setattr(service_sql, "_connect", connect)
    monkeypatch.setattr(psycopg.Connection, "broken", property(lambda self: self.closed))
    status, _ = service_sql.run_and_commit(
        applies, ENV.bot_db_name, ["UPDATE qh_it_sql SET v = 'x'"], False)
    assert status == "ok" and _values() == [(1, "x"), (2, "x")]


def test_a_run_of_a_stopped_process_is_unknown(applies, monkeypatch):
    lost, own = (_try(applies, "SELECT 1")["runId"] for _ in range(2))
    db.execute("UPDATE service_sql_run SET status = 'running', sql_secret = NULL, "
               "       used_at = NOW() WHERE id = ANY(%s)", ([lost, own],))
    monkeypatch.setattr(service_sql, "_running", {own})
    assert service_sql.run_state(SVC, lost)["status"] == "unknown"
    assert service_sql.run_state(SVC, own)["status"] == "running"
    assert _audit(lost)[-1] == ("opsql_apply", "unknown")
    # The real end replaces the mark.
    service_sql._end(SVC, lost, "ok", {"statements": []}, {})
    assert service_sql.run_state(SVC, lost)["status"] == "ok"
