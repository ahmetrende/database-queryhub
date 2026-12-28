"""Changes that a Jr DBA asks for and a super-admin approves (migration 245).

A Jr DBA cannot change settings, people, access or roles. This module lets the
person ask. The rules:

1. The request is one call of one admin route: method, path and body. `ROUTES`
   lists the routes. A route that is not in the list cannot be asked for.
2. An approval calls the same route function, with the claims of the
   super-admin. So the route makes its own checks and writes its own audit row,
   and the requester gets no power.
3. A request never touches the requester, another Jr DBA, or the bot's own
   database. The logging, audit, emergency and kill switch settings are closed
   too. These rules are asked twice: at the request and at the approval.
4. Only a super-admin decides, and never on their own request. A request that
   waits for more than `VALID_DAYS` days cannot be approved.
5. One claim (`status = 'pending'`) starts the run, so two approvals never run
   one request twice.
6. Read access (RO) is the exception. A Jr DBA gives it to another person, and
   makes it longer, with no approval (`check_gives_read`). A Jr DBA also decides
   an access request for RO. Every other change of access waits.

The routes live in the web package. `web/routes_changes.py` gives this module
what it needs from there.
"""
from __future__ import annotations

import json
import logging

from . import admins, audit, db, jr_dba, local_users

log = logging.getLogger(__name__)

VALID_DAYS = 7
MAX_PENDING = 20
MAX_BODY = 64 * 1024
REASON_MIN, REASON_MAX = 10, 1000

# (method, route template below /api/admin) -> what the change does.
ROUTES: dict[tuple[str, str], str] = {
    ("PUT", "/config"): "Change settings",
    ("POST", "/grants"): "Give access",
    ("PATCH", "/grants/{gid}"): "Change the end of access",
    ("DELETE", "/grants/{gid}"): "Remove access",
    ("POST", "/grants/fleet"): "Give read access to every server",
    ("DELETE", "/grants/fleet/{gid}"): "Remove access to every server",
    ("POST", "/teams"): "Create a team",
    ("PUT", "/teams/{team_id}"): "Change a team",
    ("DELETE", "/teams/{team_id}"): "Delete a team",
    ("POST", "/people"): "Add a person",
    ("PUT", "/people/{slack_id}/teams"): "Change the teams of a person",
    ("POST", "/people/{slack_id}/copy-access"): "Copy access to a person",
    ("PUT", "/people/{slack_id}/row-limit"): "Set the row limit of a person",
    ("DELETE", "/people/{slack_id}/row-limit"): "Remove the row limit of a person",
    ("POST", "/auto-grants"): "Create an auto-approve rule",
    ("POST", "/auto-grants/bulk"): "Create auto-approve rules",
    ("PATCH", "/auto-grants/{grant_id}"): "Switch an auto-approve rule on or off",
    ("DELETE", "/auto-grants/{grant_id}"): "Remove an auto-approve rule",
    ("POST", "/scopes"): "Set the admin scope of a person",
    ("PUT", "/scopes/{admin_id}"): "Change the admin scope of a person",
    ("DELETE", "/scopes/{admin_id}"): "Remove the admin scope of a person",
    ("POST", "/roles"): "Give a role",
    ("PATCH", "/roles/{role_id}"): "Change a role",
    ("DELETE", "/roles/{role_id}"): "Remove a role",
}

# Settings that a request cannot change. They write or show the log, or they
# decide what a Jr DBA can do with no approval. `requestable_setting` also
# closes every key that the settings screen does not know by name.
CLOSED_SETTINGS = frozenset({
    "log_level", "query_plan_logging", "sql_audit_comment",
    "auto_approve_feed_channel", "kill_switch", "kill_switch_message",
    # The sign-in and the service door decide who a person is.
    "web_auth_slack_enabled", "web_cookie_secure", "web_base_url",
    "web_employment_outage_until", "slack_own_ui_super_admin_only",
    "slack_own_ui_allowed_users", "service_door_enabled", "service_access_write",
    "service_write_max_per_hour", "service_dm_max_per_hour",
    "service_sql_mode", "service_sql_allowed_sources", "service_sql_max_per_hour",
})
_CLOSED_WORDS = frozenset({"log", "logs", "logging", "audit", "emergency", "jr",
                           "token", "secret", "password", "key", "keys"})
