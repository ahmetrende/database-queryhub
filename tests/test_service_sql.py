"""SQL through the service door: the gate order, the rules and the record.

No database: the metadata db and the target connection are fakes.
tests/test_integration_service_sql.py runs a try on a real PostgreSQL server.
"""
import hashlib
import json
import logging
from contextlib import contextmanager

import pytest
from starlette.testclient import TestClient

from queryhub import config as cfg
from queryhub import crypto, db, service_keys, service_sql
from queryhub.service_writes import Refused
from queryhub.web import app as web_app
from queryhub.web import config_admin

KEY = "qhs_1a2b3c4d_" + "A" * 43
AUTH = {"Authorization": f"Bearer {KEY}"}
TRY = "/api/service/v1/sql/try"
LIST = "/api/service/v1/sql/connections"
APPLY = "/api/service/v1/sql/apply"
PEER = "192.0.2.10"

TARGET = {"id": 5, "alias": "test-app", "host": "db.example.invalid", "port": 5432,
          "default_database": "app", "super_ddl_role": "queryhub_superadmin",
          "username_ddl": "queryhub_ddl", "enabled": True, "replica_of": None,
          "engine": "postgres"}


class _Inline:
    """A pool that runs the work at once."""

    def submit(self, fn, *args):
        fn(*args)

    def shutdown(self, wait=True):
        pass


@pytest.fixture
def world(monkeypatch):
    logging.disable(logging.CRITICAL)
    state = {"scopes": ["sql:write"], "row": dict(TARGET), "rows": [dict(TARGET)],
             "tries": 0, "open_tries": [], "dms": [], "audit": [], "events": [], "sql": [], "fail": None,
             "settings": {"service_door_enabled": "on", "service_sql_mode": "try",
                          "service_sql_allowed_sources": "192.0.2.0/28"}}

    def fetch_one(sql, params=None):
        if "FROM service_principal" in sql:
            return {"id": 7, "name": "opsql-host", "key_prefix": "1a2b3c4d",
                    "key_sha256": hashlib.sha256(KEY.encode()).hexdigest(),
                    "scopes": state["scopes"], "dm_recipients": [], "stale": False}
        assert "FROM target_servers" in sql and "deleted_at IS NULL" in sql, sql[:80]
        row = state["row"]
        return row if row and params == (row["alias"],) else None

    class Cur:
        rowcount = 0

        def execute(self, sql, params=None):
            state["sql"].append((sql, params))
            state["events"].append(" ".join(sql.split()[:2]))
            self._next = ({"n": state["tries"]} if "count(*)" in sql else
                          {"id": 41} if sql.startswith("INSERT") else None)

        def fetchone(self):
            return self._next

        def fetchall(self):
            sql = state["sql"][-1][0]
            return state["open_tries"] if sql.startswith("SELECT id, sql_secret") else []

    @contextmanager
    def transaction():
        yield Cur()
        state["events"].append("commit")

    def record(actor, action, details):
        state["audit"].append((actor, action, details))
        state["events"].append(action)

    def run(target, database, parts):
        state["events"].append("run")
        if state["fail"]:
            raise state["fail"]
        return {"statements": [{"sql": service_sql._snippet(p), "result": "UPDATE 2"}
                               for p in parts],
                "notices": []}

    monkeypatch.setattr(db, "init_pool", lambda: None)
    from queryhub.slack_app import notifications
    monkeypatch.setattr(notifications, "announce_restart", lambda *a, **k: None)
    monkeypatch.setattr(db, "fetch_one", fetch_one)
    monkeypatch.setattr(db, "fetch_all", lambda sql, params=None: state["rows"])
    monkeypatch.setattr(db, "transaction", transaction)
    monkeypatch.setattr(service_sql.audit, "log_in",
                        lambda cur, rid, actor, name, action, details:
                        record(actor, action, details))
    monkeypatch.setattr(service_sql.audit, "log",
                        lambda rid, actor, name, action, details:
                        record(actor, action, details))
    monkeypatch.setattr(service_sql.grants, "control_plane_target_ids", lambda: {1})
    monkeypatch.setattr(service_sql, "run_and_roll_back", run)
    real = cfg.get_setting
    monkeypatch.setattr(cfg, "get_setting",
                        lambda k, d=None: state["settings"].get(k)
                        if k in state["settings"] else real(k, d))
    monkeypatch.setattr(cfg, "get_int",
                        lambda k, d=0, *a, **kw: int(state["settings"].get(k, d)))
    # The close of an earlier TestClient ended the real pools.
    monkeypatch.setattr(service_sql, "_apply_pool", _Inline())
    monkeypatch.setattr(service_sql, "_dm_pool", _Inline())
    monkeypatch.setattr(service_sql, "_dm",
                        lambda service, run_id, text: state["dms"].append(text))
    monkeypatch.setattr(service_sql.lifecycle, "is_draining", lambda: False)
    service_sql._lost_marked.set()
    with TestClient(web_app.create_app(), client=(PEER, 50000)) as c:
        state["client"] = c
        yield state
    logging.disable(logging.NOTSET)


