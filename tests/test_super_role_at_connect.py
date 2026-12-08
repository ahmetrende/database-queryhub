"""The super role is the connection-time role of an elevated DDL run.

Request 20396: a script entered the database owner with SET LOCAL ROLE, then
ran RESET ROLE. RESET ROLE returns to the connection-time role. The executor
had entered the super role with SET ROLE after it connected, so the session
dropped to the bare ddl login, and the next statement failed with
"permission denied for function control_extension". Measured on Huawei and
AWS on 2026-12-08: with `-c role=<super role>` in the connection options,
RESET ROLE returns to the super role.
"""
import contextlib

import pytest

from queryhub import executor, query_safety

SUPER = "queryhub_superadmin"
PRIMARY = type("T", (), {"id": 7, "alias": "prod-ledger", "engine": "postgres",
                         "host": "primary.example.test", "port": 5432,
                         "default_database": "ledger", "enabled": True,
                         "username": "queryhub_ddl", "replica_of": None})()


@pytest.mark.parametrize("role, expected", [
    (SUPER, SUPER),
    ("Super_1", "Super_1"),
    (None, None),
    ("", None),
    ("has space", None),
    ("quote'd", None),
    ("1starts_with_digit", None),
    ("x" * 64, None),
])
def test_only_a_plain_role_name_goes_into_the_options(role, expected):
    assert executor._role_at_connect(role) == expected


class _Result:
    status = "ok"
    row_count = 0
    truncated = False
    csv_path = None
    columns = []
    error = None

    def __getattr__(self, name):
        return None


@pytest.fixture
def ddl_run(monkeypatch):
    """executor._run down the Postgres path for one DDL statement. The
    connection factory records its options and every statement."""
    box = {"options": [], "sql": [], "failed": []}
    report = query_safety.SafetyReport(main_tier="ddl", statements=[
        query_safety.StatementInfo(raw="CREATE TABLE t (i int)",
                                   rewritten="CREATE TABLE t (i int)", kind="ddl",
                                   leading="CREATE")])
    monkeypatch.setattr(executor.query_secrets, "statement_to_run", lambda r: r["query"])
    monkeypatch.setattr(executor.targets, "get", lambda tid: PRIMARY)
    monkeypatch.setattr(executor.engines, "is_executable", lambda e: True)
    monkeypatch.setattr(executor.admins, "is_super_admin", lambda uid: True)
    monkeypatch.setattr(executor.admins, "is_admin", lambda uid: True)
    monkeypatch.setattr(executor.query_safety, "analyze", lambda *a, **k: report)
    monkeypatch.setattr(executor.teams, "effective_mode_for_database", lambda *a: "ddl")
    monkeypatch.setattr(executor.targets, "get_credentials",
                        lambda tid, mode: ("queryhub_ddl", "pw"))
    monkeypatch.setattr(executor.replicas, "choose",
                        lambda *a: executor.replicas.Decision(route=None))
    monkeypatch.setattr(executor.cfg, "get_int", lambda k, d=None: d)
    monkeypatch.setattr(executor.cfg, "get_setting", lambda k, d=None: d)
    monkeypatch.setattr(executor.cfg, "target_ssl_kwargs", lambda host=None: {})
    monkeypatch.setattr(executor.row_limits, "effective_caps", lambda uid: (1000, 10 ** 6))
    monkeypatch.setattr(executor, "_super_role_for",
                        lambda *a: box.get("super_role", SUPER))
    monkeypatch.setattr(executor, "_team_role_for", lambda *a: box.get("team_role"))
    monkeypatch.setattr(executor, "_cancel_requested", lambda rid: False)
    monkeypatch.setattr(executor, "_build_application_name", lambda r: "queryhub-test")
    monkeypatch.setattr(executor.pg_types, "register_infinity_safe_loaders", lambda c: None)
    monkeypatch.setattr(executor, "_execute_main_statement", lambda *a, **k: _Result())
    monkeypatch.setattr(executor, "_finalize", lambda *a, **k: None)
    monkeypatch.setattr(executor, "_fail",
                        lambda client, request, msg, **k: box["failed"].append(msg))
    monkeypatch.setattr(executor.audit, "log_in", lambda *a, **k: None)

    class TxnCur:
        rowcount = 1

        def execute(self, sql, params=None):
            pass

    @contextlib.contextmanager
    def txn():
        yield TxnCur()
    monkeypatch.setattr(executor.db, "transaction", txn)
    monkeypatch.setattr(executor.db, "fetch_one",
                        lambda sql, params=None: {"status": "executing"})

    @contextlib.contextmanager
    def connect(host=None, port=None, **kw):
        box["options"].append(kw.get("options", ""))

        class Cur:
            def execute(self, sql, params=None):
                box["sql"].append(sql if isinstance(sql, str)
                                  else sql.as_string(None))

            def fetchone(self):
                return (4242,)

        class Conn:
            def add_notice_handler(self, h):
                pass

            def cursor(self):
                @contextlib.contextmanager
                def c():
                    yield Cur()
                return c()

            def commit(self):
                pass
        yield Conn()
    monkeypatch.setattr(executor.psycopg, "connect", connect)
    return box


def _run():
    executor._run({"id": 1, "query": "CREATE TABLE t (i int)", "target_server_id": 7,
                   "database_name": "ledger", "wants_result": False,
                   "result_format": "csv", "requester_slack_id": "U0EXAMPLE001",
                   "engine": "postgres", "required_tier": "ddl"}, None)


def _set_role_statements(box):
    return [s for s in box["sql"] if "ROLE" in s.upper() and s.upper().startswith("SET")]


def test_an_elevated_run_opens_the_connection_as_the_super_role(ddl_run):
    _run()
    assert ddl_run["failed"] == []
    assert ddl_run["options"] and f"-c role={SUPER}" in ddl_run["options"][0]
    assert _set_role_statements(ddl_run) == []


def test_a_role_name_that_cannot_go_into_options_keeps_set_role(ddl_run):
    ddl_run["super_role"] = "odd name"
    _run()
    assert "-c role=" not in ddl_run["options"][0]
    assert _set_role_statements(ddl_run) == ['SET LOCAL ROLE "odd name"'] or \
        _set_role_statements(ddl_run) == ['SET ROLE "odd name"']


def test_a_team_role_still_uses_set_role(ddl_run):
    ddl_run["super_role"] = None
    ddl_run["team_role"] = "team_ledger_ddl"
    _run()
    assert "-c role=" not in ddl_run["options"][0]
    assert len(_set_role_statements(ddl_run)) == 1
    assert "team_ledger_ddl" in _set_role_statements(ddl_run)[0]