HIDDEN = "(hidden)"


class Refused(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def requestable_setting(key: str, known) -> bool:
    return (key in known and key not in CLOSED_SETTINGS
            and not _CLOSED_WORDS & set(key.lower().split("_")))


def is_secret_setting(key: str) -> bool:
    """A setting whose value only a super-admin reads."""
    words = set(key.lower().split("_"))
    # `web_access_token_minutes` is a time. Every other token, password or key
    # is hidden, also one that a later version adds.
    return bool(words & {"token", "secret", "password", "key", "keys"}
                and not words & {"minutes", "hours", "days"})


# ---- who a request may touch ------------------------------------------------

def check_people(requester: str, people) -> None:
    """Rule 3. `people` is every person whose access or role changes. Some
    routes find a person by any sign-in id, so every id of the person counts."""
    named = {p for p in people if p}
    named |= {r["pid"] for r in db.fetch_all(
        "SELECT DISTINCT other.external_id AS pid FROM principal_identity i "
        "  JOIN principal_identity other ON other.principal_id = i.principal_id "
        " WHERE i.external_id = ANY(%s)", (sorted(named),))} if named else set()
    if any(p == requester or jr_dba.is_jr(p) for p in named):
        raise Refused(403, "own_access",
                      "Refused: this change touches your own access or the access "
                      "of a Jr DBA. A super-admin makes such a change.")


def check_gives_read(giver: str, people, target_id: int | None) -> None:
    """Rule 6: whether this Jr DBA gives RO on this connection to these people
    alone. `Refused` means that a super-admin decides.

    - Rule 3 holds: not the giver, not another Jr DBA.
    - QueryHub knows the person, and the person is enabled. A new person is
      its own request.
    - The person has no higher access there. A grant of a person replaces the
      one before it and beats the access of the team, so an RO grant would take
      the write access away.
    - The giver can approve RO there (`admins.can_approve`), so a
      super-admin-only connection stays closed.
    """
    from . import grants, service_writes, teams
    named = [p for p in people if p]
    if not named:
        raise Refused(400, "bad_request", "Name at least one person.")
    check_people(giver, named)
    if target_id is not None and target_id in grants.control_plane_target_ids():
        raise Refused(403, "forbidden",
                      "Refused: that connection is the bot's own database.")
    for person in named:
        if service_writes.person_state(person) != "enabled":
            raise Refused(403, "needs_super_admin",
                          "Refused: this person is new or disabled. A super-admin decides.")
        if not admins.can_approve(giver, {"required_tier": "ro",
                                          "target_server_id": target_id,
                                          "requester_slack_id": person}):
            raise Refused(403, "needs_super_admin",
                          "Refused: only a super-admin gives access on this connection.")
        if target_id is None:
            continue
        held = teams.effective_grant_for_user(person, target_id)
        if held and held["mode"] != "ro":
            raise Refused(403, "needs_super_admin",
                          "Refused: this person has more than RO on this connection. "
                          "An RO grant would lower it, so a super-admin decides.")


def team_people(team_id: int) -> set[str]:
    """The accounts in a team, in the model that is in use."""
    from . import teams
    if teams.use_v2():
        rows = db.fetch_all(
            "SELECT i.external_id AS pid FROM team_member m "
            "  JOIN principal_identity i ON i.principal_id = m.principal_id "
            "   AND i.provider = 'slack' AND NOT i.is_deleted "
            " WHERE m.team_id = %s AND NOT m.is_deleted", (team_id,))
    else:
        rows = db.fetch_all("SELECT slack_user_id AS pid FROM team_members "
                            " WHERE team_id = %s", (team_id,))
    return {r["pid"] for r in rows}


# ---- the life of a request --------------------------------------------------

_COLS = ("id, requester_id, requester_name, method, path, body, title, reason, "
         "status, created_at, decided_by, decided_name, decided_at, "
         "decision_note, finished_at, error, posted, "
         f"(created_at <= NOW() - INTERVAL '{VALID_DAYS} days') AS too_old")


def ask(requester: str, name: str | None, *, method: str, path: str, body: dict | None,
        title: str, reason: str | None) -> dict:
    said = (reason or "").strip()
    if not REASON_MIN <= len(said) <= REASON_MAX:
        raise Refused(400, "reason_required",
                      f"Write a reason of {REASON_MIN} to {REASON_MAX} characters.")
    stored = json.dumps(body) if body is not None else None
    if stored is not None and len(stored) > MAX_BODY:
        raise Refused(400, "bad_request", "This change is too large for one request.")
    with db.transaction() as cur:
        # One lock for each person, so the two checks below count correctly.
        cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",
                    ("admin_change:" + requester,))
        cur.execute("SELECT id, (method = %s AND path = %s "
                    "            AND body IS NOT DISTINCT FROM %s::jsonb) AS same "
                    "  FROM admin_change_request "
                    " WHERE requester_id = %s AND status = 'pending' "
                    f"   AND created_at > NOW() - INTERVAL '{VALID_DAYS} days'",
                    (method, path, stored, requester))
        waiting = cur.fetchall()
        same = next((r for r in waiting if r["same"]), None)
        if same is not None:
            raise Refused(409, "already_asked",
                          f"You asked for this change already (request {same['id']}). "
                          "It waits for a super-admin.")
        if len(waiting) >= MAX_PENDING:
            raise Refused(409, "too_many",
                          f"You have {len(waiting)} requests that wait. Withdraw one "
                          "or wait for a decision.")
        cur.execute("INSERT INTO admin_change_request (requester_id, requester_name, "
                    "       method, path, body, title, reason) "
                    "VALUES (%s, %s, %s, %s, %s::jsonb, %s, %s) "
                    f"RETURNING {_COLS}",
                    (requester, name, method, path, stored, title, said))
        row = cur.fetchone()
        audit.log_in(cur, None, requester, name, "admin_change_asked",
                     {"change_request_id": row["id"], "method": method, "path": path,
                      "body": body, "title": title, "reason": said})
    return row


