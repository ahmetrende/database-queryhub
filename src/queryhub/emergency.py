"""Emergency mode of a Jr DBA (migration 240).

One hour of production RW and DDL with no approval, with a written reason.
The rules that this module holds:

1. The clock and the open state are checked in the transaction that claims a
   request (`hold`). A session that closes first gives no power. A request
   that was claimed first runs to its end.
2. Every event writes its notice in its own transaction (`note`). A Slack
   outage delays a notice and never loses it (emergency_notices.py).
3. The scope is read from the whole request at submit (emergency_scope.py).
   One statement out of scope, and the whole request waits for a super-admin.
4. A close cancels what waits to run. It does not stop a running statement.

An emergency opens and covers a request only in a session that signed in with
SSO. A program can send a password, so a password session gets neither. A
request from the panel counts only when the person drives it there
(`deps.signed_in_with_sso`).
"""
from __future__ import annotations

import json
import logging

from . import admins, audit, db, emergency_scope, jr_dba, origins
from . import config as cfg

log = logging.getLogger(__name__)

SWITCH = "emergency_mode_enabled"
ENDED = ("Not run: the emergency session of this request is closed or its time "
         "is over. QueryHub did not run any of the statements. Submit the "
         "request again. A super-admin then approves it.")


MIN_REASON = 20
WARN_MINUTES = 10


class Refused(Exception):
    """Nothing was written. `code` is for a program, `message` for a person."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


class Over(Exception):
    """The session of a request gives no power at the claim."""


def hold(cur, session_id: int, principal_id: str) -> dict | None:
    """The session, when it is open now and belongs to this person. None when
    it gives no power.

    `FOR SHARE` makes a close wait until this transaction ends, and makes this
    read wait for a close that is already in progress. The switch is read from
    the table, not from the settings cache: off means off at once."""
    cur.execute(
        "SELECT s.id, s.ends_at, s.reason FROM emergency_session s "
        " WHERE s.id = %s AND s.principal_id = %s AND s.closed_at IS NULL "
        "   AND s.ends_at > clock_timestamp() "
        "   AND EXISTS (SELECT 1 FROM bot_config c "
        "                WHERE c.key = %s AND lower(c.value) IN ('on', 'true', '1', 'yes')) "
        "   FOR SHARE OF s", (session_id, principal_id, SWITCH))
    return cur.fetchone()


def note(cur, kind: str, principal_id: str, *, session_id: int | None = None,
         request_id: int | None = None, payload: dict | None = None) -> None:
    """Write one notice in the caller's transaction."""
    cur.execute(
        "INSERT INTO jr_event_outbox (kind, principal_id, session_id, request_id, payload) "
        "VALUES (%s, %s, %s, %s, %s::jsonb)",
        (kind, principal_id, session_id, request_id, json.dumps(payload or {}, default=str)))


# ---- the session ------------------------------------------------------------

_COLS = ("id, principal_id, principal_name, reason, opened_at, ends_at, extended_at, "
         "extension_reason, closed_at, closed_by, close_reason")
_OPEN = "closed_at IS NULL AND ends_at > clock_timestamp()"


def enabled() -> bool:
    return cfg.get_bool(SWITCH, False)


def current(principal_id: str) -> dict | None:
    """The open session of this person, or None."""
    return db.fetch_one(f"SELECT {_COLS} FROM emergency_session "
                        f" WHERE principal_id = %s AND {_OPEN}", (principal_id,))


def recent(limit: int = 20) -> list[dict]:
    """The newest sessions of everybody, each with its request count."""
    return db.fetch_all(
        f"SELECT {_COLS}, (SELECT count(*) FROM requests r WHERE r.emergency_id = s.id) "
        f"       AS requests, ({_OPEN}) AS is_open "
        "  FROM emergency_session s ORDER BY id DESC LIMIT %s", (limit,))


def _reason(text: str | None) -> str:
    said = " ".join((text or "").split())
    if len(said) < MIN_REASON:
        raise Refused("reason_too_short",
                      f"Write a reason of at least {MIN_REASON} characters.")
    return said


def _require_jr(principal_id: str) -> None:
    if not jr_dba.is_jr(principal_id):
        raise Refused("not_jr_dba", "Refused: emergency mode is for a Jr DBA.")
    if not enabled():
        raise Refused("emergency_off", "Refused: emergency mode is switched off.")


def _lock(cur, principal_id: str) -> None:
    cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("emergency:" + principal_id,))