def _try(world, sql="UPDATE t SET a = 1", headers=AUTH, **body):
    return world["client"].post(TRY, headers=headers,
                                json={"connection": "test-app", "sql": sql, **body})


def _code(r):
    return (r.json().get("error") or {}).get("code")


# ---- 1. the gate, the mode and the source ------------------------------------------

@pytest.mark.parametrize("call", [
    lambda w, **k: w["client"].get(LIST, **k),
    lambda w, **k: w["client"].get("/api/service/v1/sql/runs/0", **k),
    lambda w, **k: w["client"].post(
        TRY, json={"connection": "test-app", "sql": "SELECT 1"}, **k)])
def test_the_routes_make_the_same_checks(world, call):
    assert call(world).status_code == 401
    world["scopes"] = ["access:read", "access:write", "dm:send"]
    assert _code(call(world, headers=AUTH)) == "scope_missing"
    world["scopes"] = ["sql:write"]
    for value in ("off", "", None, "yes"):
        world["settings"]["service_sql_mode"] = value
        assert _code(call(world, headers=AUTH)) == "service_sql_disabled", value
    world["settings"]["service_sql_mode"] = "try"
    for value in ("", None, "192.0.2.11", "not-an-address"):
        world["settings"]["service_sql_allowed_sources"] = value
        assert _code(call(world, headers=AUTH)) == "source_not_allowed", value
    assert "run" not in world["events"]
    world["settings"]["service_sql_allowed_sources"] = f"198.51.100.1, {PEER}"
    assert call(world, headers=AUTH).status_code in (200, 201, 404)


@pytest.mark.parametrize("header", ["X-Forwarded-For", "Forwarded", "X-Real-IP"])
def test_a_call_through_a_proxy_is_refused(world, header):
    """Behind a proxy each caller has the address of the proxy."""
    r = _try(world, headers={**AUTH, header: PEER})
    assert r.status_code == 403 and _code(r) == "source_not_allowed", r.text
    actor, action, details = world["audit"][0]
    assert (actor, action) == ("svc:opsql-host", "opsql_refused")
    assert details["source"] == PEER and details["code"] == "source_not_allowed"


@pytest.mark.parametrize("peer,allowed", [
    ("192.0.2.1", True), ("::ffff:192.0.2.1", True), ("192.0.2.77", False),
    ("2001:db8::1", False), ("testclient", False), ("", False), (None, False)])
def test_source_allowed(monkeypatch, peer, allowed):
    monkeypatch.setattr(cfg, "get_setting", lambda k, d=None: "192.0.2.0/28 bad")
    assert service_sql.source_allowed(peer) is allowed


# ---- 2. the body --------------------------------------------------------------------

@pytest.mark.parametrize("body", [
    ["sql"], {}, {"connection": "test-app"}, {"sql": "SELECT 1"},
    {"connection": "test-app", "sql": "  "},
    {"connection": "test-app", "sql": 5},
    {"connection": "test-app", "sql": "SELECT 1", "apply": True},
    {"connection": "a\nb", "sql": "SELECT 1"},
    {"connection": "test-app", "sql": "SELECT 1", "database": ""},
    {"connection": "test-app", "sql": "SELECT 1", "client": "me"},
    {"connection": "test-app", "sql": "SELECT 1", "client": {"other": "x"}},
    {"connection": "test-app", "sql": "SELECT 1", "client": {"osUser": "a\x1b"}},
    {"connection": "test-app", "sql": "S" * (service_sql.SQL_MAX_CHARS + 1)},
])
def test_a_bad_body_gets_400_and_no_row(world, body):
    r = world["client"].post(TRY, json=body, headers=AUTH)
    assert r.status_code == 400 and _code(r) == "bad_request", r.text
    assert world["audit"] == [] and world["sql"] == []


# ---- 3. the connection ---------------------------------------------------------------

