"""Read-only view of the principals, memberships and privileges of a target.

A super-admin opens it from the web tree ("Roles and grants"). It reads the
engine catalog with the target's READ-ONLY credential and never changes a
grant. The web page builds a GRANT or REVOKE statement from it, and that
statement goes through the normal submit and approval path as DDL.

Both engines return the same shapes, so the client renders one set of tables:

    principals:  {name, kind, login, sup, note, type, attributes}
    memberships: {role, member, grantor, admin}
    privileges:  {grantee, objectType, schema, object, column, privilege,
                  state, grantable, grantor}

`roles` keeps the old shape of the tree's Roles folder:
    {name, kind: 'user' | 'group', login, sup, note}

Each list has a row cap. A capped list sets its flag in `truncated` and adds a
note, so the page does not show a slice as the whole list.
"""
from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

from . import config as cfg
from . import targets

log = logging.getLogger(__name__)

APP_NAME = "queryhub-role-viewer"
TIMEOUT_SEC = 10
MAX_PRINCIPALS = 2000
MAX_MEMBERSHIPS = 5000
MAX_PRIVILEGES = 5000

ENGINES = ("postgres", "mssql")
UNSUPPORTED = "Roles and grants are not available for this engine."
NOTE_PG_DEFAULT_ACL = ("An object with default privileges is not in the list. "
                       "Its owner holds every privilege on it.")


def _cap_note(noun: str, cap: int) -> str:
    return f"The list shows only the first {cap} {noun}."


# ---------------------------------------------------------------------------
# SQL. Each read asks for one row more than the cap, so the code can tell a
# full list from a capped one.
# ---------------------------------------------------------------------------

PG_ROLES_SQL = (
    "SELECT rolname, rolsuper, rolcanlogin, rolreplication, rolinherit, "
    "       rolcreaterole, rolcreatedb, rolbypassrls, rolconnlimit, rolvaliduntil "
    "  FROM pg_catalog.pg_roles "
    " ORDER BY rolname "
    f" LIMIT {MAX_PRINCIPALS + 1}"
)

PG_MEMBERSHIPS_SQL = (
    "SELECT r.rolname AS role_name, m.rolname AS member_name, "
    "       g.rolname AS grantor_name, am.admin_option "
    "  FROM pg_catalog.pg_auth_members am "
    "  JOIN pg_catalog.pg_roles r ON r.oid = am.roleid "
    "  JOIN pg_catalog.pg_roles m ON m.oid = am.member "
    "  LEFT JOIN pg_catalog.pg_roles g ON g.oid = am.grantor "
    " ORDER BY r.rolname, m.rolname "
    f" LIMIT {MAX_MEMBERSHIPS + 1}"
)

# Table, view, sequence and schema privileges in the CURRENT database. A NULL
# ACL means the default privileges: aclexplode returns no row for it.
_PG_SYSTEM_SCHEMAS = ("n.nspname NOT IN ('pg_catalog', 'information_schema') "
                      "AND n.nspname NOT LIKE 'pg\\_toast%' "
                      "AND n.nspname NOT LIKE 'pg\\_temp%'")
PG_PRIVILEGES_SQL = (
    "SELECT * FROM ("
    "  SELECT CASE WHEN a.grantee = 0 THEN 'PUBLIC' "
    "              ELSE pg_catalog.pg_get_userbyid(a.grantee) END AS grantee, "
    "         CASE c.relkind WHEN 'r' THEN 'table' WHEN 'p' THEN 'table' "
    "              WHEN 'v' THEN 'view' WHEN 'm' THEN 'materialized view' "
    "              WHEN 'S' THEN 'sequence' WHEN 'f' THEN 'foreign table' "
    "              ELSE c.relkind::text END AS object_type, "
    "         n.nspname AS schema_name, c.relname AS object_name, "
    "         a.privilege_type, a.is_grantable, "
    "         pg_catalog.pg_get_userbyid(a.grantor) AS grantor "
    "    FROM pg_catalog.pg_class c "
    "    JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
    "   CROSS JOIN LATERAL pg_catalog.aclexplode(c.relacl) a "
    "   WHERE c.relacl IS NOT NULL AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f') "
    f"    AND {_PG_SYSTEM_SCHEMAS} "
    "  UNION ALL "
    "  SELECT CASE WHEN a.grantee = 0 THEN 'PUBLIC' "
    "              ELSE pg_catalog.pg_get_userbyid(a.grantee) END, "
    "         'schema', n.nspname, NULL, a.privilege_type, a.is_grantable, "
    "         pg_catalog.pg_get_userbyid(a.grantor) "
    "    FROM pg_catalog.pg_namespace n "
    "   CROSS JOIN LATERAL pg_catalog.aclexplode(n.nspacl) a "
    f"  WHERE n.nspacl IS NOT NULL AND {_PG_SYSTEM_SCHEMAS} "
    ") p "
    " ORDER BY grantee, schema_name, object_name NULLS FIRST, privilege_type "
    f" LIMIT {MAX_PRIVILEGES + 1}"
)

