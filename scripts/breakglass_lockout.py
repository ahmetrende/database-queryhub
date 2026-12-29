#!/usr/bin/env python3
"""Break glass: shut every QueryHub database login out of the whole fleet.

One command, for the hour when you suspect the bot's credentials are in the
wrong hands. On every enabled target it does three things to each QueryHub
login, in this order and for a reason:

  1. NOLOGIN      stops NEW connections. First, because anything else leaves a
                  window in which a client reconnects behind you.
  2. new password invalidates the leaked secret itself. A NOLOGIN role can be
                  flipped back by anyone who can run ALTER ROLE; the password
                  is what the attacker actually holds.
  3. terminate    kills the sessions already open. Last, because a session
                  killed before step 1 simply reconnects.

The new passwords are RANDOM AND NOT STORED. That is the point: the goal is to
sever access, not to rotate it. Recovery is a deliberate act — set fresh
credentials on the targets and write them back into `target_servers` through
the normal admin path.

ClickHouse has no NOLOGIN and no command that ends a session. There, step 1 is
HOST NONE in the same statement as step 2. Step 3 is a quota and KILL QUERY. The
quota stops a session that is already open: it refuses the next read of a table.
The grants stay. An Athena target has no database login, so the script reports
it as failed: disable the AWS key or the IAM role of the bot instead.

What it does NOT touch: the application's own logins, the operator's personal
accounts, and anything on a target QueryHub does not manage. Only the three
logins named on each `target_servers` row.

Usage
-----
    # look, change nothing (default)
    python3 scripts/breakglass_lockout.py

    # do it
    python3 scripts/breakglass_lockout.py --apply

    # one target, or a subset, by alias
    python3 scripts/breakglass_lockout.py --apply --alias svc-prod-orders
    python3 scripts/breakglass_lockout.py --apply --alias 'svc-prod-*'

    # keep the sessions, only lock the door (rare; useful mid-incident when a
    # long-running job must be allowed to finish)
    python3 scripts/breakglass_lockout.py --apply --no-terminate

    # also engage the fleet-wide kill switch so the bot stops accepting work
    python3 scripts/breakglass_lockout.py --apply --kill-switch

Credentials
-----------
By default it reads the encrypted target credentials from the bot's metadata
DB, exactly as the bot does, and connects with the DDL login (which can assume
the elevated role where one is configured). That needs `BOT_DB_*` and the
master key. Load the bot environment as docs/OPERATIONS.md, "Load the bot
environment" shows. When only root can read those files, run it as root:

    sudo bash -c 'set -a; . /etc/queryhub/env; set +a
      exec .venv/bin/python scripts/breakglass_lockout.py --apply'

If the bot's own credentials are what you distrust, connect as yourself
instead - then nothing the bot holds is used to perform the lockout:

    python3 scripts/breakglass_lockout.py --apply \
        --admin-user my_master_user --admin-password-env PGPASSWORD

Running it from somewhere else
------------------------------
A copy on a laptop is worth having: the incident may be that this host is the
problem. But the fleet list lives in the metadata DB, so a second machine would
need `BOT_DB_*` and the master key just to learn which servers exist - which
means copying the bot's secrets around to prepare for the day they leak.

Instead, export the plan here and carry only that. It holds hosts, ports and
login NAMES. No passwords, no key, nothing encrypted:

    python3 scripts/breakglass_lockout.py --dump-plan fleet.json

The file name `-` writes the plan to stdout. Use it when the script runs as an
account that cannot write to your folder.

Then, anywhere with network access to the databases, using your own superuser
credential from your password manager:

    python3 scripts/breakglass_lockout.py --plan fleet.json --apply \
        --admin-user my_master_user

That path needs only Python, psycopg and the file (and clickhouse-driver for
the ClickHouse targets). It does not open the
metadata DB at all, so --kill-switch is not available with it - pause the bot
from Slack (`/sql kill on`) or the admin UI instead.

The plan names real hosts. Keep it where you keep credentials, and re-export it
after onboarding a server, or the new one will not be in it.
"""
from __future__ import annotations

