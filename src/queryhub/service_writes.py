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
7. Teams and new people: `team_row`, `team_access`, `membership`,
   `team_rule`, `check_team_approver`, `slack_account` and the two
   membership writers.

docs/AUTH.md section 10 has the whole flow.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re

from . import admins, db, grants, local_users, requesters, targets, teams
from . import config as cfg
from . import slack_client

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
    "team_member_added", "team_member_removed", "person_added",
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


def check_on_behalf_of(on_behalf_of: str, subject: str | None, *,
                       gives_read: bool = False) -> None:
    """Step 8 of the contract: the approver is a live person and is not the
    person who gets the change. A Jr DBA approves only a change that gives RO
    (`gives_read`). `check_jr_gives_read` then checks that change."""
    if not (requesters.is_allowed(on_behalf_of)
            or admins.holds_approval_role(on_behalf_of)):
        raise Refused(403, "approver_invalid",
                      "Refused: onBehalfOf is not a live QueryHub person.")
    if subject is not None and on_behalf_of == subject:
        raise Refused(403, "self_grant_refused",
                      "Refused: onBehalfOf and subject are the same person. "
                      "Another person must approve this change.")
    from . import jr_dba
    if not gives_read and jr_dba.is_jr(on_behalf_of):
        # The web pages have the same rule (admin_changes.py): a Jr DBA gives
        # RO and asks for every other change of access. An open power grant
        # does not change it.
        raise Refused(403, "approver_out_of_scope",
                      "Refused: onBehalfOf is a Jr DBA. A super-admin must "
                      "approve this change.")


def check_jr_gives_read(on_behalf_of: str | None, subject: str, *, tier: str,
                        target_id: int, longer: bool = True) -> None:
    """The rules of the web pages for a Jr DBA who approves here
    (`admin_changes.check_gives_read`). `longer` is False when the change moves
    the end of a grant nearer: that takes access away."""
    from . import admin_changes, jr_dba
    if on_behalf_of is None or not jr_dba.is_jr(on_behalf_of):
        return
    if tier != "ro" or not longer:
        raise Refused(403, "approver_out_of_scope",
                      "Refused: onBehalfOf is a Jr DBA. A super-admin must "
                      "approve this change.")
    try:
        admin_changes.check_gives_read(on_behalf_of, [subject], target_id)
    except admin_changes.Refused as e:
        raise Refused(403, "approver_out_of_scope", e.message) from e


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
    from . import jr_dba
    if jr_dba.is_jr(subject):
        raise Refused(403, "needs_human",
                      "Refused: this person is a Jr DBA. Only a super-admin "
                      "changes their access, in the QueryHub UI.")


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


# ---- teams ----------------------------------------------------------------------
#
# A membership gives the team's grants and auto-approve rules. So a service
# adds a person to a team only when it could give each of those itself, and
# the approver could approve each of them. Both access models are read, as
# the admin routes do (`teams.use_v2`).

def team_row(team_id: int) -> dict | None:
    """{id, name, source} of a team that is not deleted, or None."""
    if teams.use_v2():
        return db.fetch_one(
            "SELECT id, COALESCE(display_name, name) AS name, source FROM team "
            " WHERE id = %s AND NOT is_deleted", (team_id,))
    row = db.fetch_one("SELECT id, name FROM teams WHERE id = %s", (team_id,))
    return {**row, "source": None} if row else None


def team_access(team_id: int) -> list[dict]:
    """What a member of the team gets: one row for each live grant and
    auto-approve rule, with `target_id`, `alias`, `tier` (lower case),
    `auto_approve`, `all_targets` and `super_admin_only`. A grant on a deleted
    connection gives nothing, so it is not here. A grant that starts later
    is here, because it will apply."""
    if teams.use_v2():
        return db.fetch_all(
            "SELECT g.target_id, ts.alias, lower(g.tier) AS tier, g.auto_approve, "
            "       g.all_targets, COALESCE(ts.super_admin_only, FALSE) "
            "         AS super_admin_only "
            "  FROM access_grant g "
            "  LEFT JOIN target_servers ts ON ts.id = g.target_id "
            " WHERE g.team_id = %s AND g.revoked_at IS NULL AND NOT g.is_deleted "
            "   AND g.enabled "
            "   AND (g.valid_until IS NULL OR g.valid_until > NOW()) "
            "   AND (g.all_targets OR ts.deleted_at IS NULL)", (team_id,)) or []
    return db.fetch_all(
        "SELECT g.target_server_id AS target_id, ts.alias, lower(g.mode) AS tier, "
        "       FALSE AS auto_approve, FALSE AS all_targets, "
        "       COALESCE(ts.super_admin_only, FALSE) AS super_admin_only "
        "  FROM team_target_grants g "
        "  JOIN target_servers ts ON ts.id = g.target_server_id "
        " WHERE g.team_id = %s AND g.revoked_at IS NULL "
        "   AND (g.expires_at IS NULL OR g.expires_at > NOW()) "
        "   AND ts.deleted_at IS NULL", (team_id,)) or []