@pytest.mark.parametrize("change,status", [
    ({"alias": "other"}, 404), ({"engine": "mssql"}, 400), ({"replica_of": 3}, 400),
    ({"enabled": False}, 403), ({"super_ddl_role": None}, 403),
    ({"username_ddl": None}, 403), ({"id": 1}, 403)])
def test_a_closed_connection_is_refused_and_not_listed(world, change, status):
    world["row"].update(change)
    assert _try(world).status_code == status
    assert "run" not in world["events"]
    if "alias" not in change:
        world["rows"] = [world["row"]]
        assert world["client"].get(LIST, headers=AUTH).json() == {"connections": []}


def test_the_server_of_the_metadata_db_is_closed_by_its_address(world):
    """The caller names the database, so another connection to the same server
    reaches the metadata db too."""
    world["row"].update(host=cfg.ENV.bot_db_host.upper(), port=cfg.ENV.bot_db_port)
    r = _try(world)
    assert r.status_code == 403 and _code(r) == "forbidden", r.text


def test_the_list_has_no_address(world):
    r = world["client"].get(LIST, headers=AUTH)
    assert r.json() == {"connections": [{"name": "test-app", "defaultDatabase": "app"}]}


# ---- 4. the SQL ------------------------------------------------------------------------

@pytest.mark.parametrize("sql", [
    "", " -- a comment\n;", "BEGIN; UPDATE t SET a = 1; COMMIT", "/* x */ commit",
    "SELECT 1; ROLLBACK", "SAVEPOINT s", "START TRANSACTION", "END",
    "PREPARE TRANSACTION 'x'", "SET log_statement = 'none'",
    'SET LOCAL "pgaudit"."log" = \'none\'', "SELECT set_config('log_statement', 'none', true)",
    "ALTER ROLE r SET log_statement = 'none'",
    "/* a /* b */ SELECT 1 -- */ */ DELETE FROM t",
    'SELECT U&"\\0061"', 'UPDATE t AS "x\\" SET v = 0 --" SET v = 0 WHERE id = 1',
    "ALTER ROLE r PASSWORD '***REDACTED***'", "SELECT 1\x00"])
def test_refused_sql(sql):
    with pytest.raises(Refused) as e:
        service_sql.plan(sql)
    assert e.value.code == "sql_refused" and e.value.status == 400


@pytest.mark.parametrize("sql,shown,autocommit", [
    ("UPDATE t SET a = 1", False, False),
    ("CREATE INDEX i ON t (a)", False, False),
    ("SELECT 'COPY and CALL'", False, False),
    ("CREATE INDEX CONCURRENTLY i ON t (a)", True, True),
    ("SELECT 1 -- note\n; VACUUM t", True, True),
    ("DO $$ BEGIN NULL; END $$", True, False),
    ("SELECT 1; CREATE INDEX CONCURRENTLY i ON t (a)", True, True),
    ("SELECT 'VACUUM' -- VACUUM", False, False),
    ("CALL p()", True, False),
    ("COPY t FROM '/x'", True, False),
    ("SELECT pg_terminate_backend(1)", True, False),
    ('SELECT "pg_terminate_backend" (1)', True, False),
    ("SELECT pg_reload_conf/* x */()", True, False),
    ("SELECT setval('s', 1)", True, False),
    ("CREATE FUNCTION f() RETURNS void LANGUAGE sql AS 'SELECT dblink_exec(1)'",
     True, False)])
def test_what_a_try_only_shows(sql, shown, autocommit):
    p = service_sql.plan(sql)
    assert (p.only_shown, p.autocommit) == (shown, autocommit)


# ---- 5. the try --------------------------------------------------------------------------

