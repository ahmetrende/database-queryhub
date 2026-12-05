#!/usr/bin/env python3
"""Revoke every live approver row that has a database scope or exclusions.

THE ROLLBACK STEP FOR MIGRATION 229. Run it BEFORE you revert the code.

Code from before migration 229 does not read `scope_database_name` or
`excluded_databases`. It reads a row for one database as a row for the whole
target, and a row with exclusions as a row with no exclusions. Old code on
these rows therefore WIDENS who can approve. After this script, no such row
is live, and the old code reads only rows that mean what it thinks.

Order:

1. Run this script with `--apply`.
2. Revert the code and restart both services.
3. Run `scripts/sync_team_approvers.py --source pod-sync --apply` on the old
   code. It writes the whole-target rows again for the target owners.

Do not revert the migration. Its table and columns are additive, and the old
code ignores them.

The script writes nothing without `--apply`. With `--apply` it revokes the
rows in one transaction, with the auth-event DMs suppressed, and writes one
audit_log row.

    python3 scripts/revoke_database_scoped_approvers.py
    python3 scripts/revoke_database_scoped_approvers.py --apply --actor U0EXAMPLE01
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from queryhub import audit, db  # noqa: E402

_SELECT = (
    "SELECT ra.id, ra.principal_id, p.display_name, ra.scope_target_id, "
    "       ts.alias, ra.scope_database_name, ra.excluded_databases, "
    "       ra.max_tier, ra.source "
    "  FROM role_assignment ra "
    "  JOIN principal p ON p.id = ra.principal_id "
    "  LEFT JOIN target_servers ts ON ts.id = ra.scope_target_id "
    " WHERE ra.role = 'approver' "
    "   AND ra.revoked_at IS NULL AND NOT ra.is_deleted "
    "   AND (ra.scope_database_name IS NOT NULL "
    "        OR cardinality(ra.excluded_databases) > 0) "
    " ORDER BY ts.alias, p.display_name, ra.id")


def describe(r) -> str:
    where = r["alias"] or f"target {r['scope_target_id']}"
    if r["scope_database_name"]:
        where += f" / {r['scope_database_name']}"
    elif r["excluded_databases"]:
        where += ", except " + ", ".join(sorted(r["excluded_databases"]))
    return (f"role {r['id']}: {r['display_name']} @ {where} "
            f"(up to {(r['max_tier'] or 'any').upper()}, source "
            f"{r['source'] or 'hand-made'})")


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true",
                    help="revoke the rows (default: dry run)")
    ap.add_argument("--actor", default="",
                    help="your Slack id, for revoked_by and the audit row")
    a = ap.parse_args()
    if a.apply and not a.actor.strip():
        raise SystemExit("--apply needs --actor <your Slack id>.")

    with db.transaction() as cur:
        cur.execute("SET LOCAL app.auth_dm_suppress = 'on'")
        cur.execute(_SELECT)
        rows = cur.fetchall()
        print(f"\n{len(rows)} live approver row(s) with a database scope "
              f"or exclusions")
        for r in rows:
            print(f"  -  {describe(r)}")

        if not a.apply:
            print("\ndry run — nothing written. Re-run with --apply --actor <id>.")
            cur.connection.rollback()
            return 0
        if not rows:
            print("\nnothing to revoke.")
            return 0

        ids = [r["id"] for r in rows]
        cur.execute(
            "UPDATE role_assignment SET revoked_at = NOW(), "
            "       revoked_by = (SELECT p.id FROM principal p "
            "         JOIN principal_identity i ON i.principal_id = p.id "
            "        WHERE i.provider = 'slack' AND i.external_id = %s "
            "          AND NOT i.is_deleted LIMIT 1) "
            " WHERE id = ANY(%s) AND revoked_at IS NULL",
            (a.actor, ids))
        revoked = cur.rowcount
        audit.log_in(cur, None, a.actor, a.actor,
                     "database_scoped_approvers_revoked",
                     {"revoked": revoked, "role_ids": ids,
                      "rows": [describe(r) for r in rows]})
        print(f"\nrevoked {revoked} row(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
