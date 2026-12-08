"""Owner roles that the super-admin DDL path cannot enter, and their grants.

A super-admin DDL request runs as the ddl login. The executor enters the
target's `super_ddl_role` with `SET LOCAL ROLE`. A script can then run
`SET ROLE <owner>`, for example to change an object as its owner. PostgreSQL
checks that step against the SESSION user (the ddl login), not the current
role. PostgreSQL 16+ follows a chain of SET options, so one grant per owner
role is enough:

    GRANT <owner> TO <super_ddl_role> WITH INHERIT FALSE, SET TRUE

The chain is then: ddl login -> super_ddl_role -> owner. INHERIT FALSE keeps
the grant inert until a session enters the role. This is the same rule as the
membership of the ddl login in the super role (docs/OPERATIONS.md,
"Super-admin elevation").

The sync step (scripts/sync_superadmin_owner_roles.py) reads, on each target:
the roles that own a database, a schema, a relation or a function. It keeps
the roles whose SET option the ddl login does not have. System roles and
superusers stay out: nobody can grant them. bot_config
`superadmin_owner_grant_sync` then decides what happens:

- `off`: nothing.
- `report` (default): DM the admins the list. Change nothing.
- `apply`: grant each role in one transaction per target, check the grant
  with `pg_has_role(session_user, role, 'SET')`, write one audit_log row, and
  DM the admins the result.
"""
from __future__ import annotations

import contextlib
import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import psycopg
from psycopg import sql as pgsql
from psycopg.rows import dict_row

from . import audit, db
from . import config as cfg

log = logging.getLogger(__name__)

MODES = ("off", "report", "apply")
DEFAULT_MODE = "report"
LOCK_KEYS = (0x51480000, 0x4F574E52)  # "QH" / "OWNR"
AUDIT_ACTION = "superadmin_owner_roles_granted"
SCRIPT = "scripts/sync_superadmin_owner_roles.py"

# Platform roles. Nobody can grant them, and an elevated session never needs
# to enter them: AWS (rds*), Huawei (rdsAdmin), Azure, Google, PostgreSQL.
SYSTEM_ROLE_PATTERN = r"^(pg_|rds|azure_|cloudsql)"

# Databases that the platform keeps for itself. A login cannot connect to them.
SKIPPED_DATABASES = frozenset({"rdsadmin"})

OWNERS_SQL = f"""
WITH o AS (
  SELECT 'database' AS kind, datdba AS owner
    FROM pg_database WHERE datname = current_database()
  UNION ALL
  SELECT 'schema', nspowner FROM pg_namespace
   WHERE nspname !~ '^pg_' AND nspname <> 'information_schema'
  UNION ALL
  SELECT 'relation', c.relowner FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
   WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
     AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f')
  UNION ALL
  SELECT 'function', p.proowner FROM pg_proc p
    JOIN pg_namespace n ON n.oid = p.pronamespace
   WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema')
SELECT r.rolname AS role,
       r.rolsuper AS superuser,
       pg_has_role(session_user, r.oid, 'SET') AS can_set,
       r.rolname ~* '{SYSTEM_ROLE_PATTERN}' AS system_role
  FROM o JOIN pg_roles r ON r.oid = o.owner
 GROUP BY r.rolname, r.rolsuper, r.oid
"""

DATABASES_SQL = (
    "SELECT datname FROM pg_database "
    "WHERE NOT datistemplate AND datallowconn ORDER BY 1")

TARGETS_SQL = (
    "SELECT * FROM target_servers "
    " WHERE engine = 'postgres' AND enabled AND deleted_at IS NULL "
    "   AND super_ddl_role IS NOT NULL AND replica_of IS NULL "
    " ORDER BY alias")

_SET_ROLE_DENIED = re.compile(
    r'permission denied to set role "((?:[^"]|"")+)"', re.IGNORECASE)


# --- pure helpers -------------------------------------------------------------

def mode() -> str:
    """The bot_config switch. An unknown value counts as `report`, so a typo
    never grants anything."""
    raw = (cfg.get_setting("superadmin_owner_grant_sync", DEFAULT_MODE)
           or DEFAULT_MODE).strip().lower()
    return raw if raw in MODES else DEFAULT_MODE