import argparse
import concurrent.futures as futures
import fnmatch
import hashlib
import json
import os
import re
import secrets
import string
import sys
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import psycopg  # noqa: E402
from psycopg import sql as pgsql  # noqa: E402

try:  # the bot's own modules, for the metadata-DB path
    from queryhub import audit, config as cfg, db, targets  # noqa: E402
except Exception:  # noqa: BLE001 - a --plan run must not need any of it
    # Not only ImportError: config.py resolves BOT_DB_* at import time and
    # raises RuntimeError when they are absent, which is precisely the machine
    # a --plan run is for.
    audit = cfg = db = targets = None

_ALPHABET = string.ascii_letters + string.digits + "!#%*+-=?_"


def new_password(n: int = 40) -> str:
    """A password nobody will ever see. Long and random because it is never
    typed, never stored and never meant to be recovered."""
    return "".join(secrets.choice(_ALPHABET) for _ in range(n))


@lru_cache(maxsize=4)
def _load_plan(path: str) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def fleet(args) -> list[dict]:
    """The targets to lock, each row carrying everything a connection needs.

    Read from the metadata DB, or from an exported plan file when this is
    running somewhere that has no metadata DB."""
    if args.plan:
        rows = _load_plan(args.plan)["targets"]
    else:
        # A read replica runs QueryHub reads too (replicas.py), so its sessions
        # are locked out with everyone else's. Its logins and elevation role are
        # the primary's: it has the primary's roles and no credential of its own.
        rows = [dict(r, database=r.pop("default_database")) for r in db.fetch_all(
            "SELECT t.id, t.alias, t.engine, t.host, t.port, t.default_database, "
            "       t.replica_of, "
            "       COALESCE(p.super_ddl_role, t.super_ddl_role) AS super_ddl_role, "
            "       COALESCE(p.username, t.username) AS username, "
            "       COALESCE(p.username_rw, t.username_rw) AS username_rw, "
            "       COALESCE(p.username_ddl, t.username_ddl) AS username_ddl "
            "  FROM target_servers t "
            "  LEFT JOIN target_servers p ON p.id = t.replica_of "
            f"{'' if args.include_disabled else 'WHERE t.enabled '}"
            " ORDER BY t.alias")]
        for r in rows:
            r["ssl"] = cfg.target_ssl_kwargs(r["host"])
    if args.alias:
        rows = [r for r in rows if fnmatch.fnmatch(r["alias"], args.alias)]
    # Replicas last: the NOLOGIN reaches them by replication from their
    # primary, so their sessions are terminated after it has been written.
    return sorted(rows, key=lambda r: r.get("replica_of") is not None)


def dump_plan(rows: list[dict], path: str, ssl: dict) -> int:
    """Write the fleet list without a single secret in it.

    Login names, not credentials: knowing that a server has a role called
    `queryhub_ro` is not access to it, and the operator running the lockout
    brings their own superuser password."""
    plan = {"targets": [
        {"id": r["id"], "alias": r["alias"], "engine": r.get("engine") or "postgres",
         "host": r["host"], "port": r["port"], "database": r["database"],
         "super_ddl_role": r.get("super_ddl_role"),
         "replica_of": r.get("replica_of"),
         "username": r.get("username"), "username_rw": r.get("username_rw"),
         "username_ddl": r.get("username_ddl"),
         "ssl": r.get("ssl") or ssl}
        for r in rows], "ssl": ssl}
    text = json.dumps(plan, indent=2) + "\n"
    # With "-" stdout is the plan itself, so the messages go to stderr.
    to_stdout = path == "-"
    notes = sys.stderr if to_stdout else sys.stdout
    if to_stdout:
        sys.stdout.write(text)
        sys.stdout.flush()
    else:
        Path(path).write_text(text, encoding="utf-8")
        os.chmod(path, 0o600)
    print(f"wrote {len(plan['targets'])} target(s) to "
          f"{'stdout' if to_stdout else path} (no credentials in it)", file=notes)
    print("Run it from anywhere with:", file=notes)
    print(f"  python3 {os.path.basename(__file__)} "
          f"--plan {'<file>' if to_stdout else path} --apply "
          f"--admin-user <your superuser>", file=notes)
    return 0


