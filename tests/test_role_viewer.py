"""Roles and grants viewer (row 9.8), server side.

Nothing here reaches a database. The connections and cursors are fakes that
answer each viewer statement with fixed rows.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi import HTTPException

from queryhub import role_viewer as rv, targets
from queryhub.web import routes_data as rd

SUPER = {"sub": "U0EXAMPLE001", "name": "Super Admin"}
DBA = {"sub": "U0EXAMPLE002", "name": "Scoped Dba"}
T0 = datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc)


def _target(engine: str = "postgres") -> targets.TargetServer:
    return targets.TargetServer(
        id=42, alias="prod-beta", host="db.example.internal", port=5432,
        default_database="ledger", username="reader", enabled=True, notes=None,
        engine=engine, engine_config={}, ai_allowed=True, mcp_allowed=True)


class FakeCursor:
    def __init__(self, answers: dict[str, tuple[list[str], list[tuple]]]):
        self.answers = answers
        self.sql: list[str] = []
        self.description: list[tuple] | None = None
        self._rows: list[tuple] = []

    def execute(self, sql, params=None):
        self.sql.append(sql)
        cols, rows = self.answers[sql]
        self.description = [(c,) for c in cols]
        self._rows = rows

    def fetchall(self):
        return list(self._rows)

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeConn:
    def __init__(self, cur: FakeCursor):
        self.cur = cur
        self.rolled_back = False
        self.closed = False

    def cursor(self):
        return self.cur

    def rollback(self):
        self.rolled_back = True

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


PG_ROLE_COLS = ["rolname", "rolsuper", "rolcanlogin", "rolreplication", "rolinherit",
                "rolcreaterole", "rolcreatedb", "rolbypassrls", "rolconnlimit",
                "rolvaliduntil"]
PG_MEM_COLS = ["role_name", "member_name", "grantor_name", "admin_option"]
PG_PRIV_COLS = ["grantee", "object_type", "schema_name", "object_name",
                "privilege_type", "is_grantable", "grantor"]


def _pg_role(name, sup=False, login=True, repl=False, **kw):
    return (name, sup, login, repl, kw.get("inherit", True), kw.get("createrole", False),
            kw.get("createdb", False), False, kw.get("connlimit", -1), kw.get("until"))


def _pg_answers(roles, members=(), privs=()):
    return {rv.PG_ROLES_SQL: (PG_ROLE_COLS, list(roles)),
            rv.PG_MEMBERSHIPS_SQL: (PG_MEM_COLS, list(members)),
            rv.PG_PRIVILEGES_SQL: (PG_PRIV_COLS, list(privs))}


MS_PRIN_COLS = ["name", "type", "type_desc", "default_schema_name", "is_fixed_role"]
MS_MEM_COLS = ["role_name", "member_name"]
MS_PERM_COLS = ["grantee", "class", "class_desc", "permission_name", "state_desc",
                "schema_name", "object_name", "column_name", "object_type", "grantor"]


def _ms_answers(principals, members=(), perms=()):
    return {rv.MSSQL_PRINCIPALS_SQL: (MS_PRIN_COLS, list(principals)),
            rv.MSSQL_MEMBERSHIPS_SQL: (MS_MEM_COLS, list(members)),
            rv.MSSQL_PERMISSIONS_SQL: (MS_PERM_COLS, list(perms))}


@pytest.fixture
def wired(monkeypatch):
    """fetch() with fake credentials and a fake connection per engine."""
    st: dict = {"cur": None, "conn": None, "engine": None}
    monkeypatch.setattr(rv.targets, "get_credentials",
                        lambda tid, mode: ("reader_ro", "pw") if mode == "ro"
                        else pytest.fail("the viewer must use the RO login"))

    def _conn(engine):
        def make(target, user, password, database):
            st["engine"] = engine
            st["login"] = (user, database)
            st["conn"] = FakeConn(st["cur"])
            return st["conn"]
        return make

    monkeypatch.setattr(rv, "_connect_pg", _conn("postgres"))
    monkeypatch.setattr(rv, "_connect_mssql", _conn("mssql"))
    return st


# ---------------------------------------------------------------------------
# Engine dispatch and normalization
# ---------------------------------------------------------------------------

def test_postgres_detail_reads_roles_memberships_and_privileges(wired):
    wired["cur"] = FakeCursor(_pg_answers(
        [_pg_role("app_rw", connlimit=20), _pg_role("dba_admin", sup=True),
         _pg_role("readers", login=False, createdb=True, until=T0)],
        [("readers", "app_rw", "dba_admin", True)],
        [("readers", "table", "sales", "orders", "SELECT", False, "dba_admin"),
         ("PUBLIC", "schema", "sales", None, "USAGE", False, "dba_admin")]))
    out = rv.fetch(_target(), "ledger")

    assert wired["engine"] == "postgres" and wired["login"] == ("reader_ro", "ledger")
    assert wired["conn"].rolled_back
    assert out["engine"] == "postgres" and out["database"] == "ledger"
    p = {x["name"]: x for x in out["principals"]}
    assert p["app_rw"]["attributes"] == ["login", "connection limit 20"]
    assert p["dba_admin"]["sup"] is True and p["dba_admin"]["note"] == "superuser"
    assert p["readers"]["kind"] == "role" and p["readers"]["login"] is False
    assert p["readers"]["attributes"] == ["create database", f"valid until {T0.isoformat()}"]
    # The tree keeps its old shape: a role without login is a "group".
    assert out["roles"][2] == {"name": "readers", "kind": "group", "login": False,
                               "sup": False, "note": "group"}
    assert out["memberships"] == [{"role": "readers", "member": "app_rw",
                                   "grantor": "dba_admin", "admin": True}]
    assert out["privileges"][1] == {
        "grantee": "PUBLIC", "objectType": "schema", "schema": "sales", "object": None,
        "column": None, "privilege": "USAGE", "state": "GRANT", "grantable": False,
        "grantor": "dba_admin"}
    assert out["notes"] == [rv.NOTE_PG_DEFAULT_ACL]
    assert out["truncated"] == {"principals": False, "memberships": False,
                                "privileges": False}


def test_postgres_without_detail_runs_one_query(wired):
    wired["cur"] = FakeCursor(_pg_answers([_pg_role("app_rw")]))
    out = rv.fetch(_target(), "ledger", detail=False)
    assert wired["cur"].sql == [rv.PG_ROLES_SQL]
    assert out["memberships"] == [] and out["privileges"] == []
    assert [r["name"] for r in out["roles"]] == ["app_rw"]


def test_sql_server_reads_principals_members_and_permissions(wired):
    wired["cur"] = FakeCursor(_ms_answers(
        [("app_user", "S", "SQL_USER", "dbo", False),
         ("db_owner", "R", "DATABASE_ROLE", None, True),
         ("dbo", "S", "SQL_USER", "dbo", False),
         ("ops_user", "U", "WINDOWS_USER", "dbo", False),
         ("reporting", "R", "DATABASE_ROLE", None, False)],
        [("db_owner", "ops_user"), ("reporting", "app_user")],
        [("reporting", 1, "OBJECT_OR_COLUMN", "SELECT", "GRANT_WITH_GRANT_OPTION",
          "Sales", "Order Lines", None, "USER_TABLE", "dbo"),
         ("app_user", 3, "SCHEMA", "UPDATE", "DENY", "Sales", None, None, None, "dbo"),
         ("app_user", 0, "DATABASE", "CONNECT", "GRANT", None, None, None, None, "dbo")]))
    out = rv.fetch(_target("mssql"), "sales")

    assert wired["engine"] == "mssql"
    assert wired["conn"].closed and wired["conn"].rolled_back
    p = {x["name"]: x for x in out["principals"]}
    assert p["reporting"]["kind"] == "role" and p["reporting"]["login"] is False
    assert p["db_owner"]["attributes"] == ["fixed role"]
    # dbo and the db_owner members are the owners of the database.
    assert p["dbo"]["sup"] is True and p["ops_user"]["sup"] is True
    assert "db_owner member" in p["ops_user"]["attributes"]
    assert p["app_user"]["sup"] is False and p["app_user"]["type"] == "sql user"
    assert out["memberships"][1] == {"role": "reporting", "member": "app_user",
                                     "grantor": None, "admin": False}
    v = out["privileges"]
    assert v[0]["objectType"] == "user table" and v[0]["object"] == "Order Lines"
    assert v[0]["state"] == "GRANT" and v[0]["grantable"] is True
    assert v[1]["objectType"] == "schema" and v[1]["state"] == "DENY"
    assert v[2]["objectType"] == "database" and v[2]["grantable"] is False


def test_caps_cut_the_list_and_say_so(wired, monkeypatch):
    monkeypatch.setattr(rv, "MAX_PRIVILEGES", 2)
    wired["cur"] = FakeCursor(_pg_answers(
        [_pg_role("a")], [],
        [("a", "table", "s", f"t{i}", "SELECT", False, "a") for i in range(3)]))
    out = rv.fetch(_target(), "ledger")
    assert len(out["privileges"]) == 2
    assert out["truncated"]["privileges"] is True
    assert out["truncated"]["principals"] is False
    assert rv._cap_note("privileges", 2) in out["notes"]


def test_every_read_asks_for_one_row_more_than_its_cap():
    assert f"LIMIT {rv.MAX_PRINCIPALS + 1}" in rv.PG_ROLES_SQL
    assert f"LIMIT {rv.MAX_MEMBERSHIPS + 1}" in rv.PG_MEMBERSHIPS_SQL
    assert f"LIMIT {rv.MAX_PRIVILEGES + 1}" in rv.PG_PRIVILEGES_SQL
    assert f"TOP {rv.MAX_PRINCIPALS + 1}" in rv.MSSQL_PRINCIPALS_SQL
    assert f"TOP {rv.MAX_PRIVILEGES + 1}" in rv.MSSQL_PERMISSIONS_SQL


@pytest.mark.parametrize("engine", ["clickhouse", "athena"])
def test_an_unsupported_engine_is_refused_before_a_connection(wired, engine):
    with pytest.raises(ValueError, match="not available for this engine"):
        rv.fetch(_target(engine), "default")
    assert wired["conn"] is None


# ---------------------------------------------------------------------------
# Route
# ---------------------------------------------------------------------------

class FakeTxn:
    def __enter__(self):
        return object()

    def __exit__(self, *a):
        return False


@pytest.fixture
def route(monkeypatch):
    st: dict = {"super": True, "audit": [], "target": _target(), "fetch": [],
                "error": None}
    monkeypatch.setattr(rd.deps, "require_whitelisted", lambda claims: None)
    monkeypatch.setattr(rd.admins, "is_super_admin", lambda uid: st["super"])
    monkeypatch.setattr(rd, "_target_by_alias",
                        lambda alias: st["target"] if alias == "prod-beta" else None)

    def _fetch(target, database, detail=True):
        st["fetch"].append((database, detail))
        if st["error"] is not None:
            raise st["error"]
        return {"engine": "postgres", "database": database, "fetchedAt": "x",
                "principals": [{"name": "a"}, {"name": "b"}],
                "memberships": [{"role": "b", "member": "a"}] if detail else [],
                "privileges": [], "notes": [], "truncated": {},
                "roles": [{"name": "a"}, {"name": "b"}]}

    monkeypatch.setattr(rd.role_viewer, "fetch", _fetch)
    monkeypatch.setattr(rd.db, "transaction", lambda: FakeTxn())
    monkeypatch.setattr(rd.audit, "log_in",
                        lambda cur, rid, uid, name, action, details=None:
                        st["audit"].append((uid, action, details)))
    return st


def test_the_tree_read_keeps_the_old_shape_and_is_audited(route):
    out = rd.connection_roles("prod-beta", claims=SUPER)
    assert out == {"roles": [{"name": "a"}, {"name": "b"}]}
    assert route["fetch"] == [("ledger", False)]
    assert route["audit"] == [(SUPER["sub"], "target_roles_viewed",
                               {"target_id": 42, "database": "ledger", "detail": False,
                                "principals": 2, "memberships": 0, "privileges": 0})]


def test_the_detail_read_passes_the_database_and_is_audited(route):
    out = rd.connection_roles("prod-beta", database="billing", detail=True, claims=SUPER)
    assert route["fetch"] == [("billing", True)]
    assert out["memberships"] == [{"role": "b", "member": "a"}]
    assert route["audit"][0][2]["detail"] is True
    assert route["audit"][0][2]["memberships"] == 1


def test_a_non_super_admin_gets_403_and_nothing_is_read(route):
    route["super"] = False
    with pytest.raises(HTTPException) as e:
        rd.connection_roles("prod-beta", detail=True, claims=DBA)
    assert e.value.status_code == 403
    assert route["fetch"] == [] and route["audit"] == []


def test_an_unknown_connection_is_404(route):
    with pytest.raises(HTTPException) as e:
        rd.connection_roles("nope", claims=SUPER)
    assert e.value.status_code == 404
    assert route["audit"] == []


@pytest.mark.parametrize("engine", ["clickhouse", "athena"])
def test_an_unsupported_engine_is_501_with_a_message(route, engine):
    route["target"] = _target(engine)
    with pytest.raises(HTTPException) as e:
        rd.connection_roles("prod-beta", detail=True, claims=SUPER)
    assert e.value.status_code == 501
    assert e.value.detail["code"] == "unsupported"
    assert route["fetch"] == [] and route["audit"] == []


def test_sql_server_is_read_not_refused(route):
    route["target"] = _target("mssql")
    rd.connection_roles("prod-beta", detail=True, claims=SUPER)
    assert route["fetch"] == [("ledger", True)]


def test_a_missing_read_login_or_an_unreachable_target_is_503(route):
    for err in (LookupError("no ro"), OSError("connection refused")):
        route["error"] = err
        with pytest.raises(HTTPException) as e:
            rd.connection_roles("prod-beta", claims=SUPER)
        assert e.value.status_code == 503
    assert route["audit"] == []
