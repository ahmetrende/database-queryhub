"""The rules of a write through the service door, apart from HTTP.

`web/routes_service.py` runs the write routes. This module holds what those
routes decide with, so that a test can reach each rule without a web app:

1. `mode()` and `max_per_hour()`: the two settings of migration 228.
2. `writes_last_hour()`: the rate limit counts the audit rows of the service.
3. The Idempotency-Key store: `stored`, `lock_in`, `stored_in`, `store_in`.
4. The person checks: `person_state`, `check_on_behalf_of`, `approver_in_scope`.
5. `tier_rule()`: the rule for production RW, DDL and super-admin-only
   connections. A service never writes one of these. A person does it in
   the QueryHub UI.
6. The approver DM: the person that the service names as the approver sees
   each change at once, so a false claim shows.

docs/AUTH.md section 10 has the whole flow.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re

from . import admins, db, requesters
from . import config as cfg

log = logging.getLogger(__name__)

#: The values of `service_access_write`. Any other value reads as off.
MODES = ("off", "shadow", "staging", "on")

DEFAULT_MAX_PER_HOUR = 20
MAX_PER_HOUR_RANGE = (1, 1000)

#: How long an answer stays in `service_idempotency`.
KEEP_DAYS = 7

#: The audit actions that one write call of a service can leave. The rate
#: limit counts them. A dry run writes no audit row, so it does not count.
COUNTED_ACTIONS = (
    "access_granted", "grant_expiry_changed", "access_revoked",
    "auto_approve_granted", "auto_approve_expiry_changed", "auto_approve_revoked",
    "service_write_planned", "service_write_refused",
)

_KEY_RE = re.compile(r"^[\x21-\x7e]{1,128}$")


class Refused(Exception):
    """A write that the service door refuses. The route turns it into the
    error envelope with this status and code."""

    def __init__(self, status: int, code: str, message: str, **extra):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.extra = extra


def mode() -> str:
    """`service_access_write`. An unset or unknown value reads as off."""
    try:
        val = (cfg.get_setting("service_access_write", "off") or "off").strip().lower()
    except Exception:
        log.warning("could not read service_access_write. Using off", exc_info=True)
        return "off"
    return val if val in MODES else "off"


def max_per_hour() -> int:
    """`service_write_max_per_hour`, from 1 to 1000. Any other value is 20."""
    lo, hi = MAX_PER_HOUR_RANGE
    try:
        n = cfg.get_int("service_write_max_per_hour", DEFAULT_MAX_PER_HOUR)
    except Exception:
        log.warning("could not read service_write_max_per_hour. Using %s",
                    DEFAULT_MAX_PER_HOUR, exc_info=True)
        return DEFAULT_MAX_PER_HOUR
    if not isinstance(n, int) or not lo <= n <= hi:
        log.warning("service_write_max_per_hour is %r, outside %s to %s. Using %s",
                    n, lo, hi, DEFAULT_MAX_PER_HOUR)
        return DEFAULT_MAX_PER_HOUR
    return n


def writes_last_hour(actor_id: str) -> int:
    """The audit rows that this service wrote in the last hour, refused and
    planned calls included."""
    row = db.fetch_one(
        "SELECT count(*) AS n FROM audit_log "
        " WHERE actor_slack_id = %s AND action = ANY(%s) "
        "   AND created_at > NOW() - interval '1 hour'",
        (actor_id, list(COUNTED_ACTIONS)))
    return int((row or {}).get("n") or 0)


# ---- Idempotency-Key ----------------------------------------------------------

def valid_key(key: str | None) -> bool:
    """1 to 128 printable ASCII characters, with no space."""
    return bool(key) and bool(_KEY_RE.match(key or ""))


def body_hash(method: str, path: str, body) -> str:
    """The sha256 of one call: its method, its path and its body.

    A JSON object is hashed in a canonical form, so that the order of its
    keys and its white space do not change the hash."""
    if isinstance(body, (dict, list)):
        text = json.dumps(body, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False)
    elif isinstance(body, bytes):
        text = body.decode("utf-8", "replace")
    else:
        text = "" if body is None else str(body)
    return hashlib.sha256(f"{method.upper()} {path}\n{text}".encode()).hexdigest()


def stored(service_name: str, key: str) -> dict | None:
    """The kept answer for this key, or None. Read outside a transaction."""
    return db.fetch_one(
        "SELECT body_sha256, status, response FROM service_idempotency "
        " WHERE service_name = %s AND idem_key = %s", (service_name, key))


def lock_in(cur, service_name: str, key: str) -> None:
    """Serialize two calls with the same key until the transaction ends."""
    cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (f"service-idem:{service_name}:{key}",))


def stored_in(cur, service_name: str, key: str) -> dict | None:
    """`stored`, on the cursor that holds the lock."""
    cur.execute(
        "SELECT body_sha256, status, response FROM service_idempotency "
        " WHERE service_name = %s AND idem_key = %s", (service_name, key))
    return cur.fetchone()


def store_in(cur, service_name: str, key: str, digest: str, status: int,
             response: dict | None) -> None:
    """Keep a successful answer. Old rows go in the same transaction."""
    cur.execute("DELETE FROM service_idempotency "
                " WHERE created_at < NOW() - make_interval(days => %s)", (KEEP_DAYS,))
    cur.execute(
        "INSERT INTO service_idempotency "
        "  (service_name, idem_key, body_sha256, status, response) "
        "VALUES (%s, %s, %s, %s, %s::jsonb)",
        (service_name, key, digest, status,
         json.dumps(response) if response is not None else None))


def replay_or_refuse(kept: dict | None, digest: str) -> dict | None:
    """The kept answer when the body is the same. 409 when it is not."""
    if kept is None:
        return None
    if kept["body_sha256"] != digest:
        raise Refused(409, "idempotency_conflict",
                      "Refused: this Idempotency-Key came before with another "
                      "body. Send a new key for a new change.")
    return kept


# ---- people -------------------------------------------------------------------

def person_state(principal_id: str) -> str | None:
    """`enabled`, `disabled`, or None when QueryHub does not know the person.

    An admin is enabled. A requester row is enabled or disabled as it says."""
    row = db.fetch_one("SELECT enabled FROM requesters WHERE slack_user_id = %s",
                       (principal_id,))
    if row is not None and row["enabled"]:
        return "enabled"
    if admins.is_admin(principal_id):
        return "enabled"
    if row is not None:
        return "disabled"
    return None


def person_name(principal_id: str) -> str | None:
    row = db.fetch_one(
        "SELECT COALESCE(r.name, a.name) AS name "
        "  FROM (SELECT %s AS pid) p "
        "  LEFT JOIN requesters r ON r.slack_user_id = p.pid "
        "  LEFT JOIN admins a ON a.slack_user_id = p.pid", (principal_id,))
    return (row or {}).get("name")


def check_on_behalf_of(on_behalf_of: str, subject: str | None) -> None:
    """Step 8 of the contract: the approver is a live person, and is not the
    person who gets the change."""
    if not (requesters.is_allowed(on_behalf_of)
            or admins.holds_approval_role(on_behalf_of)):
        raise Refused(403, "approver_invalid",
                      "Refused: onBehalfOf is not a live QueryHub person.")
    if subject is not None and on_behalf_of == subject:
        raise Refused(403, "self_grant_refused",
                      "Refused: onBehalfOf and subject are the same person. "
                      "Another person must approve this change.")


def check_subject(subject: str) -> None:
    """A service gives access only to a person that QueryHub has and that is
    enabled. A disabled person was closed on purpose, so a person decides."""
    state = person_state(subject)
    if state is None:
        raise Refused(404, "not_found",
                      "Refused: QueryHub does not know this person. "
                      "Add the person first.")
    if state == "disabled":
        raise Refused(403, "needs_human",
                      "Refused: this person is disabled in QueryHub. A person "
                      "decides in the QueryHub UI.")


def approver_in_scope(on_behalf_of: str, *, tier: str, target_id: int,
                      subject: str) -> bool:
    """The two checks of the Approve button of an access request in Slack:
    `admins.is_admin`, then `admins.can_approve` with the tier, the target and
    the person (`handle_access_approve`, `_admin_in_scope`). A pod lead who is
    only an approver does not pass, as in Slack."""
    if not admins.is_admin(on_behalf_of):
        return False
    return admins.can_approve(on_behalf_of, {
        "required_tier": tier,
        "target_server_id": target_id,
        "requester_slack_id": subject,
    })


def check_approver(on_behalf_of: str, *, tier: str, target_id: int,
                   subject: str) -> None:
    if not approver_in_scope(on_behalf_of, tier=tier, target_id=target_id,
                             subject=subject):
        raise Refused(403, "approver_out_of_scope",
                      "Refused: onBehalfOf cannot approve this tier on this "
                      "connection for this person.")


def tier_rule(*, tier: str, env: str, super_admin_only: bool) -> None:
    """Section 6 of the contract, choice A. The service door never gives DDL,
    never gives RW on production, and never writes on a super-admin-only
    connection. A person does these in the QueryHub UI."""
    if tier == "ddl":
        raise Refused(403, "needs_human",
                      "Refused: QueryHub does not give DDL through a service. "
                      "A person gives it in the QueryHub UI.")
    if super_admin_only:
        raise Refused(403, "needs_human",
                      "Refused: only a super-admin gives access on this "
                      "connection, in the QueryHub UI.")
    if tier == "rw" and env == "production":
        raise Refused(403, "needs_human",
                      "Refused: RW on a production connection is given by a "
                      "person in the QueryHub UI.")


# ---- the approver DM ------------------------------------------------------------

def display_name(service_name: str) -> str:
    """`kahya` -> `Kahya`, for a message that people read."""
    return service_name[:1].upper() + service_name[1:]


def approver_message(service: str, what: str, request_ref: str) -> str:
    return (f"{service} used your approval: {what}. Ref: {request_ref}. "
            "If you did not approve this, tell the DBA team.")


def send_dm(user_id: str, text: str) -> None:
    """Best effort. A failed DM never undoes a committed change."""
    if not getattr(cfg.ENV, "slack_enabled", True):
        return
    try:
        from slack_sdk.web import WebClient

        client = WebClient(token=cfg.ENV.slack_bot_token)
        opened = client.conversations_open(users=user_id)
        client.chat_postMessage(channel=opened["channel"]["id"], text=text)
    except Exception:
        log.exception("service write DM failed for %s", user_id)