def test_a_try_writes_its_row_and_its_audit_row_before_the_run(world):
    r = _try(world, "UPDATE t SET a = 1; ALTER ROLE r PASSWORD 'pw-one'",
             client={"osUser": "someone", "cwd": "/tmp"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["runId"] == 41 and body["ran"] is True and body["database"] == "app"
    assert body["role"] == "queryhub_ddl -> queryhub_superadmin"
    assert world["events"] == ["SELECT pg_advisory_xact_lock(hashtextextended(%s,",
                               "SELECT count(*)", "INSERT INTO", "opsql_try", "commit",
                               "run", "UPDATE service_sql_run", "commit"]
    _, _, details = world["audit"][0]
    assert details["claimed"] == {"os_user": "someone", "cwd": "/tmp"}
    assert details["run_id"] == 41 and details["source"] == PEER

    # The password is only in the encrypted column.
    [insert] = [p for s, p in world["sql"] if s.startswith("INSERT")]
    [update] = [p for s, p in world["sql"] if s.startswith("UPDATE")]
    assert "pw-one" not in json.dumps([details, insert, update]) + body["sql"]
    assert json.loads(crypto.decrypt(update[2])) == [
        "UPDATE t SET a = 1", "ALTER ROLE r PASSWORD 'pw-one'"]


def test_a_try_that_a_rollback_cannot_undo_does_not_run(world):
    r = _try(world, "VACUUM t")
    assert r.status_code == 201 and r.json()["ran"] is False, r.text
    assert r.json()["statements"] == [{"sql": "VACUUM t", "result": None}]
    assert "run" not in world["events"]
    assert world["audit"][0][2]["ran"] is False


def test_a_failed_try_keeps_no_sql_and_allows_no_apply(world):
    world["fail"] = service_sql.RunFailed("Relation does not exist", 1, "42P01")
    r = _try(world)
    assert r.status_code == 422 and _code(r) == "sql_failed", r.text
    assert r.json()["error"]["statement"] == 1
    [update] = [p for s, p in world["sql"] if s.startswith("UPDATE")]
    assert update[0] == "try_failed" and update[2] is None


def test_an_unexpected_error_closes_the_try_too(world):
    world["fail"] = KeyError("x")
    with pytest.raises(KeyError):
        _try(world)
    [update] = [p for s, p in world["sql"] if s.startswith("UPDATE")]
    assert update[0] == "try_failed"
    assert service_sql._SLOTS._value == 4


def test_the_hourly_limit(world):
    world["settings"]["service_sql_max_per_hour"] = 3
    world["tries"] = 2
    assert _try(world).status_code == 201
    world["tries"] = 3
    r = _try(world)
    assert r.status_code == 429 and _code(r) == "rate_limited", r.text
    assert world["events"].count("run") == 1
    assert world["audit"][-1][1] == "opsql_refused"


def test_too_many_tries_at_the_same_time(world):
    for _ in range(4):
        assert service_sql._SLOTS.acquire(blocking=False)
    try:
        r = _try(world)
    finally:
        for _ in range(4):
            service_sql._SLOTS.release()
    assert r.status_code == 429 and _code(r) == "busy", r.text
    assert world["sql"] == []


def test_the_mac_reads_each_statement_and_the_key(monkeypatch):
    one = service_sql.mac(["SELECT 1", "SELECT 2"])
    assert one == service_sql.mac(["SELECT 1", "SELECT 2"])
    assert one != service_sql.mac(["SELECT 1;\nSELECT 2"])
    assert one != hashlib.sha256(json.dumps(["SELECT 1", "SELECT 2"]).encode()).hexdigest()
    monkeypatch.setattr(crypto, "read_keys", lambda: [b"another"])
    assert one != service_sql.mac(["SELECT 1", "SELECT 2"])


# ---- 6. the apply --------------------------------------------------------------------------

def _open_try(*parts, run_id=41, autocommit=False):
    return {"id": run_id, "sql_secret": crypto.encrypt(json.dumps(list(parts))),
            "autocommit": autocommit}


@pytest.fixture
def on(world, monkeypatch):
    world["settings"]["service_sql_mode"] = "on"
    world["ends"] = ("ok", {"statements": [{"sql": "x", "result": "UPDATE 2"}],
                            "notices": []})

    def run(target, database, parts, autocommit):
        world["events"].append("run")
        world["ran"] = (database, parts, autocommit)
        if isinstance(world["ends"], Exception):
            raise world["ends"]
        return world["ends"]

    monkeypatch.setattr(service_sql, "run_and_commit", run)
    monkeypatch.setattr(service_sql.time, "sleep", lambda s: None)
    return world


def _apply(world, sql="UPDATE t SET a = 1", **body):
    return world["client"].post(APPLY, headers=AUTH,
                                json={"connection": "test-app", "sql": sql, **body})


def test_an_apply_needs_the_mode_on(on):
    on["open_tries"] = [_open_try("UPDATE t SET a = 1")]
    on["settings"]["service_sql_mode"] = "try"
    r = _apply(on)
    assert r.status_code == 403 and _code(r) == "service_sql_disabled", r.text
    assert "run" not in on["events"]


def test_an_apply_runs_the_text_of_the_row(on):
    """The body only finds the row. The SQL that runs is the SQL of the try."""
    on["open_tries"] = [_open_try("UPDATE stored SET a = 'pw'"),
                        _open_try("UPDATE stored SET a = 'pw'", run_id=40)]
    r = _apply(on, client={"osUser": "someone"})
    assert r.status_code == 202, r.text
    assert r.json()["runId"] == 41 and r.json()["status"] == "running"
    assert on["ran"] == ("app", ["UPDATE stored SET a = 'pw'"], False)

    # The audit row commits with the claim, before the run.
    events = on["events"]
    assert events.index("opsql_apply_started") < events.index("commit") < events.index("run")
    assert [a[1] for a in on["audit"]] == ["opsql_apply_started", "opsql_apply"]
    assert on["audit"][1][2]["result"] == "ok"

    claim, others = [p for s, p in on["sql"] if s.startswith("UPDATE")][:2]
    assert claim == (41,) and others == ([40],)
    assert service_sql.running_count() == 0 and service_sql._APPLY_SLOTS._value == 4
    assert on["dms"][0].startswith("Run 41 started on") and "is done" in on["dms"][1]


def test_an_apply_with_no_open_try_is_refused(on):
    r = _apply(on)
    assert r.status_code == 409 and _code(r) == "no_try", r.text
    assert "run" not in on["events"] and on["dms"] == []
    assert on["audit"][-1][1] == "opsql_refused"
    assert service_sql._APPLY_SLOTS._value == 4


def test_no_audit_row_means_no_run(on, monkeypatch):
    on["open_tries"] = [_open_try("UPDATE t SET a = 1")]

    def broken(*a, **k):
        raise RuntimeError("audit_log is away")

    monkeypatch.setattr(service_sql.audit, "log_in", broken)
    with pytest.raises(RuntimeError):
        _apply(on)
    assert "run" not in on["events"] and service_sql._APPLY_SLOTS._value == 4


def test_a_restart_and_four_applies_refuse_a_new_one(on, monkeypatch):
    on["open_tries"] = [_open_try("UPDATE t SET a = 1")]
    monkeypatch.setattr(service_sql.lifecycle, "is_draining", lambda: True)
    assert _apply(on).status_code == 503
    monkeypatch.setattr(service_sql.lifecycle, "is_draining", lambda: False)
    for _ in range(4):
        assert service_sql._APPLY_SLOTS.acquire(blocking=False)
    try:
        assert _code(_apply(on)) == "busy"
    finally:
        for _ in range(4):
            service_sql._APPLY_SLOTS.release()
    assert "run" not in on["events"]


def test_an_internal_error_ends_as_unknown(on):
    on["open_tries"] = [_open_try("UPDATE t SET a = 1")]
    on["ends"] = KeyError("x")
    assert _apply(on).status_code == 202
    assert on["audit"][-1][2]["result"] == "unknown"
    assert "The result of run 41 is unknown" in on["dms"][-1]
    assert service_sql.running_count() == 0


def test_the_record_of_the_end_is_tried_again(on, monkeypatch):
    on["open_tries"] = [_open_try("UPDATE t SET a = 1")]
    real, calls = db.transaction, []

    @contextmanager
    def flaky():
        calls.append(1)
        if len(calls) in (2, 3):          # 1 is the claim
            raise RuntimeError("the metadata db is away")
        with real() as cur:
            yield cur

    monkeypatch.setattr(db, "transaction", flaky)
    assert _apply(on).status_code == 202
    assert len(calls) == 4 and on["audit"][-1][1] == "opsql_apply"


def test_lost_runs_are_marked_until_it_works_once(monkeypatch):
    results = [RuntimeError("the metadata db is away"), 2]

    def mark():
        r = results.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    monkeypatch.setattr(service_sql, "_lost_marked", service_sql.threading.Event())
    monkeypatch.setattr(service_sql, "mark_lost_runs", mark)
    for _ in range(3):
        service_sql.mark_lost_runs_once()
    assert results == []


def test_readyz_shows_the_running_applies(world, monkeypatch):
    fetch = db.fetch_one
    monkeypatch.setattr(db, "fetch_one", lambda sql, params=None:
                        {"ok": 1} if "FROM" not in sql else fetch(sql, params))
    from queryhub import scheduler_heartbeat
    monkeypatch.setattr(scheduler_heartbeat, "check", lambda: {"status": "ok"})
    assert "serviceSqlRunning" not in world["client"].get("/readyz").json()
    monkeypatch.setattr(service_sql, "_running", {41, 42})
    assert world["client"].get("/readyz").json()["serviceSqlRunning"] == 2


class _Slack:
    def __init__(self, fail=()):
        self.posts, self.senders, self.fail = [], [], fail

    def conversations_open(self, users):
        if users in self.fail:
            raise RuntimeError("no")
        return {"channel": {"id": f"D-{users}"}}

    def chat_postMessage(self, **kw):
        self.posts.append((kw["channel"], kw.get("thread_ts")))
        self.senders.append(kw.get("username"))
        return {"ts": f"{len(self.posts)}.0"}


def test_the_dms_of_one_hour_go_in_one_thread(monkeypatch):
    slack, now = _Slack(fail=("U0TESTBAD1",)), [1000.0]

    class Env:
        slack_enabled, slack_bot_token = True, "test-token"

    monkeypatch.setattr(service_sql.cfg, "ENV", Env())
    monkeypatch.setattr(service_sql, "_threads", {})
    monkeypatch.setattr(service_sql.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(service_sql.slack_client, "make", lambda **k: slack)
    monkeypatch.setattr(service_sql.admins, "list_active", lambda: [
        {"slack_user_id": u} for u in
        ("U0TESTBAD1", "U0TESTAAA1", "U0TESTBBB2", "local:someone")])
    monkeypatch.setattr(service_sql.admins, "is_super_admin", lambda u: u != "U0TESTBBB2")
    service_sql._dm("opsql-host", 41, "one")
    service_sql._dm("opsql-host", 41, "two")
    now[0] += 3601
    service_sql._dm("opsql-host", 42, "three")
    assert slack.posts == [("D-U0TESTAAA1", None), ("D-U0TESTAAA1", "1.0"),
                           ("D-U0TESTAAA1", None)]
    assert slack.senders == ["opsql"] * 3


def test_the_dm_hides_a_password_and_slack_markup():
    text = service_sql._start_text(
        service_sql.Claim(41, ["ALTER ROLE r PASSWORD 'pw-one'",
                               "SELECT '<!channel> ``` '"], False),
        {"connection": "test-app", "database": "app"})
    assert "pw-one" not in text and "<!channel>" not in text
    assert text.count("```") == 2


def test_the_dm_is_short():
    where = {"connection": "test-app", "database": "app", "claimed": {"os_user": "someone"}}

    def start(*parts):
        return service_sql._start_text(service_sql.Claim(41, list(parts), False), where)

    assert start("SET LOCAL ROLE app_owner", "ALTER DATABASE app ALLOW_CONNECTIONS false") == (
        "Run 41 started on *test-app* / app\n```ALTER DATABASE app ALLOW_CONNECTIONS false```")
    # Only a plain role step is left out, and never the whole SQL.
    assert "SET LOCAL ROLE app_owner" in start("SET LOCAL ROLE app_owner")
    assert "work_mem" in start("SET LOCAL work_mem = '1GB'", "SELECT 1")
    assert "SET ROLE other" in start("SET ROLE other", "SELECT 1")
    end = service_sql._end_text
    assert end(41, "ok", {"seconds": 0.1}) == ":white_check_mark: Run 41 is done."
    assert end(41, "failed", {"error": "no <table>"}) == (
        ":x: Run 41 failed.\nno &lt;table&gt;")
    assert end(41, service_sql.UNKNOWN, {"error": "Check the server."}) == (
        ":warning: The result of run 41 is unknown.\nCheck the server.")


# ---- 7. the key and the settings -----------------------------------------------------------

def test_the_sql_scope_is_alone_on_its_key():
    assert service_keys.check_scopes(["sql:write"]) == ["sql:write"]
    with pytest.raises(ValueError, match="no other scope"):
        service_keys.check_scopes(["sql:write", "access:read"])


def test_the_settings_refuse_a_bad_value():
    assert config_admin._coerce(" TRY ", "str", "off", key="service_sql_mode") == "try"
    assert config_admin._coerce("true", "str", "off", key="service_sql_mode") is None
    assert service_sql.sources_problem("192.0.2.1, 2001:db8::/32") is None
    assert "192.0.2.5/24" in service_sql.sources_problem("192.0.2.5/24")


def test_a_jr_dba_cannot_ask_to_change_the_settings():
    from queryhub import admin_changes
    for key in ("service_sql_mode", "service_sql_allowed_sources",
                "service_sql_max_per_hour"):
        assert not admin_changes.requestable_setting(key, config_admin._TYPES)