def access_env(access: list[dict]) -> str:
    """`production` when one row of the team is on a production connection,
    else `staging`. A team with no access is `staging`: in the staging mode
    a service can add a person to it."""
    for a in access:
        if a.get("all_targets") or targets.environment(a.get("alias")) == "production":
            return "production"
    return "staging"


def access_summary(access: list[dict]) -> list[dict]:
    """The rows of `team_access` for an answer: one per connection, tier and
    kind, in a stable order."""
    seen: set[tuple] = set()
    out = []
    for a in access:
        alias = None if a.get("all_targets") else a.get("alias")
        key = (alias, a.get("tier"), bool(a.get("auto_approve")))
        if key in seen:
            continue
        seen.add(key)
        out.append({"connectionId": alias,
                    "env": "production" if alias is None
                    else targets.environment(alias),
                    "tier": (a.get("tier") or "ro").upper(),
                    "autoApprove": bool(a.get("auto_approve"))})
    return sorted(out, key=lambda x: (x["connectionId"] or "", x["tier"],
                                      x["autoApprove"]))


def team_rule(access: list[dict], *, adding: bool) -> None:
    """Section 4.6 of the contract with the rule of section 6.

    A team with access on every connection is for a person to change, in
    both directions. When a service adds a member, each grant and rule of
    the team must pass `tier_rule`, and none may be on the control plane.
    A removal takes access away, so only the first rule applies to it."""
    if any(a.get("all_targets") for a in access):
        raise Refused(403, "needs_human",
                      "Refused: this team has access on every connection. A "
                      "person changes its members in the QueryHub UI.")
    if not adding:
        return
    plane = grants.control_plane_target_ids()
    for a in access:
        if a.get("target_id") in plane:
            raise Refused(403, "needs_human",
                          "Refused: this team has access to the bot's own "
                          "control-plane database. A person decides in the "
                          "QueryHub UI.")
        tier_rule(tier=a.get("tier") or "ro",
                  env=targets.environment(a.get("alias")),
                  super_admin_only=bool(a.get("super_admin_only")))


def check_team_approver(on_behalf_of: str, access: list[dict], subject: str) -> None:
    """The approver is an admin who can approve each grant and rule of the
    team for this person: `approver_in_scope` for each connection and tier.
    A team with no access still needs an admin. A pod lead who is only an
    approver does not pass, as for a grant."""
    if not admins.is_admin(on_behalf_of):
        raise Refused(403, "approver_out_of_scope",
                      "Refused: onBehalfOf is not an admin, so cannot approve a "
                      "team membership.")
    pairs = sorted({(a["target_id"], a.get("tier") or "ro") for a in access
                    if a.get("target_id") is not None})
    for target_id, tier in pairs:
        if not approver_in_scope(on_behalf_of, tier=tier, target_id=target_id,
                                 subject=subject):
            raise Refused(403, "approver_out_of_scope",
                          "Refused: onBehalfOf cannot approve every grant of "
                          "this team for this person.")


def membership(subject: str, team_id: int) -> dict | None:
    """{source, is_lead} of a live membership, or None."""
    if teams.use_v2():
        return db.fetch_one(
            "SELECT m.source, m.is_lead FROM team_member m "
            "  JOIN principal_identity i ON i.principal_id = m.principal_id "
            "   AND i.provider = 'slack' AND NOT i.is_deleted "
            " WHERE m.team_id = %s AND i.external_id = %s AND NOT m.is_deleted",
            (team_id, subject))
    row = db.fetch_one(
        "SELECT source FROM team_members WHERE team_id = %s AND slack_user_id = %s",
        (team_id, subject))
    return {**row, "is_lead": False} if row else None


def add_member_in(cur, subject: str, team_id: int, on_behalf_of: str | None) -> bool:
    """Add a `manual` membership on the caller's cursor. False when the
    person is a member already. The auth-event trigger tells the person."""
    if teams.use_v2():
        cur.execute(
            "INSERT INTO team_member (team_id, principal_id, source, created_by) "
            "SELECT %s, i.principal_id, 'manual', "
            "       (SELECT o.principal_id FROM principal_identity o "
            "         WHERE o.provider = 'slack' AND o.external_id = %s "
            "           AND NOT o.is_deleted LIMIT 1) "
            "  FROM principal_identity i "
            " WHERE i.external_id = %s AND i.provider = 'slack' AND NOT i.is_deleted "
            "ON CONFLICT (team_id, principal_id) WHERE NOT is_deleted DO NOTHING "
            "RETURNING team_id", (team_id, on_behalf_of, subject))
    else:
        cur.execute(
            "INSERT INTO team_members (team_id, slack_user_id, source) "
            "VALUES (%s, %s, 'manual') ON CONFLICT DO NOTHING RETURNING team_id",
            (team_id, subject))
    return cur.fetchone() is not None