MSSQL_PRINCIPALS_SQL = (
    f"SELECT TOP {MAX_PRINCIPALS + 1} "
    "       p.name, p.type, p.type_desc, p.default_schema_name, p.is_fixed_role "
    "  FROM sys.database_principals p "
    " ORDER BY p.name"
)

MSSQL_MEMBERSHIPS_SQL = (
    f"SELECT TOP {MAX_MEMBERSHIPS + 1} "
    "       r.name AS role_name, m.name AS member_name "
    "  FROM sys.database_role_members rm "
    "  JOIN sys.database_principals r ON r.principal_id = rm.role_principal_id "
    "  JOIN sys.database_principals m ON m.principal_id = rm.member_principal_id "
    " ORDER BY r.name, m.name"
)

MSSQL_PERMISSIONS_SQL = (
    f"SELECT TOP {MAX_PRIVILEGES + 1} "
    "       pr.name AS grantee, dp.class, dp.class_desc, dp.permission_name, "
    "       dp.state_desc, "
    "       CASE dp.class WHEN 1 THEN OBJECT_SCHEMA_NAME(dp.major_id) "
    "                     WHEN 3 THEN SCHEMA_NAME(dp.major_id) END AS schema_name, "
    "       CASE dp.class WHEN 1 THEN OBJECT_NAME(dp.major_id) END AS object_name, "
    "       CASE WHEN dp.class = 1 AND dp.minor_id > 0 "
    "            THEN COL_NAME(dp.major_id, dp.minor_id) END AS column_name, "
    "       o.type_desc AS object_type, g.name AS grantor "
    "  FROM sys.database_permissions dp "
    "  JOIN sys.database_principals pr ON pr.principal_id = dp.grantee_principal_id "
    "  LEFT JOIN sys.objects o ON dp.class = 1 AND o.object_id = dp.major_id "
    "  LEFT JOIN sys.database_principals g ON g.principal_id = dp.grantor_principal_id "
    " ORDER BY pr.name, dp.class_desc, schema_name, object_name, dp.permission_name"
)

# sys.database_principals.type values that are roles, not users.
_MSSQL_ROLE_TYPES = {"R", "A"}


# ---------------------------------------------------------------------------
# Connections (the session_viewer recipe: RO login, short timeout)
# ---------------------------------------------------------------------------

def _connect_pg(target: Any, user: str, password: str, database: str) -> Any:
    import psycopg

    return psycopg.connect(
        host=target.host,
        port=target.port,
        dbname=database,
        user=user,
        password=password,
        connect_timeout=8,
        **cfg.target_ssl_kwargs(target.host),
        application_name=APP_NAME,
        options=(f"-c statement_timeout={TIMEOUT_SEC * 1000} "
                 "-c default_transaction_read_only=on"),
    )


def _connect_mssql(target: Any, user: str, password: str, database: str) -> Any:
    """read_only=False for the reason in session_viewer._connect_mssql: an AG
    listener would route a read-only intent to a secondary. The RO login
    still cannot write."""
    from . import mssql_exec

    return mssql_exec.connect(
        target.host, target.port, database, user, password,
        timeout_sec=TIMEOUT_SEC, read_only=False, app_name=APP_NAME)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _column_names(description: Sequence[Any]) -> list[str]:
    return [getattr(d, "name", None) or d[0] for d in description]