def get(request_id: int) -> dict | None:
    return db.fetch_one(f"SELECT {_COLS} FROM admin_change_request WHERE id = %s",
                        (request_id,))


def listed(requester: str | None = None, limit: int = 100) -> list[dict]:
    """The requests that wait, then the newest others. `requester` keeps the
    requests of one person."""
    return db.fetch_all(
        f"SELECT {_COLS} FROM admin_change_request "
        " WHERE (%s::text IS NULL OR requester_id = %s) "
        " ORDER BY status <> 'pending', id DESC LIMIT %s",
        (requester, requester, limit))


def withdraw(request_id: int, requester: str, name: str | None) -> dict:
    with db.transaction() as cur:
        cur.execute("UPDATE admin_change_request SET status = 'withdrawn', "
                    "       finished_at = NOW() "
                    " WHERE id = %s AND requester_id = %s AND status = 'pending' "
                    f"RETURNING {_COLS}", (request_id, requester))
        row = cur.fetchone()
        if row is None:
            raise Refused(409, "already_decided",
                          "This request does not wait any more, or it is not yours.")
        audit.log_in(cur, None, requester, name, "admin_change_withdrawn",
                     {"change_request_id": request_id})
    return row


def check_decider(row: dict | None, uid: str) -> dict:
    """The request that `uid` may decide now, or `Refused`."""
    if row is None:
        raise Refused(404, "not_found", "No such change request.")
    if not admins.is_super_admin(uid):
        raise Refused(403, "forbidden", "Refused: you need super-admin access.")
    if row["requester_id"] == uid:
        raise Refused(403, "forbidden",
                      "Refused: this is your own request. Another super-admin decides.")
    if row["status"] != "pending":
        raise Refused(409, "already_decided",
                      f"This request does not wait any more. Its status is {row['status']}.")
    return row


def check_still_valid(row: dict) -> None:
    """What an approval needs and a denial does not."""
    if row["too_old"]:
        raise Refused(409, "too_old",
                      f"This request is older than {VALID_DAYS} days. "
                      "The person must ask again.")
    if not jr_dba.is_jr(row["requester_id"]):
        raise Refused(409, "not_jr_dba",
                      "The requester is not a Jr DBA any more. Deny this request.")


