"""A power grant of a Jr DBA (migration 242): give it, close it, end it.

A super-admin gives one account a grant with a reason and an end time. While
the grant is open, `jr_dba.py` lets a production write, a schema change and an
unmasked result of that account run with no approval. The rules of this module:

1. Only a Jr DBA holds a grant. One account has at most one open grant.
2. A grant always ends. The longest time is `MAX_DAYS`.
3. Each event writes its audit row and its notice in the transaction of the
   event (`emergency.note`), so a Slack outage delays a notice and never
   loses it.
4. A close cancels the requests of the grant that wait to run. It does not
   stop a running statement.
"""
from __future__ import annotations

from . import audit, db, emergency, jr_dba

MAX_DAYS = 90
_COLS = ("id, principal_id, principal_name, reason, granted_by, granted_at, ends_at, "
         "closed_at, closed_by, close_reason")


def _lock(cur, principal_id: str) -> None:
    cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("jr_power:" + principal_id,))


def _now(cur):
    cur.execute("SELECT clock_timestamp() AS now")
    return cur.fetchone()["now"]


def _finish(cur, grant: dict, why: str, by: str | None) -> bool:
    """Close one grant in the caller's transaction and cancel what waits.

    The UPDATE waits for a claim that holds the row (`jr_dba.hold_power`). A
    claim that comes later finds the grant closed."""
    cur.execute("UPDATE jr_power_grant SET closed_at = clock_timestamp(), closed_by = %s, "
                "       close_reason = %s WHERE id = %s AND closed_at IS NULL",
                (by, why, grant["id"]))
    if cur.rowcount != 1:
        return False
    cur.execute("UPDATE requests SET status = 'cancelled', completed_at = NOW(), "
                "       decision_reason = 'The power grant was closed before the run.' "
                " WHERE requester_slack_id = %s AND jr_basis = 'power' "
                "   AND status IN ('approved', 'scheduled') RETURNING id",
                (grant["principal_id"],))
    cancelled = [r["id"] for r in cur.fetchall()]
    for rid in cancelled:
        audit.log_in(cur, rid, by, None, "withdrawn",
                     {"by": by, "power_grant_id": grant["id"],
                      "reason": "the power grant was closed"})
    audit.log_in(cur, None, by, None, "jr_power_closed",
                 {"power_grant_id": grant["id"], "person": grant["principal_id"],
                  "why": why, "cancelled": len(cancelled)})
    emergency.note(cur, "power_closed", grant["principal_id"],
                   payload={"grant": grant["id"], "why": why, "by": by,
                            "cancelled": len(cancelled), "reason": grant["reason"]})
    return True


def give(cur, principal_id: str, name: str | None, *, reason: str | None, days: int,
         by: str) -> dict:
    """Write one grant in the caller's transaction. Raises `emergency.Refused`."""
    if not jr_dba.is_jr(principal_id):
        raise emergency.Refused("not_jr_dba",
                                f"{principal_id} is not a Jr DBA. Give the level first.")
    if not 1 <= days <= MAX_DAYS:
        raise emergency.Refused("bad_days",
                                f"Give a time of 1 to {MAX_DAYS} days.")
    said = emergency._reason(reason)
    _lock(cur, principal_id)
    cur.execute(f"SELECT {_COLS} FROM jr_power_grant "
                " WHERE principal_id = %s AND closed_at IS NULL FOR UPDATE", (principal_id,))
    old = cur.fetchone()
    if old is not None and old["ends_at"] <= _now(cur):
        _finish(cur, old, "ended", None)
        old = None
    if old is not None:
        raise emergency.Refused(
            "already_open", f"{principal_id} has an open power grant until "
                            f"{old['ends_at']:%Y-%m-%d %H:%M %Z}. Close it first.")
    cur.execute("INSERT INTO jr_power_grant (principal_id, principal_name, reason, "
                "       granted_by, granted_at, ends_at) "
                "VALUES (%s, %s, %s, %s, NOW(), NOW() + make_interval(days => %s)) "
                f"RETURNING {_COLS}", (principal_id, name, said, by, days))
    row = cur.fetchone()
    audit.log_in(cur, None, by, None, "jr_power_given",
                 {"power_grant_id": row["id"], "person": principal_id, "reason": said,
                  "days": days, "ends_at": str(row["ends_at"])})
    emergency.note(cur, "power_given", principal_id,
                   payload={"grant": row["id"], "reason": said, "by": by,
                            "ends_at": row["ends_at"], "person": name})
    return row


def close(cur, principal_id: str, by: str) -> dict | None:
    """Close the open grant of one account in the caller's transaction. None
    when there is none."""
    _lock(cur, principal_id)
    cur.execute(f"SELECT {_COLS} FROM jr_power_grant "
                " WHERE principal_id = %s AND closed_at IS NULL FOR UPDATE", (principal_id,))
    grant = cur.fetchone()
    if grant is None or not _finish(cur, grant, "super_admin", by):
        return None
    return grant


def open_grants() -> list[dict]:
    return db.fetch_all(f"SELECT {_COLS} FROM jr_power_grant "
                        " WHERE closed_at IS NULL ORDER BY principal_id")


def sweep() -> None:
    """Close the grants whose time ended. Safe in two processes at once."""
    with db.transaction() as cur:
        cur.execute(f"SELECT {_COLS} FROM jr_power_grant "
                    " WHERE closed_at IS NULL AND ends_at <= clock_timestamp() "
                    "   FOR UPDATE SKIP LOCKED")
        for grant in cur.fetchall():
            _finish(cur, grant, "ended", None)