def _finish(cur, session: dict, why: str, by: str | None, by_name: str | None) -> bool:
    """Close one session in the caller's transaction and cancel what waits.

    The UPDATE waits for a claim that holds the row (`hold`). A claim that
    comes later finds the session closed."""
    cur.execute("UPDATE emergency_session SET closed_at = clock_timestamp(), closed_by = %s, "
                "       close_reason = %s WHERE id = %s AND closed_at IS NULL",
                (by, why, session["id"]))
    if cur.rowcount != 1:
        return False
    cur.execute("UPDATE requests SET status = 'cancelled', completed_at = NOW(), "
                "       decision_reason = 'The emergency session was closed before the run.' "
                " WHERE emergency_id = %s AND status IN ('approved', 'scheduled') RETURNING id",
                (session["id"],))
    cancelled = [r["id"] for r in cur.fetchall()]
    for rid in cancelled:
        audit.log_in(cur, rid, by, by_name, "withdrawn",
                     {"by": by, "emergency_id": session["id"],
                      "reason": "the emergency session was closed"})
    cur.execute("SELECT count(*) AS n, count(*) FILTER (WHERE status = 'failed') AS failed "
                "  FROM requests WHERE emergency_id = %s", (session["id"],))
    total = cur.fetchone()
    summary = {"requests": total["n"], "failed": total["failed"],
               "cancelled": len(cancelled), "why": why, "reason": session["reason"]}
    audit.log_in(cur, None, by, by_name, "emergency_closed",
                 {"emergency_id": session["id"], "person": session["principal_id"], **summary})
    note(cur, "closed", session["principal_id"], session_id=session["id"],
         payload={**summary, "by": by, "by_name": by_name,
                  "person": session["principal_name"]})
    return True


def _expired(cur, principal_id: str) -> None:
    """Close a session whose hour ended and that no sweep has closed yet."""
    cur.execute(f"SELECT {_COLS} FROM emergency_session "
                " WHERE principal_id = %s AND closed_at IS NULL "
                "   AND ends_at <= clock_timestamp() FOR UPDATE", (principal_id,))
    old = cur.fetchone()
    if old is not None:
        _finish(cur, old, "ended", None, None)


def open_session(principal_id: str, name: str | None, reason: str | None) -> dict:
    """Open one hour. Raises `Refused`."""
    _require_jr(principal_id)
    said = _reason(reason)
    most = cfg.get_int("emergency_max_per_day", 2)
    with db.transaction() as cur:
        _lock(cur, principal_id)
        _expired(cur, principal_id)
        cur.execute("SELECT count(*) FILTER (WHERE closed_at IS NULL) AS open, count(*) AS day "
                    "  FROM emergency_session WHERE principal_id = %s "
                    "   AND (closed_at IS NULL OR opened_at > NOW() - interval '24 hours')",
                    (principal_id,))
        seen = cur.fetchone()
        if seen["open"]:
            raise Refused("already_open", "An emergency session is open already.")
        if seen["day"] >= most:
            raise Refused("day_limit", f"Refused: you opened {seen['day']} emergency sessions "
                                       f"in 24 hours. The limit is {most}.")
        cur.execute("INSERT INTO emergency_session (principal_id, principal_name, reason, "
                    "       opened_at, ends_at) "
                    "VALUES (%s, %s, %s, NOW(), NOW() + interval '1 hour') "
                    f"RETURNING {_COLS}", (principal_id, name, said))
        row = cur.fetchone()
        audit.log_in(cur, None, principal_id, name, "emergency_opened",
                     {"emergency_id": row["id"], "reason": said, "ends_at": str(row["ends_at"])})
        note(cur, "opened", principal_id, session_id=row["id"],
             payload={"reason": said, "ends_at": row["ends_at"], "person": name})
    return row


def extend(principal_id: str, name: str | None, reason: str | None) -> dict:
    """One more hour, once, with a new reason. Raises `Refused`."""
    _require_jr(principal_id)
    said = _reason(reason)
    with db.transaction() as cur:
        _lock(cur, principal_id)
        cur.execute(f"SELECT {_COLS} FROM emergency_session "
                    f" WHERE principal_id = %s AND {_OPEN} FOR UPDATE", (principal_id,))
        session = cur.fetchone()
        if session is None:
            raise Refused("not_open", "No emergency session is open.")
        if session["extended_at"] is not None:
            raise Refused("extended_already", "Refused: this session was extended already.")
        cur.execute("UPDATE emergency_session SET ends_at = ends_at + interval '1 hour', "
                    "       extended_at = NOW(), extension_reason = %s, warned_at = NULL "
                    f" WHERE id = %s RETURNING {_COLS}", (said, session["id"]))
        row = cur.fetchone()
        audit.log_in(cur, None, principal_id, name, "emergency_extended",
                     {"emergency_id": row["id"], "reason": said, "ends_at": str(row["ends_at"])})
        note(cur, "extended", principal_id, session_id=row["id"],
             payload={"reason": said, "ends_at": row["ends_at"], "person": name})
    return row


def close(session_id: int, by: str, by_name: str | None) -> bool:
    """Close now. The person closes their own session, a super-admin any.
    False when it was closed already. Raises `Refused`."""
    with db.transaction() as cur:
        cur.execute(f"SELECT {_COLS} FROM emergency_session WHERE id = %s FOR UPDATE",
                    (session_id,))
        session = cur.fetchone()
        own = session is not None and session["principal_id"] == by
        if session is None or not (own or admins.is_super_admin(by)):
            raise Refused("not_found", "No such emergency session.")
        return _finish(cur, session, "person" if own else "super_admin", by, by_name)


# ---- one request ------------------------------------------------------------

