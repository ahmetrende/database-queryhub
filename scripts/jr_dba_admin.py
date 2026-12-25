"""Give the Jr DBA level, mark the free servers, and watch their logins.

Only an operator on the host runs this. Each command prints what it would do
and changes nothing. Add `--apply` to do it. Load the bot environment first:

    source .venv/bin/activate && set -a && source <env file> && set +a

    python3 scripts/jr_dba_admin.py free on ALIAS --actor <your id>
    python3 scripts/jr_dba_admin.py free off ALIAS --actor <your id>
    python3 scripts/jr_dba_admin.py level set PERSON [PERSON ...] --actor <your id>
    python3 scripts/jr_dba_admin.py level clear PERSON --actor <your id>
    python3 scripts/jr_dba_admin.py power give PERSON [PERSON ...] --days 90 \\
        --reason "<why>" --actor <your id>
    python3 scripts/jr_dba_admin.py power close PERSON [PERSON ...] --actor <your id>
    python3 scripts/jr_dba_admin.py power list

`level set` takes every account of one person in one run: an account that is left
out stays an admin. `level clear` ends the admin role too, because a plain admin
has more power than a Jr DBA. `--keep-admin` keeps that role. It also closes the
power grant of the account.
    python3 scripts/jr_dba_admin.py check-logins

`power give` lets the production writes, the schema changes and the unmasked
results of a Jr DBA run with no approval, until the end time. Each such run
sends a notice to every super-admin. The holder also approves the writes of
other people. The grant gives nothing on the control plane and on a
super-admin-only target. Name each account of the person: a grant is for one
account. `power close` ends it now and cancels its requests that wait to run.

`free on` asks the server first. It refuses a server where the role of a schema
change is a real superuser or can run a program or open a file there: from such
a server a person can reach the password that QueryHub uses on other servers.

`check-logins` is a daily job. It writes a notice for each login role that is
new on a free server. It asks the server the questions of `free on` again, and
takes the flag off a server that is dangerous now. It needs no `--apply`.
"""
from __future__ import annotations

import argparse
import sys

import psycopg

from queryhub import access, audit, db, emergency, jr_dba, jr_power, owner_roles

_DANGER = ("pg_execute_server_program", "pg_read_server_files", "pg_write_server_files")
_LOGINS = "SELECT rolname FROM pg_roles WHERE rolcanlogin ORDER BY rolname"


class No(Exception):
    """A refusal. Nothing was written."""


def _target(alias: str) -> dict:
    row = db.fetch_one("SELECT * FROM target_servers WHERE alias = %s", (alias,))
    if row is None:
        raise No(f"No server has the alias {alias}.")
    return row


def _connect(row: dict):
    return owner_roles._connect(row, row.get("default_database") or "postgres",
                                read_only=True)


def probe(row: dict) -> tuple[list[str], list[str], list[str]]:
    """(reasons to refuse, warnings, login roles) of one server."""
    role = row.get("super_ddl_role")
    with _connect(row) as conn:
        conn.execute("SET LOCAL statement_timeout = '15s'")
        who = role or conn.execute("SELECT session_user").fetchone()[0]
        if conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (who,)).fetchone() is None:
            return [f"The role {who} is not on the server."], [], []
        # The logins too: a block of SQL can leave the entered role.
        asked = {who, *(row[c] for c in ("username", "username_rw", "username_ddl")
                        if row.get(c))}
        bad = [f"{a} is {b}." if a == b else f"{a} is a member of {b}."
               for a, b in conn.execute(
                   "SELECT a.rolname, b.rolname FROM pg_roles a JOIN pg_roles b "
                   "    ON pg_has_role(a.oid, b.oid, 'MEMBER') "
                   " WHERE a.rolname = ANY(%s) AND (b.rolsuper OR b.rolname = ANY(%s)) "
                   " ORDER BY 1, 2", (sorted(asked), list(_DANGER))).fetchall()]
        if bad:
            bad.append("Such a role is a superuser, or runs programs or opens files.")
        warn = []
        if conn.execute("SELECT count(*) FROM pg_subscription").fetchone()[0]:
            warn.append("The server has a subscription: it holds a login of another server.")
        mappings = conn.execute("SELECT count(*) FROM pg_user_mappings").fetchone()[0]
        if mappings:
            warn.append(f"{mappings} user mapping(s) in {conn.info.dbname}: a stored login "
                        "can reach another server.")
        logins = [r[0] for r in conn.execute(_LOGINS).fetchall()]
    return bad, warn, logins