def _rows(cur: Any, sql: str) -> list[dict[str, Any]]:
    cur.execute(sql)
    names = _column_names(cur.description or [])
    return [dict(zip(names, row)) for row in cur.fetchall()]


def _capped(rows: list[Any], cap: int) -> tuple[list[Any], bool]:
    if len(rows) > cap:
        return rows[:cap], True
    return rows, False


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.isoformat()
        return value.astimezone(timezone.utc).isoformat()
    return str(value)


def engine_of(target: Any) -> str:
    return (getattr(target, "engine", None) or "postgres").lower()


def tree_roles(principals: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The old response shape of GET /connections/{conn}/roles."""
    return [{"name": p["name"], "kind": "user" if p["login"] else "group",
             "login": p["login"], "sup": p["sup"], "note": p["note"]}
            for p in principals]


# ---------------------------------------------------------------------------
# Normalization
# ---------------------------------------------------------------------------

def pg_principal(row: Mapping[str, Any]) -> dict[str, Any]:
    sup, login, repl = (bool(row.get("rolsuper")), bool(row.get("rolcanlogin")),
                        bool(row.get("rolreplication")))
    attrs: list[str] = []
    if sup:
        attrs.append("superuser")
    if login:
        attrs.append("login")
    if repl:
        attrs.append("replication")
    if row.get("rolcreaterole"):
        attrs.append("create role")
    if row.get("rolcreatedb"):
        attrs.append("create database")
    if row.get("rolbypassrls"):
        attrs.append("bypass RLS")
    if row.get("rolinherit") is False:
        attrs.append("no inherit")
    limit = row.get("rolconnlimit")
    if limit is not None and int(limit) >= 0:
        attrs.append(f"connection limit {int(limit)}")
    until = _iso(row.get("rolvaliduntil"))
    if until:
        attrs.append(f"valid until {until}")
    note = ("superuser" if sup else "replication" if repl
            else "login" if login else "group")
    return {"name": row["rolname"], "kind": "user" if login else "role",
            "login": login, "sup": sup, "note": note,
            "type": "login role" if login else "group role", "attributes": attrs}


def pg_membership(row: Mapping[str, Any]) -> dict[str, Any]:
    return {"role": row["role_name"], "member": row["member_name"],
            "grantor": row.get("grantor_name"), "admin": bool(row.get("admin_option"))}


def pg_privilege(row: Mapping[str, Any]) -> dict[str, Any]:
    return {"grantee": row["grantee"], "objectType": row.get("object_type"),
            "schema": row.get("schema_name"), "object": row.get("object_name"),
            "column": None, "privilege": row.get("privilege_type"),
            "state": "GRANT", "grantable": bool(row.get("is_grantable")),
            "grantor": row.get("grantor")}


def mssql_principal(row: Mapping[str, Any], owners: set[str]) -> dict[str, Any]:
    name = row["name"]
    code = str(row.get("type") or "").strip().upper()
    is_role = code in _MSSQL_ROLE_TYPES
    sup = name == "dbo" or name in owners
    attrs: list[str] = []
    if row.get("is_fixed_role"):
        attrs.append("fixed role")
    if row.get("default_schema_name"):
        attrs.append(f"default schema {row['default_schema_name']}")
    if name in owners:
        attrs.append("db_owner member")
    type_desc = str(row.get("type_desc") or "").replace("_", " ").lower()
    note = "owner" if sup else ("role" if is_role else type_desc or "user")
    return {"name": name, "kind": "role" if is_role else "user",
            "login": not is_role, "sup": sup, "note": note,
            "type": type_desc or None, "attributes": attrs}


def mssql_membership(row: Mapping[str, Any]) -> dict[str, Any]:
    return {"role": row["role_name"], "member": row["member_name"],
            "grantor": None, "admin": False}


def mssql_privilege(row: Mapping[str, Any]) -> dict[str, Any]:
    cls = row.get("class")
    otype: str | None
    if cls == 0:
        otype = "database"
    elif cls == 1:
        otype = str(row.get("object_type") or "object").replace("_", " ").lower()
    elif cls == 3:
        otype = "schema"
    else:
        otype = str(row.get("class_desc") or "").replace("_", " ").lower() or None
    state = str(row.get("state_desc") or "").upper()
    return {"grantee": row["grantee"], "objectType": otype,
            "schema": row.get("schema_name"), "object": row.get("object_name"),
            "column": row.get("column_name"), "privilege": row.get("permission_name"),
            "state": "DENY" if state == "DENY" else "GRANT",
            "grantable": state == "GRANT_WITH_GRANT_OPTION",
            "grantor": row.get("grantor")}


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------

def read_postgres(cur: Any, detail: bool) -> dict[str, Any]:
    notes: list[str] = []
    roles, cut_p = _capped(_rows(cur, PG_ROLES_SQL), MAX_PRINCIPALS)
    principals = [pg_principal(r) for r in roles]
    memberships: list[dict[str, Any]] = []
    privileges: list[dict[str, Any]] = []
    cut_m = cut_v = False
    if detail:
        rows, cut_m = _capped(_rows(cur, PG_MEMBERSHIPS_SQL), MAX_MEMBERSHIPS)
        memberships = [pg_membership(r) for r in rows]
        rows, cut_v = _capped(_rows(cur, PG_PRIVILEGES_SQL), MAX_PRIVILEGES)
        privileges = [pg_privilege(r) for r in rows]
        notes.append(NOTE_PG_DEFAULT_ACL)
    return {"principals": principals, "memberships": memberships,
            "privileges": privileges, "notes": notes,
            "truncated": {"principals": cut_p, "memberships": cut_m,
                          "privileges": cut_v}}


def read_mssql(cur: Any, detail: bool) -> dict[str, Any]:
    rows, cut_p = _capped(_rows(cur, MSSQL_PRINCIPALS_SQL), MAX_PRINCIPALS)
    # The members of db_owner are the owners of the database. The tree shows
    # them like a PostgreSQL superuser, so the membership read always runs.
    mrows, cut_m = _capped(_rows(cur, MSSQL_MEMBERSHIPS_SQL), MAX_MEMBERSHIPS)
    owners = {r["member_name"] for r in mrows if r.get("role_name") == "db_owner"}
    principals = [mssql_principal(r, owners) for r in rows]
    memberships: list[dict[str, Any]] = []
    privileges: list[dict[str, Any]] = []
    cut_v = False
    if detail:
        memberships = [mssql_membership(r) for r in mrows]
        vrows, cut_v = _capped(_rows(cur, MSSQL_PERMISSIONS_SQL), MAX_PRIVILEGES)
        privileges = [mssql_privilege(r) for r in vrows]
    else:
        cut_m = False
    return {"principals": principals, "memberships": memberships,
            "privileges": privileges, "notes": [],
            "truncated": {"principals": cut_p, "memberships": cut_m,
                          "privileges": cut_v}}


def fetch(target: Any, database: str, detail: bool = True) -> dict[str, Any]:
    """Read the principals of `target` and, with `detail`, the memberships and
    the privileges in `database`, with the RO login.

    Raises ValueError for an engine without this view, LookupError when the
    RO credential is missing, and the driver's own error when the target is
    unreachable. The caller maps each one to an HTTP status."""
    engine = engine_of(target)
    if engine not in ENGINES:
        raise ValueError(UNSUPPORTED)
    user, password = targets.get_credentials(target.id, "ro")
    fetched_at = datetime.now(timezone.utc).isoformat()

    if engine == "postgres":
        with _connect_pg(target, user, password, database) as conn:
            with conn.cursor() as cur:
                out = read_postgres(cur, detail)
            conn.rollback()
    else:
        conn = _connect_mssql(target, user, password, database)
        try:
            cur = conn.cursor()
            try:
                out = read_mssql(cur, detail)
            finally:
                cur.close()
            conn.rollback()
        finally:
            conn.close()

    cut = out["truncated"]
    for key, cap in (("principals", MAX_PRINCIPALS), ("memberships", MAX_MEMBERSHIPS),
                     ("privileges", MAX_PRIVILEGES)):
        if cut[key]:
            out["notes"].append(_cap_note(key, cap))
    out.update({"engine": engine, "database": database, "fetchedAt": fetched_at,
                "roles": tree_roles(out["principals"])})
    return out