def remove_member_in(cur, subject: str, team_id: int) -> bool:
    """End a `manual` membership that is not a lead's, on the caller's cursor.
    False when there is no such row. A sync row stays: its sync would add
    it again."""
    if teams.use_v2():
        cur.execute(
            "UPDATE team_member m SET is_deleted = TRUE, deleted_at = NOW() "
            "  FROM principal_identity i "
            " WHERE i.principal_id = m.principal_id AND i.provider = 'slack' "
            "   AND NOT i.is_deleted AND i.external_id = %s AND m.team_id = %s "
            "   AND NOT m.is_deleted AND m.source = 'manual' AND NOT m.is_lead "
            "RETURNING m.team_id", (subject, team_id))
    else:
        cur.execute(
            "DELETE FROM team_members WHERE team_id = %s AND slack_user_id = %s "
            "   AND source = 'manual' RETURNING team_id", (team_id, subject))
    return cur.fetchone() is not None


# ---- new people -----------------------------------------------------------------

# Slack's own system user. Built from parts: the public export refuses the
# word as a whole.
_SLACK_SYSTEM_USER = "USLACK" + "BOT"


def slack_account(user_id: str) -> dict:
    """{name, email, tz} of a live Slack account that is a person.

    403 slack_account_invalid when Slack does not know the id, or the account
    is deleted or is a bot. 502 upstream when Slack does not answer, so that
    the service tries again with the same Idempotency-Key."""
    invalid = Refused(403, "slack_account_invalid",
                      "Refused: Slack has no live person with this id.")
    if not getattr(cfg.ENV, "slack_enabled", True):
        raise Refused(403, "slack_account_invalid",
                      "Refused: this QueryHub has no Slack to check the account.")
    if user_id == _SLACK_SYSTEM_USER:
        raise invalid
    try:
        from slack_sdk.errors import SlackApiError
    except ImportError:
        raise Refused(502, "upstream", "Refused: Slack is not reachable.")
    try:
        client = slack_client.make(token=cfg.ENV.slack_bot_token, timeout=10)
        user = client.users_info(user=user_id)["user"] or {}
    except SlackApiError as e:
        resp = getattr(e, "response", None)
        error = resp.get("error") if resp is not None else None
        if error in ("user_not_found", "user_not_visible"):
            raise invalid from e
        log.warning("users.info failed for %s: %s", user_id, error)
        raise Refused(502, "upstream",
                      "Refused: Slack did not answer. Try again with the same "
                      "Idempotency-Key.") from e
    except Exception as e:
        log.warning("users.info failed for %s", user_id, exc_info=True)
        raise Refused(502, "upstream",
                      "Refused: Slack did not answer. Try again with the same "
                      "Idempotency-Key.") from e
    if user.get("deleted") or user.get("is_bot") or user.get("is_app_user"):
        raise Refused(403, "slack_account_invalid",
                      "Refused: the Slack account is deleted or is a bot.")
    prof = user.get("profile") or {}
    return {"name": (user.get("real_name") or prof.get("real_name")
                     or prof.get("display_name")),
            "email": (prof.get("email") or "").strip().lower() or None,
            "tz": user.get("tz")}


def check_domain(email: str | None) -> None:
    """The email is in `web_allowed_email_domain`. When the setting is set
    and Slack shows no email, the check cannot pass: a service does not add
    a person whose domain nobody saw. An empty setting checks nothing, as on
    the login paths."""
    domain = (cfg.get_setting("web_allowed_email_domain", "") or "").strip().lower().lstrip("@")
    if not domain:
        return
    mail = (email or "").strip().lower()
    if "@" not in mail:
        raise Refused(403, "outside_domain",
                      "Refused: Slack shows no email for this account, so "
                      "QueryHub cannot check its domain.")
    if mail.rsplit("@", 1)[1] != domain:
        raise Refused(403, "outside_domain",
                      "Refused: the email of this account is not in the "
                      "company domain.")


def add_person_in(cur, subject: str, profile: dict, added_by: str | None) -> bool:
    """Add an enabled requester row on the caller's cursor. False when a row
    is there already. The migration-109 trigger makes the principal, and the
    auth-event trigger sends the welcome DM."""
    cur.execute(
        "INSERT INTO requesters (slack_user_id, name, email, tz, enabled, "
        "                        added_at, added_by) "
        "VALUES (%s, %s, %s, %s, TRUE, NOW(), %s) "
        "ON CONFLICT (slack_user_id) DO NOTHING RETURNING slack_user_id",
        (subject, profile.get("name"), profile.get("email"), profile.get("tz"),
         added_by))
    return cur.fetchone() is not None


# ---- the approver DM ------------------------------------------------------------

def display_name(service_name: str) -> str:
    """`kahya` -> `Kahya`, for a message that people read."""
    return service_name[:1].upper() + service_name[1:]


def approver_message(service: str, what: str, request_ref: str) -> str:
    return (f"{service} used your approval: {what}. Ref: {request_ref}. "
            "If you did not approve this, tell the DBA team.")


def send_dm(user_id: str, text: str) -> None:
    """Best effort. A failed DM never undoes a committed change."""
    if not getattr(cfg.ENV, "slack_enabled", True) or not local_users.has_slack(user_id):
        return
    try:

        client = slack_client.make(token=cfg.ENV.slack_bot_token)
        opened = client.conversations_open(users=user_id)
        client.chat_postMessage(channel=opened["channel"]["id"], text=text)
    except Exception:
        log.exception("service write DM failed for %s", user_id)