def logins_of(row: dict) -> list[str]:
    """The QueryHub logins on this target, de-duplicated and in tier order.

    Read from the row rather than hardcoded: a target may name its own users,
    and locking out a login that does not exist is a confusing no-op while
    MISSING one is the failure that matters."""
    out: list[str] = []
    for key in ("username", "username_rw", "username_ddl"):
        name = (row.get(key) or "").strip()
        if name and name not in out:
            out.append(name)
    return out


def _connect(row: dict, args) -> psycopg.Connection:
    if args.admin_user:
        user = args.admin_user
        password = os.environ.get(args.admin_password_env or "PGPASSWORD", "")
    else:
        user, password = targets.get_credentials(row.get("replica_of") or row["id"], "ddl")
    conn = psycopg.connect(
        host=row["host"], port=row["port"], dbname=row["database"],
        user=user, password=password, connect_timeout=args.timeout,
        application_name="queryhub:breakglass",
        # Per host when the row carries it (a plan dumped by this version, or a
        # fleet read from the metadata DB); the plan's fleet-wide mode if not.
        **row.get("ssl") or getattr(args, "ssl", None) or {"sslmode": "require"})
    conn.autocommit = True
    return conn


def lock_postgres(row: dict, args) -> dict:
    """Lock every QueryHub login on one Postgres target."""
    result = {"alias": row["alias"], "engine": "postgres", "locked": [],
              "terminated": 0, "error": None}
    names = logins_of(row)
    if not names:
        result["error"] = "no QueryHub logins named on this target"
        return result
    try:
        with _connect(row, args) as conn, conn.cursor() as cur:
            # The DDL login owns nothing; the elevated role is what can ALTER
            # another role. Harmless when the target names none.
            if not args.admin_user and row.get("super_ddl_role"):
                cur.execute(pgsql.SQL("SET ROLE {}").format(
                    pgsql.Identifier(row["super_ddl_role"])))

            for name in names:
                cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (name,))
                if cur.fetchone() is None:
                    continue                      # not on this cluster
                # A read replica cannot write; its roles change with its
                # primary's. Only its sessions are this run's to end.
                if args.apply and not row.get("replica_of"):
                    cur.execute(pgsql.SQL("ALTER ROLE {} NOLOGIN").format(
                        pgsql.Identifier(name)))
                    cur.execute(pgsql.SQL("ALTER ROLE {} PASSWORD {}").format(
                        pgsql.Identifier(name), pgsql.Literal(new_password())))
                result["locked"].append(name)

            if args.terminate:
                # After the door is shut, not before: a backend killed while
                # the login still works is a backend that comes straight back.
                if args.apply:
                    cur.execute(
                        "SELECT count(pg_terminate_backend(pid)) "
                        "  FROM pg_stat_activity "
                        " WHERE usename = ANY(%s) AND pid <> pg_backend_pid()",
                        (result["locked"],))
                    result["terminated"] = cur.fetchone()[0] or 0
                else:
                    cur.execute(
                        "SELECT count(*) FROM pg_stat_activity "
                        " WHERE usename = ANY(%s) AND pid <> pg_backend_pid()",
                        (result["locked"],))
                    result["terminated"] = cur.fetchone()[0] or 0
    except Exception as e:                       # noqa: BLE001 - reported per target
        result["error"] = str(e).strip().splitlines()[0][:120]
    return result