def missing_roles(rows: list[dict]) -> set[str]:
    """Owner roles from OWNERS_SQL rows that the ddl login cannot SET.
    System roles and superusers stay out."""
    return {r["role"] for r in rows
            if not (r["system_role"] or r["superuser"] or r["can_set"])}


def set_role_denied(message: str) -> str | None:
    """The role name in a PostgreSQL 'permission denied to set role "X"'
    error, or None for any other error."""
    m = _SET_ROLE_DENIED.search(message or "")
    return m.group(1).replace('""', '"') if m else None


def owner_grant_hint(role: str, super_role: str) -> str:
    """The sentence that the executor adds to a failed elevated DDL run."""
    return (f'QueryHub cannot enter the role "{role}". The elevated role '
            f'"{super_role}" has no grant on it. An admin can add the grant '
            f"with {SCRIPT}.")


def grant_statement(role: str, super_role: str) -> pgsql.Composed:
    return pgsql.SQL(
        "GRANT {} TO {} WITH INHERIT FALSE, SET TRUE").format(
            pgsql.Identifier(role), pgsql.Identifier(super_role))


@dataclass
class TargetResult:
    target_id: int
    alias: str
    missing: list[str] = field(default_factory=list)
    granted: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)
    unreadable: dict[str, str] = field(default_factory=dict)
    error: str | None = None

    def as_audit(self) -> dict:
        out: dict[str, Any] = {"target_id": self.target_id, "alias": self.alias,
                               "granted": self.granted}
        if self.failed:
            out["failed"] = self.failed
        return out


def report_text(results: list[TargetResult], applied: bool) -> str | None:
    """The admin DM, or None when there is nothing to say."""
    if applied:
        done = [r for r in results if r.granted]
        # A target that could not be read at all is the connection health
        # check's news, not this one's. Only a failed grant is reported here.
        bad = [r for r in results if r.failed or (r.error and r.missing)]
        if not done and not bad:
            return None
        n = sum(len(r.granted) for r in done)
        lines = [f":key: *Owner role grants: {n} granted on {len(done)} "
                 f"connection(s)*"]
        lines += [f"• `{r.alias}`: {', '.join(r.granted)}" for r in done]
        if bad:
            lines.append("*Not granted:*")
            for r in bad:
                if r.error and r.missing:
                    lines.append(f"• `{r.alias}`: {r.error}")
                for role, why in sorted(r.failed.items()):
                    lines.append(f"• `{r.alias}` {role}: {why}")
        return "\n".join(lines)
    todo = [r for r in results if r.missing]
    if not todo:
        return None
    n = sum(len(r.missing) for r in todo)
    lines = [f":key: *Owner roles that super-admin DDL cannot enter: {n} on "
             f"{len(todo)} connection(s)*"]
    lines += [f"• `{r.alias}`: {', '.join(r.missing)}" for r in todo]
    lines.append(
        "A super-admin DDL script that runs SET ROLE to one of these roles "
        "fails. To grant them, set bot_config superadmin_owner_grant_sync to "
        f"apply, or run {SCRIPT} --commit while it is apply.")
    return "\n".join(lines)


# --- target I/O ---------------------------------------------------------------

def _err(e: Exception, limit: int) -> str:
    """One line: a PostgreSQL error can carry a DETAIL line."""
    return f"{type(e).__name__}: {' '.join(str(e).split())[:limit]}"


def _connect(row: dict, dbname: str, *, read_only: bool) -> psycopg.Connection:
    from .secrets_providers import resolve_credentials

    user, password = resolve_credentials(row, "ddl")
    conn = psycopg.connect(
        host=row["host"], port=row["port"], dbname=dbname, user=user,
        password=password, connect_timeout=10, autocommit=False,
        application_name="queryhub-owner-role-sync",
        **cfg.target_ssl_kwargs(row["host"]))
    conn.read_only = read_only
    return conn