def _asks(*, jr: bool, sso: bool, origin: str | None, tier: str, unmasked: bool,
          scheduled: bool, target) -> bool:
    """Whether a request is of the kind that an emergency can cover."""
    return (jr and sso and origins.normalize(origin) in (origins.WEB, origins.IDP)
            and tier in ("rw", "ddl") and not unmasked and not scheduled
            and target.engine == jr_dba.ENGINE and not jr_dba.is_closed(target)
            and not jr_dba.is_free(target))


def _outside(sql: str, target, database: str) -> str | None:
    """Why the session does not cover this text, or None when it does."""
    report, _ = jr_dba.analyze(sql, engine=jr_dba.ENGINE, free=False)
    statement = emergency_scope.outside(report)
    if statement:
        return ("The emergency session does not cover this statement, so the whole request "
                f"waits for a super-admin: {statement}")
    views = frozenset(r["n"] for r in db.fetch_all(
        "SELECT lower(table_name) AS n FROM schema_tables "
        " WHERE target_server_id = %s AND database_name = %s AND relkind IN ('v', 'm')",
        (target.id, database)))
    statement = emergency_scope.masked_copy_in(report, views)
    if statement:
        return ("This statement can store a masked column under another name, so the whole "
                f"request waits for a super-admin: {statement}")
    return None


def preview(principal_id: str, sql: str, *, tier: str, sso: bool, origin: str | None,
            target, database: str) -> tuple[bool, str | None]:
    """(covered, note) for the editor. It writes nothing. `admit` decides."""
    if not _asks(jr=True, sso=sso, origin=origin, tier=tier, unmasked=False,
                 scheduled=False, target=target):
        return False, None
    if not enabled() or current(principal_id) is None:
        return False, None
    why = _outside(sql, target, database)
    return why is None, why


def admit(cur, prep) -> tuple[dict | None, str | None]:
    """(session, note) for a request that is about to be stored, in the
    transaction that stores it. A session means: it runs with no approval. A
    note says why an open session does not cover it."""
    if not _asks(jr=prep.jr, sso=prep.sso, origin=prep.origin, tier=prep.required_mode,
                 unmasked=prep.unmasked, scheduled=prep.sched_for is not None,
                 target=prep.target):
        return None, None
    cur.execute(f"SELECT id FROM emergency_session WHERE principal_id = %s AND {_OPEN}",
                (prep.user_id,))
    row = cur.fetchone()
    session = hold(cur, row["id"], prep.user_id) if row else None
    if session is None:
        return None, None
    why = _outside(prep.query, prep.target, prep.database)
    if why:
        return None, why
    cur.execute("SELECT count(*) AS n FROM requests WHERE emergency_id = %s", (session["id"],))
    most = cfg.get_int("emergency_max_requests", 100)
    if cur.fetchone()["n"] >= most:
        return None, (f"The emergency session reached its limit of {most} requests, so this "
                      "request waits for a super-admin.")
    return session, None


# ---- the sweep --------------------------------------------------------------

def sweep() -> None:
    """Close the sessions whose time ended, warn before the end, and write the
    result notice of each finished request. Safe in two processes at once."""
    with db.transaction() as cur:
        cur.execute(f"SELECT {_COLS} FROM emergency_session "
                    " WHERE closed_at IS NULL AND ends_at <= clock_timestamp() "
                    "   FOR UPDATE SKIP LOCKED")
        for session in cur.fetchall():
            _finish(cur, session, "ended", None, None)
        cur.execute("UPDATE emergency_session SET warned_at = NOW() WHERE id IN ("
                    "SELECT id FROM emergency_session "
                    " WHERE closed_at IS NULL AND warned_at IS NULL "
                    "   AND ends_at <= NOW() + make_interval(mins => %s) "
                    "   FOR UPDATE SKIP LOCKED) "
                    f"RETURNING {_COLS}", (WARN_MINUTES,))
        for session in cur.fetchall():
            note(cur, "ending", session["principal_id"], session_id=session["id"],
                 payload={"ends_at": session["ends_at"],
                          "can_extend": session["extended_at"] is None})
        # From the request row, so a run that died with its process is in it.
        cur.execute(
            "INSERT INTO jr_event_outbox (kind, principal_id, session_id, request_id, payload) "
            "SELECT 'run_finished', r.requester_slack_id, r.emergency_id, r.id, "
            "       jsonb_build_object('status', r.status, 'rows', r.row_count, "
            "                          'started', r.executed_at IS NOT NULL, "
            "                          'basis', r.jr_basis) "
            "  FROM requests r "
            # A run on a power grant (migration 242) sends the same notice.
            " WHERE (r.emergency_id IS NOT NULL OR r.jr_basis = 'power') "
            "   AND r.status IN ('completed', 'failed', 'cancelled', 'awaiting_dba_manual') "
            "   AND NOT EXISTS (SELECT 1 FROM jr_event_outbox o "
            "                    WHERE o.request_id = r.id AND o.kind = 'run_finished') "
            "ON CONFLICT DO NOTHING")