def _see(cur, target_id: int, logins: list[str]) -> list[str]:
    """Store the login roles. Returns the ones that were not there."""
    cur.execute("INSERT INTO jr_login_role_seen (target_id, rolname) "
                "SELECT %s, unnest(%s::text[]) ON CONFLICT DO NOTHING RETURNING rolname",
                (target_id, logins))
    return sorted(r["rolname"] for r in cur.fetchall())


def free(a) -> str:
    row = _target(a.alias)
    on = a.state == "on"
    if bool(row["free_for_jr"]) == on:
        return f"{a.alias} is {'free' if on else 'not free'} already."
    logins: list[str] = []
    said = []
    if on:
        if (row.get("engine") or "postgres") != jr_dba.ENGINE:
            raise No("Only a PostgreSQL server can be free.")
        from queryhub import grants
        if row["super_admin_only"] or row["id"] in grants.control_plane_target_ids():
            raise No(f"{a.alias} is for super-admins only.")
        try:
            bad, warn, logins = probe(row)
        except psycopg.Error as e:
            raise No(f"{a.alias} did not answer the probe: {type(e).__name__}.") from None
        if bad:
            raise No(f"{a.alias} cannot be free. " + " ".join(bad))
        said = [f"  warning: {w}" for w in warn] + [f"  login roles now: {len(logins)}"]
    head = f"{a.alias} ({row['host']}): free_for_jr {row['free_for_jr']} -> {on}"
    if a.apply:
        with db.transaction() as cur:
            cur.execute("UPDATE target_servers SET free_for_jr = %s WHERE id = %s",
                        (on, row["id"]))
            if on:
                _see(cur, row["id"], logins)
            audit.log_in(cur, None, a.actor, None, "jr_free_server_set",
                         {"target": a.alias, "target_id": row["id"], "free": on})
    return "\n".join([head, *said])


# QueryHub reads every account, a local one too, under this provider (access._ME).
_PID = ("(SELECT principal_id FROM principal_identity "
        "  WHERE external_id = %s AND provider = 'slack' AND NOT is_deleted)")
_LIVE = (f"principal_id IN {_PID} AND role = 'admin' AND revoked_at IS NULL "
         "AND NOT is_deleted")


def _say(rows) -> str:
    return "; ".join(f"{r['role']} up to {'any tier' if r['any_tier'] else r['max_tier']}"
                     + (f", level {r['level']}" if r.get("level") else "")
                     for r in rows) or "no role"


def _other_accounts(people: list[str]) -> list[str]:
    """Live admins with the email or the name of one of `people`.

    Read from the roles, because a local account can have a role and no row in
    the legacy `admins` table."""
    rows = db.fetch_all(
        "WITH who AS (SELECT p.id, i.external_id, lower(p.email) AS email, "
        "                    lower(p.display_name) AS name "
        "               FROM principal p JOIN principal_identity i ON i.principal_id = p.id "
        "              WHERE NOT i.is_deleted AND i.provider = 'slack' AND p.enabled) "
        "SELECT DISTINCT b.external_id AS id FROM who a JOIN who b "
        "    ON b.id <> a.id AND (a.email = b.email OR a.name = b.name) "
        "  JOIN role_assignment r ON r.principal_id = b.id AND r.role = 'admin' "
        "   AND r.revoked_at IS NULL AND NOT r.is_deleted "
        "   AND (r.valid_until IS NULL OR r.valid_until > NOW()) "
        " WHERE a.external_id = ANY(%s) AND NOT b.external_id = ANY(%s) ORDER BY 1",
        (people, people))
    return [r["id"] for r in rows]