def lock_mssql(row: dict, args) -> dict:
    """SQL Server counterpart. DISABLE is the NOLOGIN equivalent; sessions are
    killed by spid because there is no pg_terminate_backend."""
    result = {"alias": row["alias"], "engine": "mssql", "locked": [],
              "terminated": 0, "error": None}
    try:
        import pyodbc
    except ImportError:
        result["error"] = "pyodbc not installed on this host"
        return result
    names = logins_of(row)
    try:
        if args.admin_user:
            user = args.admin_user
            password = os.environ.get(args.admin_password_env or "PGPASSWORD", "")
        else:
            user, password = targets.get_credentials(row["id"], "ddl")
        cn = pyodbc.connect(
            f"DRIVER={{ODBC Driver 18 for SQL Server}};SERVER={row['host']},{row['port']};"
            f"DATABASE={row['database']};UID={user};PWD={password};"
            "Encrypt=yes;TrustServerCertificate=yes;"
            f"Connection Timeout={args.timeout}", autocommit=True)
        cur = cn.cursor()
        for name in names:
            cur.execute("SELECT 1 FROM sys.server_principals WHERE name = ?", name)
            if cur.fetchone() is None:
                continue
            if args.apply:
                cur.execute(f"ALTER LOGIN [{name}] DISABLE")
                cur.execute(f"ALTER LOGIN [{name}] WITH PASSWORD = "
                            f"'{new_password()}'")
            result["locked"].append(name)
        if args.terminate and result["locked"]:
            cur.execute(
                "SELECT session_id FROM sys.dm_exec_sessions "
                " WHERE login_name IN ({}) AND session_id <> @@SPID".format(
                    ",".join("?" * len(result["locked"]))), *result["locked"])
            spids = [r[0] for r in cur.fetchall()]
            if args.apply:
                for spid in spids:
                    try:
                        cur.execute(f"KILL {int(spid)}")
                    except Exception:            # noqa: BLE001
                        pass
            result["terminated"] = len(spids)
        cn.close()
    except Exception as e:                       # noqa: BLE001
        result["error"] = str(e).strip().splitlines()[0][:120]
    return result


# A quota is the only thing that reaches a ClickHouse session that is open.
CH_QUOTA = "queryhub_breakglass"
_CH_NAME_RE = re.compile(r"[A-Za-z0-9_.-]{1,128}")


def _ch_message(e: Exception) -> str:
    """The first sentence of a server error. Its first line is only `Code: N.`"""
    text = getattr(e, "message", None) or str(e)
    text = text.split("DB::Exception:", 1)[-1].split("Stack trace", 1)[0]
    return " ".join(text.split())[:120] or type(e).__name__


def _ch_client(row: dict, args):
    """One native session as the DDL login, with the elevated role on."""
    import certifi
    from clickhouse_driver import Client
    if args.admin_user:
        user = args.admin_user
        password = os.environ.get(args.admin_password_env or "PGPASSWORD", "")
    else:
        user, password = targets.get_credentials(row["id"], "ddl")
    c = Client(host=row["host"], port=row["port"], database="default",
               user=user, password=password, secure=True, verify=True,
               ca_certs=certifi.where(), connect_timeout=args.timeout,
               send_receive_timeout=max(30, args.timeout),
               client_name="queryhub:breakglass")
    if not args.admin_user and row.get("super_ddl_role"):
        c.execute(f"SET ROLE {_ch_ident(row['super_ddl_role'])}")
    return c


def _ch_ident(name: str) -> str:
    if not _CH_NAME_RE.fullmatch(name):
        raise ValueError(f"not a plain ClickHouse name: {name!r}")
    return f"`{name}`"


def _ch_lock_sql(name: str) -> str:
    """New password and no allowed host, in one statement: no moment between."""
    salt = secrets.token_hex(16)
    digest = hashlib.sha256((new_password() + salt).encode()).hexdigest()
    return (f"ALTER USER {_ch_ident(name)} IDENTIFIED WITH sha256_hash "
            f"BY '{digest}' SALT '{salt}' HOST NONE")