def claim(row: dict, uid: str, name: str | None, *, approve: bool,
          note: str | None) -> dict:
    """Take the request out of the queue. After an approval the caller runs
    the route and calls `finish`."""
    status = "applying" if approve else "denied"
    said = (note or "").strip()[:REASON_MAX] or None
    with db.transaction() as cur:
        cur.execute("UPDATE admin_change_request SET status = %s, decided_by = %s, "
                    "       decided_name = %s, decided_at = NOW(), decision_note = %s, "
                    "       finished_at = CASE WHEN %s THEN NULL ELSE NOW() END "
                    " WHERE id = %s AND status = 'pending' "
                    f"RETURNING {_COLS}",
                    (status, uid, name, said, approve, row["id"]))
        got = cur.fetchone()
        if got is None:
            raise Refused(409, "already_decided", "Another person decided this request.")
        audit.log_in(cur, None, uid, name,
                     "admin_change_approved" if approve else "admin_change_denied",
                     {"change_request_id": row["id"], "requester": row["requester_id"],
                      "method": row["method"], "path": row["path"],
                      "title": row["title"], "note": said})
    return got


def finish(row: dict, uid: str, name: str | None, error: str | None) -> dict:
    """Write what the route answered. `error` is None for a change that is done."""
    with db.transaction() as cur:
        cur.execute("UPDATE admin_change_request SET status = %s, error = %s, "
                    "       finished_at = NOW() "
                    " WHERE id = %s AND status = 'applying' "
                    f"RETURNING {_COLS}",
                    ("failed" if error else "applied", error, row["id"]))
        got = cur.fetchone()
        if error:
            audit.log_in(cur, None, uid, name, "admin_change_failed",
                         {"change_request_id": row["id"], "error": error})
    return got or row


# ---- Slack: one message for each super-admin, edited in place -----------------

_SAY = {"pending": ":hourglass_flowing_sand: Waits for a super-admin",
        "applying": ":gear: Approved. The change runs now",
        "applied": ":white_check_mark: Approved and done",
        "failed": ":x: Approved, but the change failed",
        "denied": ":no_entry: Denied",
        "withdrawn": ":leftwards_arrow_with_hook: Withdrawn by the requester"}


def slack_text(row: dict, lines: list[tuple[str, str]]) -> str:
    from .slack_app.notifications import esc
    out = [f"*Change request {row['id']}: {esc(row['title'])}*",
           f"• From: {esc(row['requester_name'] or row['requester_id'])}"]
    out += [f"• {esc(k)}: {esc(v)[:300]}" for k, v in lines[:10]]
    if len(lines) > 10:
        out.append(f"• {len(lines) - 10} more lines on the web page")
    out += [f"• Reason: {esc(row['reason'])}", f"• Status: {_SAY[row['status']]}"]
    if row.get("decided_by"):
        out.append(f"• Decided by: {esc(row['decided_name'] or row['decided_by'])}")
    for label, key in (("Note", "decision_note"), ("Error", "error")):
        if row.get(key):
            out.append(f"• {label}: {esc(row[key])}")
    if row["status"] == "pending":
        out.append("Open QueryHub, Admin, Requests and approvals to decide.")
    return "\n".join(out)


def tell(client, row: dict, lines: list[tuple[str, str]]) -> None:
    """Post the request to every super-admin, or edit the messages that exist.
    The requester gets one message with the decision. Never raises: the web
    page shows the same facts when Slack is off."""
    if client is None:
        return
    try:
        from .emergency_notices import super_admins
        from .slack_app import notifications
        text = slack_text(row, lines)
        if not row.get("posted"):
            posted = []
            for who in filter(local_users.has_slack, super_admins()):
                try:
                    channel = client.conversations_open(users=who)["channel"]["id"]
                    sent = notifications._post(client, channel=channel, text=text)
                    if sent:
                        posted.append({"channel": sent["channel"], "ts": sent["ts"]})
                except Exception:
                    log.exception("change request %s: DM to %s failed", row["id"], who)
            db.execute("UPDATE admin_change_request SET posted = %s::jsonb WHERE id = %s",
                       (json.dumps(posted), row["id"]))
        else:
            for m in row["posted"]:
                try:
                    notifications._update(client, channel=m["channel"], ts=m["ts"], text=text)
                except Exception:
                    log.exception("change request %s: Slack edit failed", row["id"])
        if row["status"] in ("applied", "failed", "denied"):
            notifications.dm_requester(client, row["requester_id"], text)
    except Exception:
        log.exception("change request %s: Slack notice failed", row["id"])
