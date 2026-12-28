"""Create, list and revoke service keys for the service door (/api/service/v1).

Only an operator on the host runs this. There is no web screen for keys.
Load the bot environment first, as for the other scripts:

    source .venv/bin/activate && set -a && source <env file> && set +a

Create a key (the key shows ONCE, on stdout):

    python3 scripts/service_key.py create --name access-bot \\
        --scopes access:read --actor <your principal id>

A key with the dm:send scope needs its fixed recipients (Slack user ids):

    python3 scripts/service_key.py create --name host-notify \\
        --scopes dm:send --dm-to <user id>,<user id> --actor <your id>

List the keys (no secret and no hash is shown):

    python3 scripts/service_key.py list

Revoke a key by its prefix (the 8 hex characters after `qhs_`):

    python3 scripts/service_key.py revoke --prefix 1a2b3c4d --actor <your id>

A service can have two live keys, so that a rotation has no gap: create the
new key, move the service to it, then revoke the old key. Each create and
revoke writes an audit row. docs/AUTH.md section 10 has the whole flow.
"""
from __future__ import annotations

import argparse
import sys

from queryhub import db, service_keys


def _create(a) -> int:
    try:
        key, row = service_keys.create_key(
            a.name, a.scopes.split(","), a.actor,
            dm_recipients=a.dm_to.split(",") if a.dm_to else None)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    print(f"Created key {row['key_prefix']} for '{row['name']}' "
          f"with scopes {','.join(row['scopes'])}.", file=sys.stderr)
    if row.get("dm_recipients"):
        print(f"DM recipients: {','.join(row['dm_recipients'])}.", file=sys.stderr)
    print("Copy the key now. It does not show again.", file=sys.stderr)
    # Only the key goes to stdout, so `> file` keeps it out of the terminal.
    print(key)
    return 0


def _list(_a) -> int:
    rows = service_keys.list_keys()
    if not rows:
        print("No service keys.")
        return 0
    for r in rows:
        state = ("revoked " + r["revoked_at"].isoformat(timespec="seconds")
                 if r["revoked_at"] else ("live" if r["enabled"] else "disabled"))
        used = (r["last_used_at"].isoformat(timespec="seconds")
                if r["last_used_at"] else "never")
        dm_to = (f"  dm to {','.join(r['dm_recipients'])}"
                 if r.get("dm_recipients") else "")
        print(f"{r['key_prefix']}  {r['name']:<20} {','.join(r['scopes']):<26} "
              f"{state:<28} last used {used}  created by {r['created_by']}{dm_to}")
    return 0


def _revoke(a) -> int:
    try:
        row = service_keys.revoke_key(a.prefix, a.actor)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if row is None:
        print(f"error: no live key has the prefix {a.prefix}.", file=sys.stderr)
        return 1
    print(f"Revoked key {row['key_prefix']} of '{row['name']}'. "
          "The next call with it gets 401.")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create", help="create a key and print it once")
    c.add_argument("--name", required=True,
                   help="the service name: a-z, 0-9 and '-', 2 to 32 characters")
    c.add_argument("--scopes", default="access:read",
                   help="comma list: access:read, access:write, dm:send, or "
                        "sql:write alone")
    c.add_argument("--dm-to", default=None,
                   help="comma list of Slack user ids, needed with dm:send")
    c.add_argument("--actor", required=True,
                   help="your principal id, for the audit row")
    c.set_defaults(fn=_create)
    li = sub.add_parser("list", help="list the keys")
    li.set_defaults(fn=_list)
    r = sub.add_parser("revoke", help="revoke a key by its prefix")
    r.add_argument("--prefix", required=True)
    r.add_argument("--actor", required=True,
                   help="your principal id, for the audit row")
    r.set_defaults(fn=_revoke)
    a = ap.parse_args(argv)
    db.init_pool()
    try:
        return a.fn(a)
    finally:
        db.close_pool()


if __name__ == "__main__":
    sys.exit(main())