def lock_clickhouse(row: dict, args) -> dict:
    """ClickHouse counterpart. The login of this connection goes last: the
    driver opens a new connection after an error, and that needs a login that
    still works."""
    result = {"alias": row["alias"], "engine": "clickhouse", "locked": [],
              "terminated": 0, "error": None}
    names = logins_of(row)
    if not names:
        result["error"] = "no QueryHub logins named on this target"
        return result
    c = None
    try:
        in_list = ", ".join(f"'{n}'" for n in names if _ch_ident(n))
        c = _ch_client(row, args)
        found = {r[0] for r in c.execute(
            f"SELECT name FROM system.users WHERE name IN ({in_list})")}
        me = c.execute("SELECT currentUser()")[0][0]
        order = sorted((n for n in names if n in found), key=lambda n: n == me)
        if not order:
            return result
        users = ", ".join(_ch_ident(n) for n in order)
        who = f"user IN ({in_list}) AND query_id != queryID()"
        # A ClickHouse Cloud service has several replicas, and a query runs on
        # one of them. The cluster `default` is all of them.
        cloud = bool(c.execute(
            "SELECT count() FROM system.clusters WHERE cluster = 'default'")[0][0])
        on_cluster = " ON CLUSTER default" if cloud else ""

        if not args.apply:
            # Ask now, not in the hour of the incident.
            for need in ("ALTER USER", "CREATE QUOTA", "KILL QUERY"):
                if not c.execute(f"CHECK GRANT {need} ON *.*")[0][0]:
                    result["error"] = f"this login has no {need} privilege"
                    return result
            result["locked"] = [n for n in names if n in found]
            if args.terminate:
                source = ("clusterAllReplicas('default', system.processes)"
                          if cloud else "system.processes")
                result["terminated"] = c.execute(
                    f"SELECT count() FROM {source} WHERE {who}")[0][0]
            return result

        for name in order:
            c.execute(_ch_lock_sql(name))
            result["locked"].append(name)
        if args.terminate:
            others = ", ".join(_ch_ident(n) for n in order if n != me)
            limits = (f"CREATE QUOTA OR REPLACE {CH_QUOTA} FOR INTERVAL 100 YEAR "
                      "MAX queries = 1, read_rows = 1, result_rows = 1, "
                      "written_bytes = 1 TO ")
            if others:
                c.execute(limits + others)
            result["terminated"] = len(c.execute(
                f"KILL QUERY{on_cluster} WHERE {who} SYNC"))
            if me in order:
                c.execute(limits + users)
    except ImportError:
        result["error"] = "clickhouse-driver not installed on this host"
    except Exception as e:                       # noqa: BLE001
        result["error"] = _ch_message(e)
    finally:
        if c is not None:
            c.disconnect()
    return result


def no_login_to_lock(row: dict, args) -> dict:
    return {"alias": row["alias"], "engine": row["engine"], "locked": [],
            "terminated": 0,
            "error": f"{row['engine']} has no database login. Disable the cloud "
                     "credential of the bot instead"}