def _set_one(cur, person: str) -> None:
    cur.execute("UPDATE admins SET max_tier = 'ddl', expires_at = NULL, "
                "       can_grant = FALSE WHERE slack_user_id = %s", (person,))
    cur.execute("UPDATE role_assignment SET revoked_at = NOW() "
                f" WHERE principal_id IN {_PID} AND role = 'granter' "
                "   AND revoked_at IS NULL AND NOT is_deleted", (person,))
    cur.execute("UPDATE role_assignment SET any_tier = FALSE, max_tier = 'ddl', "
                f"      valid_until = NULL WHERE {_LIVE}", (person,))
    cur.execute(f"UPDATE role_assignment SET level = %s WHERE {_LIVE}", (jr_dba.LEVEL, person))
    if cur.rowcount != 1:
        raise No(f"{person} has {cur.rowcount} live admin roles. Expected one.")


def _clear_one(cur, person: str, keep_admin: bool) -> None:
    cur.execute(f"UPDATE role_assignment SET level = NULL WHERE {_LIVE}", (person,))
    if not keep_admin:
        cur.execute("UPDATE admins SET enabled = FALSE WHERE slack_user_id = %s", (person,))
        cur.execute(f"UPDATE role_assignment SET revoked_at = NOW() WHERE {_LIVE}", (person,))


def level(a) -> str:
    """The legacy `admins` row changes in the same transaction. A trigger copies
    it to `role_assignment`, and a different tier there would undo the level."""
    setting = a.state == "set"
    todo = []
    for person in a.person:
        if jr_dba.is_jr(person) == setting:
            continue
        if not any(r["role"] == "admin" for r in access.roles(person)):
            raise No(f"{person} has no live admin role. Make the person an admin first.")
        # The legacy row is not there for every account.
        legacy = db.fetch_one("SELECT * FROM admins WHERE slack_user_id = %s", (person,))
        if legacy and (legacy["scope_team_ids"] is not None
                       or legacy["scope_target_ids"] is not None):
            raise No(f"{person} is a scoped admin. The level needs an admin of all servers.")
        todo.append(person)
    others = _other_accounts(a.person)
    if setting and others:
        raise No(f"{', '.join(others)} has the same name or email and stays an admin. "
                 "Name every account of the person in one run.")
    if not todo:
        return f"{', '.join(a.person)}: nothing to change."

    class Undo(Exception):
        pass
    out: list[str] = []
    try:
        with db.transaction() as cur:
            for person in todo:
                before = _say(access.roles(person))
                if setting:
                    _set_one(cur, person)
                else:
                    _clear_one(cur, person, a.keep_admin)
                    # A power grant is for a Jr DBA only.
                    jr_power.close(cur, person, a.actor)
                cur.execute("SELECT role, max_tier, any_tier, level FROM role_assignment "
                            f" WHERE principal_id IN {_PID} AND revoked_at IS NULL "
                            "   AND NOT is_deleted ORDER BY role", (person,))
                left = cur.fetchall()
                if any(r["role"] == "admin" and r["any_tier"] for r in left):
                    raise No(f"{person} still holds a super-admin role.")
                # Every open session ends, so no page keeps an old view.
                cur.execute("UPDATE web_sessions SET revoked_at = NOW(), "
                            "       revoked_reason = 'the admin level changed' "
                            " WHERE slack_user_id = %s AND revoked_at IS NULL", (person,))
                audit.log_in(cur, None, a.actor, None, "jr_level_set",
                             {"person": person, "level": jr_dba.LEVEL if setting else None,
                              "before": before, "after": _say(left)})
                out.append(f"{person}: {before} -> {_say(left)}")
            if not a.apply:
                raise Undo
    except Undo:
        pass
    return "\n".join(out)