def survey(row: dict) -> TargetResult:
    """Read the owner roles of every database on one target. Read only: each
    transaction is rolled back."""
    res = TargetResult(row["id"], row["alias"])
    found: set[str] = set()
    try:
        with _connect(row, row.get("default_database") or "postgres",
                      read_only=True) as conn:
            conn.execute("SET LOCAL statement_timeout = '15s'")
            dbs = [r[0] for r in conn.execute(DATABASES_SQL).fetchall()]
            conn.rollback()
    except Exception as e:  # noqa: BLE001 -- one target never stops the run
        res.error = _err(e, 200)
        return res
    for name in dbs:
        if name in SKIPPED_DATABASES:
            continue
        try:
            with _connect(row, name, read_only=True) as conn:
                conn.execute("SET LOCAL statement_timeout = '15s'")
                cur = conn.cursor(row_factory=dict_row)
                found |= missing_roles(cur.execute(OWNERS_SQL).fetchall())
                conn.rollback()
        except Exception as e:  # noqa: BLE001
            res.unreadable[name] = _err(e, 160)
    res.missing = sorted(found)
    return res


def grant(row: dict, res: TargetResult) -> None:
    """Grant each missing role on one target, in one transaction. Each role has
    its own savepoint: a role whose grant or check fails is rolled back alone,
    and the others commit."""
    super_role = row["super_ddl_role"]
    try:
        with _connect(row, row.get("default_database") or "postgres",
                      read_only=False) as conn:
            cur = conn.cursor()
            cur.execute("SET LOCAL statement_timeout = '15s'")
            cur.execute("SET LOCAL lock_timeout = '5s'")
            cur.execute(pgsql.SQL("SET LOCAL ROLE {}").format(
                pgsql.Identifier(super_role)))
            for role in res.missing:
                cur.execute("SAVEPOINT owner_grant")
                try:
                    cur.execute(grant_statement(role, super_role))
                    cur.execute("SELECT pg_has_role(session_user, %s, 'SET')",
                                (role,))
                    row_ok = cur.fetchone()
                    if not (row_ok and row_ok[0]):
                        raise RuntimeError("the grant did not give SET")
                    cur.execute("RELEASE SAVEPOINT owner_grant")
                    res.granted.append(role)
                except Exception as e:  # noqa: BLE001
                    cur.execute("ROLLBACK TO SAVEPOINT owner_grant")
                    res.failed[role] = _err(e, 160)
            conn.commit()
    except Exception as e:  # noqa: BLE001
        res.granted.clear()
        res.error = _err(e, 200)


def targets(alias: str | None = None) -> list[dict]:
    """Enabled Postgres primaries with a super role. The bot's own metadata
    database is never in the list."""
    from .grants import control_plane_target_ids

    skip = control_plane_target_ids()
    rows = [r for r in db.fetch_all(TARGETS_SQL) if r["id"] not in skip]
    if alias:
        rows = [r for r in rows if r["alias"] == alias]
    return rows


def write_audit(results: list[TargetResult]) -> bool:
    """One audit_log row for a run that granted at least one role."""
    done = [r for r in results if r.granted or r.failed or r.error]
    if not any(r.granted for r in done):
        return False
    with db.transaction() as cur:
        audit.log_in(cur, None, None, "owner-role-sync", AUDIT_ACTION, {
            "statement": "GRANT <owner> TO <super_ddl_role> "
                         "WITH INHERIT FALSE, SET TRUE",
            "granted": sum(len(r.granted) for r in done),
            "results": [r.as_audit() for r in done]})
    return True


@contextlib.contextmanager
def run_lock() -> Iterator[bool]:
    """Hold the run's advisory lock, or say that another run holds it."""
    with db.connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_try_advisory_lock(%s::int, %s::int) AS held",
                        LOCK_KEYS)
            row = cur.fetchone()
        conn.commit()
        held = bool(row and row["held"])
        try:
            yield held
        finally:
            if held:
                try:
                    with conn.cursor() as cur:
                        cur.execute("SELECT pg_advisory_unlock(%s::int, %s::int)",
                                    LOCK_KEYS)
                    conn.commit()
                except Exception:  # noqa: BLE001 -- it ends with the session
                    log.warning("could not release the owner-role sync lock",
                                exc_info=True)