def engage_kill_switch(apply: bool) -> str:
    """Stop the bot accepting new work. The database lockout alone leaves
    QueryHub taking submissions it can no longer run, which reads to a user as
    an outage with no explanation.

    Same three writes the admin UI performs, so the banner, the /sql path and
    the notification feed all see it. bot_config is cached for 5 seconds in the
    bot's process, so this lands within seconds, not instantly."""
    msg = ("Locked down by the break-glass script - credentials are being "
           "rotated. Query execution is paused fleet-wide.")
    if not apply:
        return "would set kill_switch=on"
    with db.transaction() as cur:
        cur.execute(
            "INSERT INTO bot_config (key, value, updated_at) "
            "VALUES ('kill_switch', 'on', NOW()) "
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, "
            "  updated_at = NOW()")
        cur.execute(
            "INSERT INTO bot_config (key, value, updated_at) "
            "VALUES ('kill_switch_message', %s, NOW()) "
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, "
            "  updated_at = NOW()", (msg,))
        audit.log_in(cur, None, "BREAKGLASS", "break-glass script",
                     "kill_switch_set",
                     {"enabled": True, "source": "breakglass_lockout"})
    return "kill_switch=on (takes effect within ~5s)"


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Lock every QueryHub database login out of the fleet.")
    ap.add_argument("--apply", action="store_true",
                    help="actually do it (default is a dry run)")
    ap.add_argument("--alias", help="only targets whose alias matches this glob")
    ap.add_argument("--include-disabled", action="store_true",
                    help="also lock targets currently disabled in QueryHub")
    ap.add_argument("--no-terminate", dest="terminate", action="store_false",
                    help="leave existing sessions running")
    ap.add_argument("--kill-switch", action="store_true",
                    help="also pause the bot so it stops accepting work")
    ap.add_argument("--admin-user",
                    help="connect as this superuser instead of the bot's DDL login")
    ap.add_argument("--admin-password-env", default="PGPASSWORD",
                    help="env var holding --admin-user's password (default PGPASSWORD)")
    ap.add_argument("--dump-plan", metavar="FILE",
                    help="write the fleet list (no credentials) and exit, so a "
                         "copy elsewhere can run without the metadata DB. "
                         "'-' writes it to stdout")
    ap.add_argument("--plan", metavar="FILE",
                    help="use an exported plan instead of the metadata DB; "
                         "requires --admin-user")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--timeout", type=int, default=10)
    args = ap.parse_args()

    if args.plan and not args.admin_user:
        ap.error("--plan carries no credentials, so --admin-user is required")
    if args.plan and args.kill_switch:
        ap.error("--kill-switch writes to the metadata DB, which a --plan run "
                 "does not open. Pause the bot with `/sql kill on` instead.")
    if not args.plan and db is None:
        ap.error("the bot's modules are not importable here. Run this on the "
                 "bot host, or use --plan with an exported fleet file.")

    args.ssl = (_load_plan(args.plan).get("ssl") or {"sslmode": "require"}
                if args.plan else cfg.target_ssl_kwargs())
    rows = fleet(args)
    if not rows:
        print("no targets matched", file=sys.stderr)
        return 2

    if args.dump_plan:
        return dump_plan(rows, args.dump_plan, args.ssl)

    head = "APPLYING" if args.apply else "DRY RUN (nothing will change)"
    print(f"{head} - {len(rows)} target(s), "
          f"{datetime.now(timezone.utc):%Y-%m-%d %H:%M:%S} UTC"
          + (f", from {args.plan}" if args.plan else ""))
    print(f"  per login: NOLOGIN -> new random password -> "
          f"{'terminate sessions' if args.terminate else 'sessions left alone'}")
    print(f"  connecting as: "
          f"{args.admin_user or 'the DDL login from target_servers'}\n")

    def run(row):
        lock = {"postgres": lock_postgres, "mssql": lock_mssql,
                "clickhouse": lock_clickhouse}
        return lock.get(row.get("engine") or "postgres", no_login_to_lock)(row, args)

    with futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        results = list(pool.map(run, rows))

    ok = [r for r in results if not r["error"]]
    bad = [r for r in results if r["error"]]
    killed = sum(r["terminated"] for r in ok)
    verb = "locked" if args.apply else "would lock"
    for r in sorted(ok, key=lambda x: x["alias"]):
        print(f"  {r['alias']:<28} {verb}: {', '.join(r['locked']) or '(none found)'}"
              + (f"  · sessions: {r['terminated']}" if r["terminated"] else ""))
    if bad:
        print("\n  FAILED:")
        for r in sorted(bad, key=lambda x: x["alias"]):
            print(f"    {r['alias']:<28} {r['error']}")

    if args.kill_switch:
        print("\n  bot:", engage_kill_switch(args.apply))

    print(f"\n  {len(ok)}/{len(results)} target(s) done, "
          f"{killed} session(s) {'terminated' if args.apply else 'open right now'}")
    if bad:
        print("  A target that failed is a target still reachable with the old "
              "credentials. Fix those by hand before you call this finished.")
        print("  Two known cases: a target whose credentials live in a secrets "
              "provider this host cannot reach, and one that names no DDL login "
              "at all. Both answer to --admin-user, which does not need the "
              "bot's credentials for anything except the host list.")
    if args.apply:
        print("\n  The new passwords were not stored anywhere. To bring QueryHub "
              "back, set fresh credentials on each target and save them through "
              "the admin UI or scripts/set_target_credentials.py.")
        if any(r["engine"] == "clickhouse" and r["locked"] for r in results):
            print("  On each ClickHouse target also run ALTER USER <login> HOST ANY "
                  f"and DROP QUOTA IF EXISTS {CH_QUOTA}.")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