def power(a) -> str:
    if a.state == "list":
        return "\n".join(
            f"{g['principal_id']}: grant #{g['id']} until {g['ends_at']:%Y-%m-%d %H:%M %Z}, "
            f"given by {g['granted_by']}. Reason: {g['reason']}"
            for g in jr_power.open_grants()) or "No power grant is open."
    if not a.actor:
        raise No("Give --actor, your principal id, for the audit row.")
    if not a.person:
        raise No("Name at least one account.")

    class Undo(Exception):
        pass
    out: list[str] = []
    try:
        with db.transaction() as cur:
            for person in a.person:
                if a.state == "give":
                    who = db.fetch_one(
                        "SELECT p.display_name FROM principal p "
                        "  JOIN principal_identity i ON i.principal_id = p.id "
                        " WHERE i.external_id = %s AND NOT i.is_deleted LIMIT 1", (person,))
                    row = jr_power.give(cur, person, (who or {}).get("display_name"),
                                        reason=a.reason, days=a.days, by=a.actor)
                    out.append(f"{person}: power grant #{row['id']} until "
                               f"{row['ends_at']:%Y-%m-%d %H:%M %Z}")
                else:
                    row = jr_power.close(cur, person, a.actor)
                    out.append(f"{person}: " + (f"power grant #{row['id']} closed"
                                                if row else "no open power grant"))
            if not a.apply:
                raise Undo
    except Undo:
        pass
    except emergency.Refused as e:
        raise No(e.message) from e
    return "\n".join(out)


def check_logins(a) -> str:
    out = []
    for row in db.fetch_all("SELECT * FROM target_servers WHERE free_for_jr ORDER BY alias"):
        try:
            bad, _warn, logins = probe(row)
        except Exception as e:  # noqa: BLE001 - one server never stops the run
            out.append(f"{row['alias']}: not checked ({type(e).__name__})")
            continue
        with db.transaction() as cur:
            fresh = _see(cur, row["id"], logins)
            if fresh:
                emergency.note(cur, "new_login_role", "SYSTEM",
                               payload={"target": row["alias"], "roles": fresh})
                audit.log_in(cur, None, "SYSTEM", "login role check", "jr_new_login_role",
                             {"target": row["alias"], "roles": fresh})
            if bad:
                cur.execute("UPDATE target_servers SET free_for_jr = FALSE WHERE id = %s",
                            (row["id"],))
                emergency.note(cur, "free_server_unsafe", "SYSTEM",
                               payload={"target": row["alias"], "reasons": bad})
                audit.log_in(cur, None, "SYSTEM", "login role check", "jr_free_server_set",
                             {"target": row["alias"], "target_id": row["id"], "free": False,
                              "reasons": bad})
        out.append(f"{row['alias']}: " + (f"NEW {', '.join(fresh)}" if fresh else "no change")
                   + (". NOT FREE ANY MORE. " + " ".join(bad) if bad else ""))
    return "\n".join(out) or "No server is free."


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, fn, states, what in (("free", free, ("on", "off"), "alias"),
                                   ("level", level, ("set", "clear"), "person")):
        c = sub.add_parser(name)
        c.add_argument("state", choices=states)
        c.add_argument(what, **({"nargs": "+"} if name == "level" else {}))
        if name == "level":
            c.add_argument("--keep-admin", action="store_true",
                           help="with clear: the person stays an admin")
        c.add_argument("--actor", required=True, help="your principal id, for the audit row")
        c.add_argument("--apply", action="store_true")
        c.set_defaults(fn=fn)
    c = sub.add_parser("power")
    c.add_argument("state", choices=("give", "close", "list"))
    c.add_argument("person", nargs="*")
    c.add_argument("--days", type=int, default=jr_power.MAX_DAYS,
                   help=f"with give: 1 to {jr_power.MAX_DAYS}")
    c.add_argument("--reason", help="with give: at least 20 characters")
    c.add_argument("--actor", help="your principal id, for the audit row")
    c.add_argument("--apply", action="store_true")
    c.set_defaults(fn=power)
    c = sub.add_parser("check-logins")
    c.set_defaults(fn=check_logins, apply=True)
    a = ap.parse_args(argv)
    try:
        print(a.fn(a))
    except No as e:
        print(f"Refused: {e}", file=sys.stderr)
        return 1
    if not a.apply and getattr(a, "state", None) != "list":
        print("Dry run. Nothing changed. Add --apply to do it.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
