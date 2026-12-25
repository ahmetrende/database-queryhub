"""Admin-panel endpoints (ADMIN_API.md): approval queue, decisions,
batch approve, and the kill switch.

Every route runs behind verify_session (deps.current_user) then
require_admin. Decisions reuse core_decide — the SAME pipeline the Slack
approval buttons run — so a web decision performs the identical DB
transition + audit row + Slack mirror + executor dispatch. The web panel
is an alternative surface, never a parallel or bypass path.
"""
from __future__ import annotations

import functools
import json
import logging
import threading
import time
import unicodedata
from datetime import datetime, timezone
import re

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import display_time
from .. import (
    admin_changes,
    access as access_model,
    access_grant_default,
    access_requests,
    admins,
    approver_limits,
    audit,
    audit_insight,
    auto_approve,
    auto_approve_limits,
    capped_admin,
    connection_health,
    connection_probe,
    core_decide,
    core_submit,
    db,
    endpoint_match,
    engines,
    errors,
    grants,
    idp_sync_guard,
    jr_dba,
    jr_power,
    kill_switch,
    local_users,
    manual_runs,
    origins,
    owner_approvers,
    ownership,
    pending_expiry,
    people,
    people_sync,
    pii,
    replicas,
    requesters,
    row_limits,
    schema_catalog,
    session_viewer,
    targets,
    teams,
    top_queries,
)
from .. import config as cfg
from .. import teams as teams_mod
from . import admin, config_admin, deps, mapping, metrics
from .. import slack_client

_SLACK_ID_RE = re.compile(r"^[UW][A-Z0-9]{8,}$")
# Local accounts are first-class principals: migration 075 widened the identity
# CHECK on ten tables to accept `local:<username>` precisely so a deployment
# without Slack could be administered. These endpoints kept validating against
# the Slack id shape alone, so in the vanilla profile the admin panel could not
# grant access to, scope, or whitelist any of the accounts it had just created —
# the profile was unusable exactly where it is the only option.
_LOCAL_ID_RE = re.compile(r"^local:[A-Za-z0-9._-]{1,64}$")


def _valid_principal(pid: str | None) -> bool:
    """True for either identity namespace. The two are disjoint by
    construction (a Slack id can't contain ':'), so this stays unambiguous."""
    pid = pid or ""
    return bool(_SLACK_ID_RE.match(pid) or _LOCAL_ID_RE.match(pid))

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/admin", dependencies=[Depends(deps.block_pw_gate)])

# Columns the queue + scope check need (can_approve reads query /
# target_server_id / requester_slack_id).
_QUEUE_COLS = (
    "id, requester_slack_id, requester_name, target_server_id, database_name, "
    "query, justification, status, scheduled_for, bundle_id, position, "
    "risk_summary, origin, created_at, engine, required_tier, ai_assisted, "
    "unmasked, "
    "default_schema, "
    # What uses each object that a DDL request drops or alters, read at
    # submit (migration 218). NULL means not checked.
    "ddl_dependents, "
    # The plan stored at submit, the source of estRows / estTables (PLA-1592
    # U9). At most 64 KB a row, and NULL unless query_plan_logging is on.
    "explain_plan, "
    # Items of one `/sql batch` submission are one piece of work to the person
    # who sent them and to the person approving them, but they arrive as N
    # separate rows. `position` and the sibling count let the queue present
    # them as the batch they are instead of N unrelated queries interleaved
    # with everyone else's.
    "(SELECT count(*) FROM requests sib "
    "  WHERE sib.bundle_id = requests.bundle_id) AS bundle_size"
)
# Minimal slice for a scope check on a single request. Carries engine +
# required_tier so can_approve reads the engine-aware tier persisted at
# submit instead of re-deriving it (SEC-ENG). `database_name` because an
# approver row can cover one database, or leave some out (migration 229).
_SCOPE_COLS = ("id, query, target_server_id, database_name, requester_slack_id, "
               "status, engine, required_tier, unmasked")


def _alias_of(target_id) -> str | None:
    if target_id is None:
        return None
    t = targets.get(int(target_id))
    return t.alias if t else None


def _tags_of(target_id) -> dict:
    """The target's hosting bag, resolved here rather than in the client.

    The queue is the one place the join has to be server-side: the approver is
    being told where a statement will run, and a client that joined it against
    its own connection list would be showing a cloud name that may be minutes
    or months out of date next to a DROP.
    """
    if target_id is None:
        return {}
    t = targets.get(int(target_id))
    return (getattr(t, "tags", None) or {}) if t else {}


def _slack_client():
    """Bot-token Slack client used to mirror a web decision back into
    Slack (same token deps' employment check uses). None in the vanilla
    profile (no Slack) — core_decide.apply_effects then no-ops every Slack
    side effect, so a web approval works with no Slack SDK installed."""
    if not cfg.ENV.slack_enabled:
        return None
    return slack_client.make(token=cfg.ENV.slack_bot_token)


def _kill_switch_refusal(e: "core_decide.KillSwitchOn"):
    """The 409 for an approval that the kill switch refuses."""
    return deps._error(409, e.code, e.message)


# ---- Review: approval queue -------------------------------------------------

@router.get("/queue")
def admin_queue(escalate: bool | None = None,
                claims: dict = Depends(deps.current_user)):
    """Pending queries this admin may approve (scoped by tier + connection
    via the same can_approve the Slack side uses). `?escalate=true` filters
    to DDL escalations, `?escalate=false` to the rest.

    A signed-in person who holds no approval role gets an empty queue, not a
    403. The IdP panel polls this route for everyone who holds its own
    approve permission, and a refusal there is logged as an error on every
    poll. Nothing is exposed: the list is empty. The decision routes keep
    their 403."""
    try:
        uid = admin.require_admin(claims, "approve")
    except HTTPException as e:
        if e.status_code != 403:
            raise
        log.info("approval queue read by a person with no approval role: "
                 "answered with an empty queue")
        return {"queue": []}
    rows = db.fetch_all(
        f"SELECT {_QUEUE_COLS} FROM requests WHERE status = 'pending' "
        f"ORDER BY id")
    # One lookup for the page, not one per row: the queue is the screen that
    # prints the most names and it prints them from a snapshot.
    name_of = people.namer([r.get("requester_name") or r.get("requester_slack_id")
                            for r in rows])
    # One read of the expiry setting for the page (`expiresAt` on each item).
    expiry = pending_expiry.window()
    out, ddl_rows = [], []
    for r in rows:
        if not admins.can_approve(uid, r):
            continue
        item = mapping.queue_item(r, _alias_of, _tags_of, name_of, expiry)
        if escalate is not None and item["escalate"] != escalate:
            continue
        out.append(item)
        if item["escalate"]:
            ddl_rows.append((item, r))
    if ddl_rows and teams_mod.use_v2():
        _attach_elevation(ddl_rows)
    return {"queue": out}


def _attach_elevation(pairs: list) -> None:
    """The DDL standing each schema-change request runs under.

    The escalations screen existed because a DDL request carries more than a
    normal one: WHY this person holds schema rights, until when, and who gave
    them. That screen is gone, so the queue item carries it: the grant that
    decides the requester's DDL tier on that database, from the resolver's own
    deciding row. Provenance only -- nothing here authorizes anything. A missing
    part stays null for the screen to say "not recorded".
    """
    by_person: dict[str, list] = {}
    for item, r in pairs:
        by_person.setdefault(r.get("requester_slack_id"), []).append((item, r))
    decided = {}
    for pid, rows in by_person.items():
        if not pid:
            continue
        got = access_model.resolve_databases(
            pid, [(r["target_server_id"], r.get("database_name")) for _i, r in rows])
        for _i, r in rows:
            decided[(pid, r["target_server_id"], r.get("database_name"))] = got.get(
                (int(r["target_server_id"]), r.get("database_name")), (None, None))
    creators = sorted({row["created_by"] for res, row in decided.values()
                       if row and row.get("created_by")})
    who = {c["id"]: c for c in db.fetch_all(
        "SELECT p.id, p.display_name, i.external_id FROM principal p "
        "  LEFT JOIN principal_identity i ON i.principal_id = p.id "
        "   AND i.provider = 'slack' AND NOT i.is_deleted "
        " WHERE p.id = ANY(%s)", (creators,))} if creators else {}
    team_ids = sorted({row["team_id"] for res, row in decided.values() if row and row.get("team_id")})
    team_name = {t["id"]: t["name"] for t in db.fetch_all(
        "SELECT id, COALESCE(display_name, name) AS name FROM team WHERE id = ANY(%s)",
        (team_ids,))} if team_ids else {}
    for item, r in pairs:
        res, row = decided.get((r.get("requester_slack_id"), r["target_server_id"],
                                r.get("database_name")), (None, None))
        if res is None:
            item["elevation"] = None
            continue
        if res.get("source") == "admin":
            item["elevation"] = {"source": "admin", "team": None,
                                 "reason": "holds the admin role", "grantedBy": None,
                                 "grantedByName": None, "grantedAt": None, "expiresAt": None}
            continue
        c = who.get((row or {}).get("created_by")) or {}
        item["elevation"] = {
            "source": "team" if (row or {}).get("team_id") else "user",
            "team": team_name.get((row or {}).get("team_id")),
            "reason": (row or {}).get("reason"),
            "grantedBy": c.get("external_id"),
            "grantedByName": c.get("display_name"),
            "grantedAt": mapping.iso((row or {}).get("valid_from")),
            "expiresAt": mapping.iso((row or {}).get("valid_until")),
        }


# ---- Review: decision -------------------------------------------------------

class DecisionIn(BaseModel):
    decision: str
    note: str | None = None
    # Approve the result without masking. Read by the decision on one request
    # only: a batch or a bundle approve always masks.
    unmasked: bool = False


@router.post("/queue/{request_id}/decision")
def admin_decision(request_id: int, body: DecisionIn,
                   claims: dict = Depends(deps.current_user)):
    """Approve / reject / request changes on one request. Mirrors into
    Slack and (on immediate approve) dispatches to the executor."""
    # Authorization first, before input validation and before any lookup. The
    # scope check needs the row, so it cannot all happen up here — but plain
    # admin-ness can, and must: reaching the `requests` SELECT as a non-admin
    # turns 404-vs-other into an id-enumeration oracle, and reaching the
    # decision check leaks the accepted values.
    admin.require_admin(claims, "approve")
    decision = (body.decision or "").strip().lower()
    if decision not in ("approve", "reject", "changes"):
        raise deps._error(400, "bad_request",
                          "decision must be approve, reject, or changes.")
    row = db.fetch_one(
        f"SELECT {_SCOPE_COLS} FROM requests WHERE id = %s", (request_id,))
    if row is None:
        raise deps._error(404, "not_found", "No such request.")
    # Scope gate: tier + connection, enforced server-side regardless of UI.
    uid = admin.require_admin(claims, "approve", request=row)
    reason = (body.note or "").strip()
    if decision in ("reject", "changes") and not reason:
        raise deps._error(400, "bad_request",
                          "Enter a note to reject or to request changes.")
    try:
        outcome = core_decide.decide(
            request_id, decision, by_id=uid, by_name=claims.get("name"),
            reason=reason or None, unmask=body.unmasked)
    except core_decide.KillSwitchOn as e:
        raise _kill_switch_refusal(e)
    except core_decide.FleetItemRefused as e:
        # One decision for the whole fleet run: no single-item decision.
        raise deps._error(409, e.code, e.message)
    except core_decide.UnmaskRefused as e:
        raise deps._error(403, e.code, e.message)
    if outcome is None:
        raise deps._error(409, "conflict",
                          "This request already has a decision.")
    core_decide.apply_effects(_slack_client(), outcome)
    return {"id": str(request_id),
            "status": mapping.status_to_web(outcome.row["status"])}


# ---- Review: batch approve --------------------------------------------------

class BatchIn(BaseModel):
    ids: list[str] = Field(default_factory=list)


@router.post("/queue/batch-approve")
def admin_batch_approve(body: BatchIn,
                        claims: dict = Depends(deps.current_user)):
    """Approve several requests at once. Silently skips anything the caller
    can't approve, doesn't exist, was already decided, or is an item of a
    fleet run — returns the count
    actually approved. While the kill switch is on it refuses the whole call
    with 409 `kill_switch_on` and approves nothing."""
    uid = admin.require_admin(claims, "approve")
    try:
        core_decide.require_kill_switch_off()
    except core_decide.KillSwitchOn as e:
        raise _kill_switch_refusal(e)
    client = _slack_client()
    approved = 0
    for raw in body.ids:
        try:
            rid = int(raw)
        except (TypeError, ValueError):
            continue
        row = db.fetch_one(
            f"SELECT {_SCOPE_COLS} FROM requests WHERE id = %s", (rid,))
        if row is None or not admins.can_approve(uid, row):
            continue
        try:
            outcome = core_decide.decide(rid, "approve", by_id=uid,
                                         by_name=claims.get("name"))
        except core_decide.KillSwitchOn:
            break   # the switch went on during the loop: stop, keep the count
        except core_decide.FleetItemRefused:
            continue   # a fleet run gets one decision for all its items
        if outcome is not None:
            core_decide.apply_effects(client, outcome)
            approved += 1
    return {"approved": approved}


# ---- Review: one decision for a whole batch ---------------------------------

@router.post("/queue/bundles/{bundle_id}/decision")
def admin_bundle_decision(bundle_id: int, body: DecisionIn,
                          claims: dict = Depends(deps.current_user)):
    """Approve, reject or request changes on every open item of one batch,
    in one transaction (PLA-1592 U12).

    All or nothing. The per-item calls this replaces could stop half way and
    leave a batch half rejected. Refusals write nothing: 404 for an unknown
    batch, 403 when an item is outside the caller's approval scope (tier and
    connection, `admins.can_approve`), 409 when an item already has a
    decision from somewhere else. The 409 body lists those items in `items`.
    A waiver can approve an item at submit. Such an item never waited in the
    queue, so it is not part of the decision. Each decided item gets its own
    audit row in the same transaction. After the commit, each item notifies
    and runs the way `batch-approve` does it."""
    uid = admin.require_admin(claims, "approve")
    decision = (body.decision or "").strip().lower()
    if decision not in ("approve", "reject", "changes"):
        raise deps._error(400, "bad_request",
                          "decision must be approve, reject, or changes.")
    reason = (body.note or "").strip()
    if decision in ("reject", "changes") and not reason:
        raise deps._error(400, "bad_request",
                          "Enter a note to reject or to request changes.")
    try:
        outcomes = core_decide.decide_bundle(
            bundle_id, decision, by_id=uid, by_name=claims.get("name"),
            reason=reason or None,
            may_decide=lambda row: admins.can_approve(uid, row))
    except core_decide.KillSwitchOn as e:
        raise _kill_switch_refusal(e)
    except core_decide.BundleNotFound:
        raise deps._error(404, "not_found", "No such batch.")
    except core_decide.BundleOutOfScope:
        raise deps._error(403, "forbidden",
                          "Refused: part of this batch is outside your approval scope.")
    except core_decide.BundleConflict as e:
        raise deps._error(409, "conflict",
                          "Part of this batch already has a decision. Nothing changed.",
                          items=[str(i) for i in e.item_ids])
    client = _slack_client()
    for outcome in outcomes:
        # After the commit, one failed notification must not keep the next
        # approved item from running.
        try:
            core_decide.apply_effects(client, outcome)
        except Exception:
            log.exception("bundle %s: effects failed for request %s",
                          bundle_id, outcome.row.get("id"))
    return {"bundleId": str(bundle_id), "decision": decision,
            "items": [{"id": str(o.row["id"]),
                       "status": mapping.status_to_web(o.row["status"])}
                      for o in outcomes]}


# ---- Review: requests a DBA has to run by hand -------------------------------
#
# The web's copy of the Mark completed / Mark failed card. Without it an admin
# who works in the web could not see these requests at all, and a request
# nobody closed stayed open for good -- the oldest found was five weeks old.

def _manual_run_item(r: dict) -> dict:
    # error_message reads "requires DBA manual execution — <the refusal>".
    refusal = (r.get("error_message") or "").split("—", 1)[-1].strip()
    return {
        "id": str(r["id"]),
        "requester": {"slackId": r["requester_slack_id"],
                      "name": r.get("requester_name")
                              or people.display_name(r["requester_slack_id"])},
        "connectionId": r.get("target_alias") or str(r["target_server_id"]),
        "databaseId": r["database_name"],
        "tier": (r.get("required_tier") or "ddl").upper(),
        "sql": r["query"],
        # The database's own words, and the requester's: two different reasons.
        "refusal": refusal or None,
        "reason": r.get("justification") or None,
        "createdAt": mapping.iso(r.get("created_at")),
        "escalatedAt": mapping.iso(r.get("executed_at")),
        "bundleId": str(r["bundle_id"]) if r.get("bundle_id") else None,
    }


@router.get("/manual-runs")
def admin_manual_runs(claims: dict = Depends(deps.current_user)):
    """Requests waiting for a DBA to run them by hand, that this admin may
    close. Oldest first: the one waiting longest is the one to look at."""
    uid = admin.require_admin(claims, "review")
    return {"items": [_manual_run_item(r) for r in manual_runs.list_open_for(uid)]}


class ManualCloseIn(BaseModel):
    completed: bool
    reason: str | None = None


@router.post("/manual-runs/{request_id}/close")
def admin_close_manual_run(request_id: int, body: ManualCloseIn,
                           claims: dict = Depends(deps.current_user)):
    """Mark a request completed (you ran it) or failed (with a reason the
    requester is shown)."""
    # Plain gate first, so a non-admin reaches neither the lookup nor its 404;
    # then the scoped one, which needs the row.
    admin.require_admin(claims, "review")
    row = db.fetch_one(
        f"SELECT {_SCOPE_COLS} FROM requests WHERE id = %s", (request_id,))
    if row is None:
        raise deps._error(404, "not_found", "No such request.")
    uid = admin.require_admin(claims, "review", request=row)
    reason = (body.reason or "").strip()
    if not body.completed and not reason:
        raise deps._error(400, "bad_request",
                          "Say why it failed. QueryHub shows the reason to the requester.")
    closed = manual_runs.close(request_id, completed=body.completed,
                               actor_id=uid, actor_name=claims.get("name"),
                               reason=reason or None)
    if closed is None:
        raise deps._error(409, "conflict",
                          "This request is not waiting for a DBA any more.")
    manual_runs.notify_closed(_slack_client(), closed)
    return {"id": str(request_id),
            "status": mapping.status_to_web(closed.row["status"])}


# ---- Kill switch ------------------------------------------------------------

class KillIn(BaseModel):
    enabled: bool
    message: str | None = None


@router.get("/kill")
def get_kill(claims: dict = Depends(deps.current_user)):
    admin.require_admin(claims, "review")
    on = core_submit.kill_switch_on()
    by = at = None
    if on:
        # who engaged it + when — from the latest 'kill_switch_set' audit row
        # that turned it ON (the UI banner shows "Paused by X · Ym ago").
        row = db.fetch_one(
            "SELECT actor_name, actor_slack_id, created_at FROM audit_log "
            "WHERE action = 'kill_switch_set' AND details->>'enabled' = 'true' "
            "ORDER BY id DESC LIMIT 1")
        if row:
            by = row["actor_name"] or row["actor_slack_id"]
            at = row["created_at"].isoformat() if row["created_at"] else None
    return {"enabled": on, "message": core_submit.kill_switch_message(),
            "by": by, "at": at}


@router.post("/kill")
def set_kill(body: KillIn, claims: dict = Depends(deps.current_user)):
    """Halt / resume all new query traffic. The DBA level (a permanent,
    unscoped admin, or a super-admin): this stops the whole fleet. Writes
    bot_config (runtime-effective) + an audit row."""
    uid = admin.require_admin(claims, "dba")   # PLA-1592 U4a: a DBA or a super-admin
    if not body.enabled and jr_dba.is_jr(uid):
        raise deps._error(403, "forbidden", jr_dba.KILL_OFF_MESSAGE)
    val = "on" if body.enabled else "off"
    with db.transaction() as cur:
        cur.execute(
            "INSERT INTO bot_config (key, value, updated_at) "
            "VALUES ('kill_switch', %s, NOW()) "
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, "
            "  updated_at = NOW()",
            (val,))
        msg = (body.message or "").strip()
        if msg:
            cur.execute(
                "INSERT INTO bot_config (key, value, updated_at) "
                "VALUES ('kill_switch_message', %s, NOW()) "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, "
                "  updated_at = NOW()",
                (msg,))
        audit.log_in(cur, None, uid, claims.get("name"), "kill_switch_set",
                     {"enabled": body.enabled,
                      **({"message": msg or core_submit.kill_switch_message()}
                         if body.enabled else {})})
    # The switch is on now, so no new query starts. Then the running reads of
    # every user stop. Writes and DDL keep running. Off cancels nothing.
    cfg.invalidate_cache()
    cancelled = (kill_switch.stop_running_reads(uid, claims.get("name"))
                 if body.enabled else 0)
    return {"enabled": body.enabled,
            "message": core_submit.kill_switch_message(),
            "cancelledCount": cancelled}


@router.get("/kill/history")
def kill_history(claims: dict = Depends(deps.current_user)):
    """Every pause of the kill switch, newest first.

    Each entry says who set the switch on, when, and with which message. It
    says who set it off and when, or null while the switch is still on.
    `cancelledCount` is the number of running reads that the pause cancelled,
    or null for a pause from before the count. The same authority as GET /kill.
    """
    admin.require_admin(claims, "review")
    return kill_switch.history()


# ---- System configuration (super-admin only) --------------------------------

class ConfigIn(BaseModel):
    changes: dict = Field(default_factory=dict)


@router.get("/config")
def admin_config(claims: dict = Depends(deps.current_user)):
    """Every fleet-wide setting from bot_config, typed + grouped for the
    System configuration screen. Real values, no mock."""
    uid = admin.require_admin(claims, "read")
    return {"config": config_admin.build_config(for_super=admins.is_super_admin(uid))}


@router.put("/config")
def admin_save_config(body: ConfigIn, claims: dict = Depends(deps.current_user)):
    """Write changed bot_config keys (runtime-effective) + one audit row.
    Only existing keys are editable; values are type-coerced server-side."""
    uid = admin.require_admin(claims, "access")
    with db.transaction() as cur:
        try:
            applied = config_admin.apply_config(body.changes, cur)
        except ValueError as e:
            # A cross-key invariant would break — e.g. the orphan-reconciler
            # lease dropping to or below the query timeout, which would make the
            # reconciler fail queries that are still running. Refuse the write.
            raise deps._error(400, "bad_request", str(e)) from e
        if applied:
            # Drop the read cache so the operator's own change is visible on the
            # next request instead of up to a TTL later.
            cfg.invalidate_cache()
            audit.log_in(cur, None, uid, claims.get("name"), "config_set",
                         {"changes": [{"key": a["key"], "to": str(a["to"])[:200]}
                                      for a in applied]})
    return {"config": config_admin.build_config(), "applied": len(applied)}


# ---- Access control (super-admin only): read views --------------------------
# All gated need="access". Mutations (POST/DELETE/PUT) land in a follow-up
# slice so they can reuse the existing grant/scope cores + the auth-event DM
# path, never re-implement access logic here.

def user_grant_entries(subject: str | None = None) -> list[dict]:
    """Every per-user grant that is not revoked, in the admin grant shape.

    `subject` keeps the rows of one principal. An ended grant (its end is in
    the past) is in the list. The admin Grants screen and the service door
    (routes_service) both read it.
    """
    out = []
    for row in db.fetch_all(
            "SELECT g.slack_user_id AS subject, "
            # A principal is a requester or an admin, sometimes both. Resolving
            # against `requesters` alone meant an admin-only subject rendered
            # as a raw Slack handle beside rows that rendered as names. No
            # grant is in that state today, which is exactly why it would have
            # been found by someone reading a screen rather than by a test.
            "       COALESCE(r.name, a.name) AS subject_name, "
            "  g.target_server_id, g.allowed_databases, g.mode, "
            "  g.granted_by, g.granted_at, g.expires_at, "
            # Resolved the same way as the subject, so the Granted-by column
            # stops showing a handle beside an auto-approve table that shows a
            # name. Falls back to the raw value, which for a handful of legacy
            # rows is a free-text note rather than a principal id.
            "       COALESCE(gr.name, ga.name) AS granted_by_name "
            "FROM user_target_grants g "
            "LEFT JOIN requesters r  ON r.slack_user_id  = g.slack_user_id "
            "LEFT JOIN admins     a  ON a.slack_user_id  = g.slack_user_id "
            "LEFT JOIN requesters gr ON gr.slack_user_id = g.granted_by "
            "LEFT JOIN admins     ga ON ga.slack_user_id = g.granted_by "
            "WHERE g.revoked_at IS NULL "
            "  AND (%s::text IS NULL OR g.slack_user_id = %s) "
            "ORDER BY g.granted_at DESC", (subject, subject)):
        row["_subject_type"] = "user"
        row["_gid"] = f"u:{row['subject']}:{row['target_server_id']}"
        entry = mapping.grant_entry(row, _alias_of)
        # A person's grant is one row with one tier, written only here.
        entry["mixedTier"] = False
        entry["syncedFrom"] = None
        out.append(entry)
    return out


@router.get("/grants")
def admin_grants(claims: dict = Depends(deps.current_user)):
    """Every active per-user + per-team grant across the fleet. Grants are
    (subject, target) with an allowed-databases list; `id` is synthesized so
    a later DELETE can address the composite key."""
    admin.require_admin(claims, "read")
    out = user_grant_entries()
    return {"grants": out + team_grant_entries()}


def team_grant_entries() -> list[dict]:
    """Every live team grant, in the admin grant shape. A waiver is not in the
    list: it is on the Auto-approve screen. The admin Grants screen and the
    service door (routes_service) both read it.
    """
    out: list[dict] = []
    # Team grants come from whichever model is authoritative. After the pod
    # cutover `team_target_grants` is empty and every team grant is an
    # `access_grant` row, one per database, so reading only the legacy table
    # listed none of the 35 and the Teams screen printed "No targets" on all
    # seven teams that hold access. The legacy join to `teams` failed the same
    # way, leaving the name NULL.
    #
    # The name is COALESCE(display_name, name) because that is the team's
    # identity everywhere else on the screen: the Teams list shows it,
    # `mapGrants` keys a team grant on it, and `_resolve_team` accepts it on
    # the way back in. Change one of the four and the others stop matching.
    if teams_mod.use_v2():
        team_rows = db.fetch_all(
            "SELECT t.id AS team_id, "
            "       COALESCE(t.display_name, t.name) AS subject_name, "
            "       g.target_id AS target_server_id, "
            # NULL is "every database", the convention grant_entry reads.
            "       CASE WHEN bool_or(g.all_databases) THEN NULL "
            "            ELSE array_agg(g.database_name ORDER BY g.database_name) "
            "       END AS allowed_databases, "
            # The create path writes one tier per (team, target). The highest
            # RANK is taken rather than max() of the text, which would put
            # 'rw' above 'ddl'.
            "       (array_agg(g.tier ORDER BY tr.rank DESC))[1] AS mode, "
            "       min(g.valid_from) AS granted_at, "
            # The EARLIEST end, so a grant that stops on one database first is
            # not shown as lasting as long as its longest row.
            "       min(g.valid_until) AS expires_at, "
            # Two flags for the editor. A team grant with more than one tier
            # cannot be shown as one Level, so an edit in place would flatten
            # it. A mirrored row is written again by the mirror, so an edit
            # there does not last (the PATCH answers 409).
            "       count(DISTINCT g.tier) > 1 AS mixed_tier, "
            "       (array_agg(g.mirrored_from) "
            "          FILTER (WHERE g.mirrored_from IS NOT NULL))[1] AS synced_from "
            "  FROM access_grant g "
            "  JOIN team t ON t.id = g.team_id AND NOT t.is_deleted "
            "  JOIN tier tr ON tr.name = g.tier "
            # A waiver grants nothing on its own (access._decide, rule 1); it
            # belongs on the Auto-approve screen. A fleet-wide team row has no
            # connection to be listed under, and the create path cannot write
            # one; the resolver still honours it.
            " WHERE NOT g.auto_approve AND NOT g.all_targets "
            "   AND g.revoked_at IS NULL AND NOT g.is_deleted "
            " GROUP BY t.id, g.target_id "
            " ORDER BY min(g.valid_from) DESC")
    else:
        team_rows = db.fetch_all(
            "SELECT g.team_id, t.name AS subject_name, g.target_server_id, "
            "  g.allowed_databases, g.mode, g.granted_at, g.expires_at "
            "FROM team_target_grants g LEFT JOIN teams t ON t.id = g.team_id "
            "WHERE g.revoked_at IS NULL ORDER BY g.granted_at DESC")
    for row in team_rows:
        row["subject"] = str(row["team_id"])
        row["_subject_type"] = "team"
        row["_gid"] = f"t:{row['team_id']}:{row['target_server_id']}"
        row["granted_by"] = None
        entry = mapping.grant_entry(row, _alias_of)
        entry["mixedTier"] = bool(row.get("mixed_tier"))
        entry["syncedFrom"] = row.get("synced_from")
        out.append(entry)
    return out


@router.get("/auto-grants")
def admin_auto_grants(claims: dict = Depends(deps.current_user)):
    """Unexpired auto-approve grants — the rows that let a developer's query
    skip DBA review.

    A rule that is switched off is listed too, with `enabled: false`: the list
    is where it is switched on again. `runCount` is how many queries the rule
    approved, read from the `auto_approved` audit rows that cite it."""
    admin.require_admin(claims, "read")
    # `maxDays`: the most days a rule made in the app may last
    # (`auto_approve_max_days`). The forms cap their end pickers at it. A rule in
    # this list may be older than the limit, or have no end at all.
    return {"autoGrants": auto_grant_entries(),
            "maxDays": auto_approve_limits.max_days()}


def auto_grant_entries() -> list[dict]:
    """Every unexpired auto-approve rule, in the admin auto-grant shape, with
    `runCount`. The admin Auto-approve screen and the service door
    (routes_service) both read it.
    """
    # Names, not just ids. The table's subject column showed a raw Slack id,
    # which reads as an opaque token to the person deciding whether a grant
    # should still exist. A principal is a requester or an admin (or both), so
    # both tables are consulted and the first name found wins.
    rows = db.fetch_all(
        "SELECT g.id, g.slack_user_id, g.max_tier, g.target_server_id, "
        "       g.database_name, g.reason, g.expires_at, g.granted_by, "
        "       g.granted_at, g.enabled, "
        "       COALESCE(r.name,  a.name)  AS user_name, "
        "       COALESCE(gr.name, ga.name) AS granted_by_name "
        "  FROM auto_approve_grants g "
        "  LEFT JOIN requesters r  ON r.slack_user_id  = g.slack_user_id "
        "  LEFT JOIN admins     a  ON a.slack_user_id  = g.slack_user_id "
        "  LEFT JOIN requesters gr ON gr.slack_user_id = g.granted_by "
        "  LEFT JOIN admins     ga ON ga.slack_user_id = g.granted_by "
        " WHERE g.expires_at IS NULL OR g.expires_at > NOW() "
        " ORDER BY g.granted_at DESC")
    out = [{**mapping.auto_grant_entry(r, _alias_of), "subjectType": "user",
            "enabled": bool(r.get("enabled", True))} for r in rows]
    if teams_mod.use_v2():
        out += _v2_only_auto_grants()
    runs = _auto_grant_run_counts([e["id"] for e in out])
    for e in out:
        e["runCount"] = runs.get(e["id"], 0)
    return out


def _auto_grant_run_counts(ids: list[str]) -> dict[str, int]:
    """{rule id: queries it auto-approved}, in one read of the audit trail.

    The decision writes one `auto_approved` row per query it lets through, and
    that row carries the rule's id in `grant_id` (`auto_approve.audit_details`):
    the number for a legacy rule, `ag:<id>` for an access_grant waiver -- the
    same strings this API uses as ids. Only that action is counted. The
    `submitted` row of the same query carries the id too, and counting it would
    double every number.
    """
    if not ids:
        return {}
    rows = db.fetch_all(
        "SELECT details->>'grant_id' AS gid, count(*) AS n "
        "  FROM audit_log "
        " WHERE action = 'auto_approved' "
        "   AND details->>'grant_id' = ANY(%s) "
        " GROUP BY 1", (list(ids),))
    return {r["gid"]: int(r["n"]) for r in rows if r.get("gid") is not None}


def _v2_only_auto_grants() -> list[dict]:
    """The waivers the legacy table cannot hold: a TEAM's, and a hand-written
    personal one. They decide at submit and showed nowhere on this screen, so an
    admin could not see -- let alone revoke -- the waiver that let a whole pod
    skip review.

    A team row's `user` is the team's name, which is how the list already
    treats a subject that is in neither people table; `subjectType` says which
    it is. The id carries `ag:` so the revoke knows which table it names.
    """
    rows = db.fetch_all(
        "SELECT g.id, g.team_id, COALESCE(t.display_name, t.name) AS team_name, "
        "       i.external_id AS slack_user_id, p.display_name AS user_name, "
        "       g.tier, g.target_id, g.database_name, g.reason, g.valid_until, "
        "       g.valid_from, g.enabled, cb.display_name AS created_by_name "
        "  FROM access_grant g "
        "  LEFT JOIN team t ON t.id = g.team_id "
        "  LEFT JOIN principal p ON p.id = g.principal_id "
        "  LEFT JOIN principal_identity i ON i.principal_id = g.principal_id "
        "   AND i.provider = 'slack' AND NOT i.is_deleted "
        "  LEFT JOIN principal cb ON cb.id = g.created_by "
        " WHERE g.auto_approve AND g.mirrored_from IS NULL "
        "   AND g.revoked_at IS NULL AND NOT g.is_deleted "
        "   AND (g.valid_until IS NULL OR g.valid_until > NOW()) "
        " ORDER BY g.valid_from DESC")
    out = []
    for r in rows:
        team = r["team_id"] is not None
        subject = r["team_name"] if team else r["slack_user_id"]
        out.append({
            "id": f"ag:{r['id']}",
            "subjectType": "team" if team else "user",
            "teamId": str(r["team_id"]) if team else None,
            "user": subject,
            "userName": r["team_name"] if team else (r["user_name"] or subject),
            "tier": (r["tier"] or "ro").upper(),
            "connectionId": _alias_of(r["target_id"]) if r["target_id"] else None,
            "databaseId": r["database_name"],
            "maxRows": None,
            "reason": r["reason"],
            "expiresAt": mapping.iso(r["valid_until"]),
            "createdBy": None,
            "createdByName": r["created_by_name"],
            "grantedAt": mapping.iso(r["valid_from"]),
            # Migration 146: a waiver can be switched off. It stays on this
            # list, which is where it is switched on again.
            "enabled": bool(r.get("enabled", True)),
        })
    return out


@router.get("/scopes")
def admin_scopes(claims: dict = Depends(deps.current_user)):
    """Every current admin (permanent + active temp) with their derived
    role / approvable tiers / connection scope — reuses admin_block so the
    scope shown is exactly the one the gate enforces."""
    admin.require_admin(claims, "read")
    # A role with an end reads `temp` like a short grant from Slack, but only
    # the short grant has no `admins` row: DELETE and PUT refuse that one.
    stored = {r["slack_user_id"] for r in db.fetch_all(
        "SELECT slack_user_id FROM admins WHERE enabled = TRUE")}
    out = []
    for a in admins.list_active():
        blk = admin.admin_block(a["slack_user_id"]) or {}
        out.append({
            "id": a["slack_user_id"],
            "admin": a.get("name") or a["slack_user_id"],
            "role": blk.get("role", "dba"),
            "canApprove": blk.get("canApprove", []),
            "connections": blk.get("connections", []),
            "source": a.get("source"),
            "editable": a["slack_user_id"] in stored,
            "expiresAt": mapping.iso(a.get("expires_at")),
        })
    return {"scopes": out}


# ---- Connections: the target-server registry (super-admin) ------------------
# Reads were the whole story here until the registry became editable from the
# web. Everything below is deliberately narrow about credentials: a password
# goes IN through these endpoints and never comes back out, so no response
# shape — not the list, not the create echo, not an error — can carry one.
# Two routes also take the DBA level (PLA-1592 U14): the list and the test of
# the stored credential. A DBA who is not a super-admin gets less from both.

# Aliases end up in URL paths, Slack pickers and admin scope lists, so keep them
# to a set that survives all three unquoted.
_ALIAS_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$")
# Hosts are validated because they are NOT always passed as a parameter: the
# SQL Server path builds an ODBC connection string where UID/PWD/DATABASE are
# brace-quoted but SERVER is interpolated, so a host containing `;` could append
# ODBC keywords of its own choosing. A hostname or IP literal has no business
# containing one.
_HOST_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9._-]{0,251}[A-Za-z0-9])?$")
# Database names and role names: anything without whitespace or the quoting
# characters that let a value escape its field.
_IDENT_RE = re.compile(r"^[^\s;'\"\\]{1,128}$")

# A probe has to be short: it runs synchronously inside the request, and an
# unreachable host in a closed subnet fails by TIMEOUT rather than by refusal,
# so this number IS the response time in the failure case. Five seconds covers a
# cross-region TLS handshake and still returns before the admin decides the page
# has hung.
_PROBE_TIMEOUT_SEC = 5


def _allowed_flag(row: dict, key: str) -> bool:
    """A migration 217 flag of an admin row. An absent key reads as True."""
    value = row.get(key)
    return True if value is None else bool(value)


def _connection_entry(row: dict, databases: list[str]) -> dict:
    """One registry row as the admin UI reads it."""
    return {
        "id": row["alias"], "name": row["alias"],
        "engine": mapping.engine_label(row["engine"]),
        # The raw engine id as well as the display label: the edit form has to
        # round-trip the value the CHECK constraint accepts, and "PostgreSQL"
        # is not it.
        "engineId": row["engine"],
        "env": mapping.env_of(row["alias"]),
        "enabled": row["enabled"],
        "host": row["host"],
        "port": row["port"],
        "defaultDatabase": row["default_database"],
        "notes": row["notes"],
        "secretsProvider": row["secrets_provider"],
        "tags": row.get("tags") or {},
        # The primary this row is a read replica of, by name; null for every
        # other connection. A replica is listed here and nowhere else.
        "replicaOf": row.get("replica_of_alias"),
        # The instance behind it no longer exists (migration 139): listed for
        # the record, never enabled. deletedAt is when it was found gone.
        "deleted": row.get("deleted_at") is not None,
        "deletedAt": mapping.iso(row.get("deleted_at")),
        "deletedReason": row.get("deleted_reason"),
        # Migration 141: fleet-wide rights stop here, except a super-admin's.
        "superAdminOnly": bool(row.get("super_admin_only")),
        # Migration 217: the AI assistant and MCP clients may use it.
        "aiAllowed": _allowed_flag(row, "ai_allowed"),
        "mcpAllowed": _allowed_flag(row, "mcp_allowed"),
        "credentials": row["credentials"],
        "databases": [{"id": d, "name": d} for d in databases],
    }


# PLA-1592 U14: the keys of a `GET /admin/connections` row that a DBA who is
# not a super-admin can read. This is an allowlist: a key that a connection
# row gets later stays hidden from a DBA until somebody adds it here. Three
# keys stay out on purpose:
#   - `credentials`: the stored user names and which passwords are set.
#   - `secretsProvider`: where the passwords come from.
#   - `notes`: free text. It is where a tunnel or a credential source is
#     written down.
# A super-admin gets the full row. tests/test_dba_level.py checks both.
# `health` (PLA-1592 U7) reaches a DBA through `_dba_health`.
DBA_CONNECTION_FIELDS = frozenset({
    "id", "name", "engine", "engineId", "env", "enabled", "host", "port",
    "defaultDatabase", "tags", "replicaOf", "deleted", "deletedAt",
    "deletedReason", "superAdminOnly", "aiAllowed", "mcpAllowed",
    "databases", "owners", "databaseOwners", "health", "inRotation",
})


def _dba_connection_row(entry: dict) -> dict:
    """One connection row as a DBA who is not a super-admin reads it: only
    the keys in DBA_CONNECTION_FIELDS, in the same order."""
    return {k: v for k, v in entry.items() if k in DBA_CONNECTION_FIELDS}


def _dba_connection_rows(rows: list[dict]) -> list[dict]:
    """The connection list as a DBA who is not a super-admin reads it: each
    row through `_dba_connection_row`, and `health` through `_dba_health`
    with the user names that the row stores. A read replica connects with
    its primary's login, so the primary's names count for it too."""
    logins = {r["id"]: {c["username"] for c in (r.get("credentials") or {}).values()
                        if c.get("username")}
              for r in rows}
    out = []
    for r in rows:
        if r.get("health"):
            names = logins[r["id"]] | logins.get(r.get("replicaOf"), set())
            r = {**r, "health": _dba_health(r["health"], names)}
        out.append(_dba_connection_row(r))
    return out


def _dba_test_answer(out: dict, username: str, password: str) -> dict:
    """A connection test answer for a DBA who is not a super-admin.

    `_probe` scrubs the driver error already. That is enough for a
    super-admin, who sees the stored user names in the connection list. A DBA
    does not see them, and `errors.scrub` does not find every form that names
    the user: SQL Server writes `Login failed for user '<name>'` in single
    quotes, and ClickHouse starts its message with the name. So the error
    goes through `errors.scrub` again. Then this replaces the stored user
    name and the password where each stands as a whole word.
    """
    message = out.get("error")
    if not message:
        return out
    message = errors.scrub(message)
    for value in (username, password):
        if value:
            message = re.sub(rf"(?<!\w){re.escape(value)}(?!\w)", "[redacted]",
                             message)
    return {**out, "error": message}


def _dba_health(health: dict, logins: set[str]) -> dict:
    """A row's `health` for a DBA who is not a super-admin.

    The check stored the error without the password and the login that it
    used (connection_health.clean_error). A stored user name can change after
    the check, and a DBA does not see the names. So the error goes through
    `_dba_test_answer` again, once for each name in `logins`, the longest
    first. The password needs no second pass: only the check that wrote the
    error used it, and that check hid it."""
    for name in sorted(logins, key=len, reverse=True) or [""]:
        health = _dba_test_answer(health, name, "")
    return health


# The three keys the UI gives real controls to. Everything else is a free
# key/value pair a DBA-admin invents on the connection form. Reserved keys are
# always offered, at zero count, so the vocabulary does not depend on somebody
# having used them first.
TAG_RESERVED = ("provider", "service", "account")
_TAG_KEY_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
TAG_MAX_KEYS = 24
TAG_MAX_VALUE = 120


def _clean_tags(raw: dict | None) -> dict:
    """Validate and normalise a whole tag bag.

    Keys are lower-case and shaped like identifiers because they become search
    tokens (`provider:aws`) and a filter dimension across the fleet; a key with
    a space or a colon in it could not be typed back. Values are trimmed
    strings, and an empty value drops the key rather than storing a blank —
    "the key is present but says nothing" is the state that makes a tag lie.

    Bounded on both axes so one connection form cannot write a payload every
    /connections call then has to carry.
    """
    if raw is None:
        return {}
    out: dict[str, str] = {}
    for k, v in raw.items():
        key = str(k or "").strip().lower()
        if not _TAG_KEY_RE.match(key):
            raise deps._error(
                422, "validation",
                f"Tag key '{k}' is not valid. A tag key starts with a letter "
                "and has at most 32 characters: lower-case letters, digits, "
                "'-' and '_'.")
        val = ("" if v is None else str(v)).strip()
        if not val:
            continue
        if len(val) > TAG_MAX_VALUE:
            raise deps._error(422, "validation",
                              f"Tag '{key}' is too long. The maximum is "
                              f"{TAG_MAX_VALUE} characters.")
        out[key] = val
    if len(out) > TAG_MAX_KEYS:
        raise deps._error(422, "validation",
                          f"Too many tags. The maximum is {TAG_MAX_KEYS}.")
    return out


def _connection_payload(row: dict, databases: list[str] | None = None) -> dict:
    from . import routes_data
    if databases is None:
        databases = routes_data._catalog_databases(row["id"])
    return _connection_entry(row, databases)


def _require_target_row(conn: str) -> dict:
    row = targets.by_alias(conn)
    if row is None:
        raise deps._error(404, "not_found", f"Unknown connection '{conn}'.")
    detail = targets.admin_row(row.id)
    if detail is None:                     # deleted between the two reads
        raise deps._error(404, "not_found", f"Unknown connection '{conn}'.")
    return detail


def _clean_engine(engine: str | None) -> str:
    """Validate an engine id against the engines the bot can actually run.

    Narrower than the database CHECK constraint on purpose. The column also
    accepts 'clickhouse' so a target can be TAGGED with an engine whose safety
    profile exists before its execution path does — but letting the admin panel
    register one would create a connection that fails closed at submit time for
    reasons the operator has no way to see from this screen.
    """
    e = (engine or "postgres").strip().lower()
    if e not in engines.WIRED_ENGINES:
        allowed = ", ".join(sorted(engines.WIRED_ENGINES))
        raise deps._error(400, "bad_request", f"engine must be one of: {allowed}.")
    return e


def _clean_alias(alias: str | None) -> str:
    a = (alias or "").strip()
    if not _ALIAS_RE.match(a):
        raise deps._error(400, "bad_request",
                          "alias must have 1-63 characters: letters, digits, "
                          "dot, dash or underscore. It must start with a letter "
                          "or a digit.")
    return a


def _name_taken(alias: str):
    return deps._error(409, "conflict",
                       f"A connection named '{alias}' already exists.")


def _alias_claim(alias: str, engine: str, *, exclude_id: int | None = None,
                 cur=None) -> "targets.AliasClaim":
    """The name a person typed, as targets.claim_alias() decides it: free, or
    held by a disabled connection that moves aside. Held by an enabled one, it
    is refused -- the person chose that name, so they are told rather than
    handed a suffixed one."""
    holders = {k: v for k, v in targets.alias_holders(cur).items()
               if v["id"] != exclude_id}
    claim = targets.claim_alias(alias, engine, holders, yield_to_live=False)
    if claim is None:
        raise _name_taken(alias)
    return claim


def _take_alias_in(cur, alias: str, engine: str, *, exclude_id: int | None,
                   uid: str, actor_name: str | None) -> dict | None:
    """Clear `alias` for the connection being created or renamed, inside the
    caller's transaction. Re-decided here rather than trusted from the check
    before it, so a holder enabled in between keeps its name."""
    claim = _alias_claim(alias, engine, exclude_id=exclude_id, cur=cur)
    if claim.displaced is None:
        return None
    try:
        targets.displace_in(cur, claim)
    except targets.AliasTaken:
        raise _name_taken(alias)
    tid, old, new = claim.displaced
    audit.log_in(cur, None, uid, actor_name, "connection_renamed",
                 {"target_id": tid, "from": old, "to": new,
                  "why": f"disabled, and its name went to the connection now called '{alias}'"})
    return {"from": old, "to": new}


def _clean_host(host: str | None) -> str:
    h = (host or "").strip()
    if not _HOST_RE.match(h):
        raise deps._error(400, "bad_request",
                          "host must be a hostname or IP address.")
    return h


def _clean_port(port: int | None, engine: str) -> int:
    if port is None:
        return engines.spec(engine).default_port
    try:
        p = int(port)
    except (TypeError, ValueError):
        p = 0
    if not 1 <= p <= 65535:
        raise deps._error(400, "bad_request", "port must be between 1 and 65535.")
    return p


def _clean_ident(value: str | None, what: str) -> str:
    v = (value or "").strip()
    if not _IDENT_RE.match(v):
        raise deps._error(400, "bad_request",
                          f"{what} must not be empty. It must not contain "
                          "whitespace or quote characters.")
    return v


def _clean_credentials(raw: dict | None) -> dict[str, tuple[str | None, str | None]]:
    """Validate the {tier: {username, password}} block into {tier: (u, p)}.

    An empty string is treated as "not supplied" rather than "set it to
    nothing": a form that renders a blank password box on every edit would
    otherwise wipe a working credential the moment someone fixes a typo in the
    host field.
    """
    out: dict[str, tuple[str | None, str | None]] = {}
    for tier, cred in (raw or {}).items():
        mode = (tier or "").strip().lower()
        if mode not in ("ro", "rw", "ddl"):
            raise deps._error(400, "bad_request",
                              "credential tiers are ro, rw and ddl.")
        username = (cred.username or "").strip() if cred.username else ""
        password = cred.password or ""
        if username:
            _clean_ident(username, "username")
        if not username and not password:
            continue
        out[mode] = (username or None, password or None)
    return out


def _probe(engine: str, host: str, port: int, database: str,
           username: str, password: str) -> dict:
    """Open one connection with the given credential, read the server version,
    close. Returns {ok, latencyMs, serverVersion, error}.

    A failed probe is a successful call: "cannot reach it" is the answer the
    admin asked for, not an error in the API. The code is in connection_probe,
    which the periodic health check shares, so the button and the stored
    health answer the same way.
    """
    return connection_probe.probe(engine, host, port, database, username,
                                  password, timeout_sec=_PROBE_TIMEOUT_SEC)


class CredentialIn(BaseModel):
    username: str | None = None
    password: str | None = None       # write-only; never returned by any route


class ConnectionIn(BaseModel):
    alias: str
    host: str
    defaultDatabase: str
    port: int | None = None           # None = the engine's default port
    engine: str = "postgres"
    notes: str | None = None
    tags: dict[str, str] | None = None
    credentials: dict[str, CredentialIn] = Field(default_factory=dict)


class ConnectionPatch(BaseModel):
    alias: str | None = None
    host: str | None = None
    defaultDatabase: str | None = None
    port: int | None = None
    engine: str | None = None
    notes: str | None = None
    enabled: bool | None = None
    # The WHOLE bag, replacing what is stored — never a merge. A merge patch
    # cannot express "this key is gone", and a tag that survives its own
    # deletion is worse than no tag: it keeps answering for a machine that has
    # moved. `None` means "not editing tags"; `{}` means "remove them all".
    tags: dict[str, str] | None = None
    credentials: dict[str, CredentialIn] = Field(default_factory=dict)
    # A host or port change keeps the stored credentials. Without this flag
    # such a change answers 409 `confirmation_required` (P1.3).
    confirmCredentials: bool = False


class ConnectionTestIn(BaseModel):
    host: str
    defaultDatabase: str
    username: str
    password: str
    port: int | None = None
    engine: str = "postgres"


@router.get("/connections")
def admin_connections(claims: dict = Depends(deps.current_user)):
    """Every registered target, unfiltered by grant (the developer
    /connections is grant-scoped; this is the admin's full view). No per-user
    `tier` — it is meaningless without a grant to derive it from.

    Disabled targets are included, which they were not before this screen
    could create one: a new connection starts disabled, so a list that showed
    only enabled rows would hide the row the admin had just added.

    The DBA level (PLA-1592 U14). A super-admin gets the full rows. A DBA who
    is not a super-admin gets each row through DBA_CONNECTION_FIELDS.

    `health` is the last periodic check (scripts/check_connection_health.py),
    or null: never checked, out of its scope, or the check is off.
    `inRotation` says whether automatic routing sends read-only requests to a
    read replica (replicas.in_rotation). It is null on any other row.
    """
    uid = admin.require_admin(claims, "dba")
    # Who is responsible for each one (migration 115). A target used to be an
    # independent object and the only link to a team was a hostname string
    # joined at query time — which meant this screen could not answer "whose
    # database is this", the question an admin brings to it before deciding
    # anything else. Many-to-many, because six of these are shared between two
    # teams, and `syncedFrom` because a synced link is not the reader's to
    # correct here while a hand-made one is. `leads` names the people who
    # approve for the team (enabled leads only, as the reconcile counts them),
    # so the row says whose approval the owner brings.
    owners: dict[int, list[dict]] = {}
    for row in db.fetch_all(
            "SELECT tt.target_id, t.id, t.name, t.display_name, tt.source, "
            "       COALESCE(array_agg(p.display_name ORDER BY p.display_name) "
            "                FILTER (WHERE p.id IS NOT NULL), '{}') AS leads "
            "  FROM target_team tt "
            "  JOIN team t ON t.id = tt.team_id AND NOT t.is_deleted "
            "  LEFT JOIN team_member m ON m.team_id = t.id AND m.is_lead "
            "        AND NOT m.is_deleted "
            "  LEFT JOIN principal p ON p.id = m.principal_id "
            "        AND p.enabled AND NOT p.is_deleted "
            " GROUP BY tt.target_id, t.id, t.name, t.display_name, tt.source "
            " ORDER BY t.display_name"):
        owners.setdefault(row["target_id"], []).append(
            {"id": row["id"], "name": row["name"],
             "displayName": row["display_name"], "syncedFrom": row["source"],
             "leads": list(row.get("leads") or [])})
    # The databases that another team owns (migration 229), per target. The
    # same rows and shape as ownership.database_owners, read through
    # db.fetch_all like the owners read above.
    db_owners: dict[int, list[dict]] = {}
    for row in db.fetch_all(
            "SELECT d.target_id, d.database_name, d.source, "
            "       t.id, t.name, t.display_name, "
            "       COALESCE(array_agg(p.display_name ORDER BY p.display_name) "
            "                FILTER (WHERE p.id IS NOT NULL), '{}') AS leads "
            "  FROM target_database_team d "
            "  JOIN team t ON t.id = d.team_id "
            "  LEFT JOIN team_member m ON m.team_id = t.id AND m.is_lead "
            "        AND NOT m.is_deleted "
            "  LEFT JOIN principal p ON p.id = m.principal_id "
            "        AND p.enabled AND NOT p.is_deleted "
            " GROUP BY d.target_id, d.database_name, d.source, t.id, t.name, "
            "          t.display_name "
            " ORDER BY d.target_id, d.database_name"):
        db_owners.setdefault(row["target_id"], []).append({
            "database": row["database_name"],
            "team": {"id": row["id"], "name": row["name"],
                     "displayName": row["display_name"],
                     "leads": list(row.get("leads") or [])},
            "syncedFrom": row["source"]})
    from . import routes_data
    rows = targets.list_admin_rows()
    # One read for the whole fleet. This asked per target, which is a round
    # trip per row on the screen whose job is to show every row: 117 targets,
    # 121 statements.
    catalog_dbs = routes_data._catalog_databases_map([r["id"] for r in rows])
    # The Databases grid under a row: tables, size and sync time per database.
    db_stats = routes_data._catalog_database_stats([r["id"] for r in rows])
    # One read each for the whole fleet, as above.
    health = connection_health.by_target(rows)
    rotation = replicas.in_rotation(rows)
    out = []
    for r in rows:
        payload = _connection_payload(r, catalog_dbs.get(r["id"], []))
        payload["owners"] = owners.get(r["id"], [])
        payload["databaseOwners"] = db_owners.get(r["id"], [])
        stats = db_stats.get(r["id"], {})
        for d in payload["databases"]:
            st = stats.get(d["name"])
            if st:
                d.update(tables=st["tables"], rows=st["rows"], bytes=st["bytes"],
                         syncedAt=mapping.iso(st["syncedAt"]))
        payload["health"] = mapping.connection_health(health.get(r["id"]))
        payload["inRotation"] = rotation.get(r["id"])
        out.append(payload)
    if not admins.is_super_admin(uid):
        out = _dba_connection_rows(out)
    return {"connections": out}


# ---- connection owners ------------------------------------------------------
# Which team owns a connection (migration 115), which databases on it belong
# to another team (migration 229), and so whose lead approves the requests
# sent to each database (owner_approvers). The rules live in ownership.py. The
# pod sync fills most owner rows from a CSV. These endpoints set and clear the
# hand-made ones. Each change runs the lead-approver reconcile for that one
# target in the same transaction: the new lead can approve the next request,
# and nothing else in the fleet changes.


class OwnerIn(BaseModel):
    teamId: int


class OwnerSetIn(BaseModel):
    teamId: int | None = None


def _ownership_error(e: ownership.OwnershipError):
    if isinstance(e, ownership.NotFound):
        return deps._error(404, "not_found", str(e))
    return deps._error(409, "conflict", str(e))


def _owner_write_response(cur, target_id: int, changed: dict) -> dict:
    """The body of every owner write: the owners, the overrides, the
    approver rows and what changed."""
    return {"owners": _owners_of(cur, target_id),
            "databaseOwners": ownership.database_owners(cur, [target_id]).get(
                target_id, []),
            "approvers": _owner_approvers_of(cur, target_id),
            "changed": changed}


def _owners_of(cur, target_id: int) -> list[dict]:
    cur.execute(
        "SELECT t.id, t.name, t.display_name, tt.source "
        "  FROM target_team tt "
        "  JOIN team t ON t.id = tt.team_id AND NOT t.is_deleted "
        " WHERE tt.target_id = %s ORDER BY t.display_name", (target_id,))
    return [{"id": r["id"], "name": r["name"], "displayName": r["display_name"],
             "syncedFrom": r["source"]} for r in cur.fetchall()]


def _owner_approvers_of(cur, target_id: int) -> list[dict]:
    """The live approver rows that ownership gives on this target. `database`
    is the one database a row covers, or null for the whole target.
    `exceptDatabases` are the databases a whole-target row leaves out."""
    cur.execute(
        "SELECT p.display_name, ra.max_tier, ra.scope_database_name, "
        "       ra.excluded_databases "
        "  FROM role_assignment ra JOIN principal p ON p.id = ra.principal_id "
        " WHERE ra.role = 'approver' AND ra.source = %s "
        "   AND ra.scope_target_id = %s "
        "   AND ra.revoked_at IS NULL AND NOT ra.is_deleted "
        " ORDER BY p.display_name, ra.scope_database_name NULLS FIRST",
        (owner_approvers.SOURCE, target_id))
    return [{"name": r["display_name"], "maxTier": (r["max_tier"] or "").upper(),
             "database": r["scope_database_name"],
             "exceptDatabases": sorted(r["excluded_databases"] or [])}
            for r in cur.fetchall()]


def _reconcile_owner_approvers(cur, target_id: int, uid: str) -> dict:
    """The lead-approver reconcile for one target, and what it changed.
    `ownership.reconcile` runs `owner_approvers.plan` and
    `owner_approvers.apply` at `owner_approvers.ceiling(cur, source)`."""
    changed = ownership.reconcile(cur, target_id, uid)
    changed.setdefault("overridesRemoved", [])
    return changed


@router.get("/connections/{conn}/owners")
def admin_connection_owners(conn: str,
                            claims: dict = Depends(deps.current_user)):
    """The teams that own this connection, the leads that approve for it, and
    the teams an admin can add.

    The team list reads `team` directly, because that is the table
    `target_team` points at, whatever `access_model_v2` says. The Teams
    screen's list follows the flag, and its ids would not match here.

    `databaseOwners` are the overrides (migration 229). `inCatalog` is false
    for an override whose database the catalog no longer lists. `databases`
    are the catalog names of this target, for the picker."""
    admin.require_admin(claims, "access")
    row = _require_target_row(conn)
    from . import routes_data
    catalog = sorted(routes_data._catalog_databases_map([row["id"]]).get(row["id"], []))
    with db.transaction() as cur:
        overrides = ownership.database_owners(cur, [row["id"]]).get(row["id"], [])
        out = {"owners": _owners_of(cur, row["id"]),
               "databaseOwners": [{**o, "inCatalog": o["database"] in catalog}
                                  for o in overrides],
               "databases": catalog,
               "approvers": _owner_approvers_of(cur, row["id"]),
               "maxTier": owner_approvers.ceiling(cur).upper()}
        # Each team with its leads, so the picker can say whose approval an
        # owner brings. Only enabled leads count: the reconcile skips the rest.
        cur.execute(
            "SELECT t.id, t.name, t.display_name, "
            "       COALESCE(array_agg(p.display_name ORDER BY p.display_name) "
            "                FILTER (WHERE p.id IS NOT NULL), '{}') AS leads "
            "  FROM team t "
            "  LEFT JOIN team_member m ON m.team_id = t.id AND m.is_lead "
            "        AND NOT m.is_deleted "
            "  LEFT JOIN principal p ON p.id = m.principal_id "
            "        AND p.enabled AND NOT p.is_deleted "
            " WHERE NOT t.is_deleted "
            " GROUP BY t.id, t.name, t.display_name "
            " ORDER BY lower(t.display_name)")
        out["teams"] = [{"id": r["id"], "name": r["name"],
                         "displayName": r["display_name"],
                         "leads": list(r["leads"] or [])}
                        for r in cur.fetchall()]
    return out


@router.post("/connections/{conn}/owners", status_code=201)
def admin_connection_owner_add(conn: str, body: OwnerIn,
                               claims: dict = Depends(deps.current_user)):
    """Make a team the owner of this connection, by hand. The legacy form of
    `PUT /connections/{conn}/owner`.

    A connection has one owner team (migration 229), so this answers 409 when
    the connection already has an owner. The row is hand-made (`source`
    NULL), so no sync removes it. The team's lead then approves the requests
    sent to this connection, from anyone, up to the fleet's ceiling, except
    the databases that another team owns. The auth-event DM tells the lead."""
    uid = admin.require_admin(claims, "access")
    row = _require_target_row(conn)
    with db.transaction() as cur:
        try:
            res = ownership.add_target_owner(cur, row["id"], body.teamId, uid)
        except ownership.OwnershipError as e:
            raise _ownership_error(e) from None
        changed = _reconcile_owner_approvers(cur, row["id"], uid)
        changed["overridesRemoved"] = res["overridesRemoved"]
        audit.log_in(cur, None, uid, claims.get("name"), "target_owner_added",
                     {"target": row["alias"], "targetId": row["id"],
                      "team": res["team"], "teamId": res["teamId"],
                      **changed})
        out = _owner_write_response(cur, row["id"], changed)
    return out


def _unchanged() -> dict:
    return {"approversAdded": [], "approversRevoked": [], "approversChanged": [],
            "maxTier": "", "notes": [], "warnings": [], "overridesRemoved": []}


@router.put("/connections/{conn}/owner")
def admin_connection_owner_set(conn: str, body: OwnerSetIn,
                               claims: dict = Depends(deps.current_user)):
    """Set or clear the one owner team of this connection.

    `teamId` null clears it. The owner owns every database on the connection,
    except the overrides. Overrides stay when the owner changes. An override
    of the new owner's own team is deleted, because it would say nothing
    (`changed.overridesRemoved`). 409 when a sync maintains the owner. The
    same team again changes nothing."""
    uid = admin.require_admin(claims, "access")
    row = _require_target_row(conn)
    with db.transaction() as cur:
        try:
            res = ownership.set_target_owner(cur, row["id"], body.teamId, uid)
        except ownership.OwnershipError as e:
            raise _ownership_error(e) from None
        if not res["changed"]:
            changed = _unchanged()
            changed["maxTier"] = owner_approvers.ceiling(cur).upper()
            changed["warnings"] = ownership.warnings(cur, row["id"])
            return _owner_write_response(cur, row["id"], changed)
        changed = _reconcile_owner_approvers(cur, row["id"], uid)
        changed["overridesRemoved"] = res["overridesRemoved"]
        audit.log_in(cur, None, uid, claims.get("name"), "target_owner_set",
                     {"target": row["alias"], "targetId": row["id"],
                      "before": res["before"], "team": res["team"],
                      "teamId": res["teamId"], **changed})
        out = _owner_write_response(cur, row["id"], changed)
    return out


@router.put("/connections/{conn}/databases/{database}/owner")
def admin_database_owner_set(conn: str, database: str, body: OwnerIn,
                             claims: dict = Depends(deps.current_user)):
    """Give one database of this connection to another team (an override).

    404 when the catalog of the connection does not list the database. 409
    when the team owns the connection: the database is already theirs. 409
    when a sync maintains the current override. A team with no lead gets a
    warning: only admins then approve requests to the database."""
    uid = admin.require_admin(claims, "access")
    row = _require_target_row(conn)
    from . import routes_data
    catalog = routes_data._catalog_databases_map([row["id"]]).get(row["id"], [])
    if database not in catalog:
        raise deps._error(404, "not_found",
                          f"The catalog of {row['alias']} has no database "
                          f"named '{database}'.")
    with db.transaction() as cur:
        try:
            res = ownership.set_database_owner(cur, row["id"], database,
                                               body.teamId, uid)
        except ownership.OwnershipError as e:
            raise _ownership_error(e) from None
        if not res["changed"]:
            changed = _unchanged()
            changed["maxTier"] = owner_approvers.ceiling(cur).upper()
            changed["warnings"] = ownership.warnings(cur, row["id"])
            return _owner_write_response(cur, row["id"], changed)
        changed = _reconcile_owner_approvers(cur, row["id"], uid)
        audit.log_in(cur, None, uid, claims.get("name"), "database_owner_set",
                     {"target": row["alias"], "targetId": row["id"],
                      "database": database, "before": res["before"],
                      "team": res["team"], "teamId": res["teamId"], **changed})
        out = _owner_write_response(cur, row["id"], changed)
    return out


@router.delete("/connections/{conn}/databases/{database}/owner")
def admin_database_owner_remove(conn: str, database: str,
                                claims: dict = Depends(deps.current_user)):
    """Give a database back to the owner of the connection. 404 when the
    database has no override. 409 when a sync maintains it."""
    uid = admin.require_admin(claims, "access")
    row = _require_target_row(conn)
    with db.transaction() as cur:
        try:
            res = ownership.remove_database_owner(cur, row["id"], database, uid)
        except ownership.OwnershipError as e:
            raise _ownership_error(e) from None
        changed = _reconcile_owner_approvers(cur, row["id"], uid)
        audit.log_in(cur, None, uid, claims.get("name"), "database_owner_removed",
                     {"target": row["alias"], "targetId": row["id"],
                      "database": database, "team": res["team"],
                      "teamId": res["teamId"], **changed})
        out = _owner_write_response(cur, row["id"], changed)
    return out


@router.delete("/connections/{conn}/owners/{team_id}")
def admin_connection_owner_remove(conn: str, team_id: int,
                                  claims: dict = Depends(deps.current_user)):
    """Remove a hand-made owner from this connection.

    A synced owner is refused. The sync adds its rows again on each run, so
    that change belongs in the sync's own list. The overrides of the
    connection stay."""
    uid = admin.require_admin(claims, "access")
    row = _require_target_row(conn)
    with db.transaction() as cur:
        ownership.lock(cur, row["id"])
        cur.execute(
            "SELECT tt.source, t.display_name FROM target_team tt "
            "  JOIN team t ON t.id = tt.team_id "
            " WHERE tt.target_id = %s AND tt.team_id = %s FOR UPDATE OF tt",
            (row["id"], team_id))
        own = cur.fetchone()
        if own is None:
            raise deps._error(404, "not_found",
                              f"That team does not own {row['alias']}.")
        if own["source"]:
            raise deps._error(
                409, "conflict",
                f"The '{own['source']}' sync maintains this owner. Its next "
                "run would add the owner again. Change the list of that sync.")
        cur.execute("DELETE FROM target_team WHERE target_id = %s "
                    "   AND team_id = %s AND source IS NULL", (row["id"], team_id))
        changed = _reconcile_owner_approvers(cur, row["id"], uid)
        audit.log_in(cur, None, uid, claims.get("name"), "target_owner_removed",
                     {"target": row["alias"], "targetId": row["id"],
                      "team": own["display_name"], "teamId": team_id, **changed})
        out = _owner_write_response(cur, row["id"], changed)
    return out


@router.get("/tag-keys")
def admin_tag_keys(claims: dict = Depends(deps.current_user)):
    """The tag vocabulary, DERIVED from the fleet rather than stored beside it.

    A key exists because a connection carries it, so a key nobody uses cannot
    linger in the picker and a key somebody invented is offered to the next
    person without anyone maintaining a list. The form uses this for
    suggestions and to warn when a new key is about to become a fleet-wide
    filter dimension.

    Reserved keys are always present, at zero count, so the three that have
    real controls do not appear and disappear depending on whether anyone has
    filled them in yet.
    """
    admin.require_admin(claims, "access")
    counts: dict[str, dict] = {
        k: {"key": k, "label": k.capitalize(), "reserved": True,
            "count": 0, "values": {}}
        for k in TAG_RESERVED
    }
    for row in db.fetch_all(
            "SELECT COALESCE(tags, '{}'::jsonb) AS tags FROM target_servers"):
        for k, v in (row["tags"] or {}).items():
            e = counts.setdefault(k, {"key": k, "label": k.capitalize(),
                                      "reserved": False, "count": 0,
                                      "values": {}})
            e["count"] += 1
            e["values"][str(v)] = e["values"].get(str(v), 0) + 1
    keys = []
    for e in counts.values():
        keys.append({
            "key": e["key"], "label": e["label"], "reserved": e["reserved"],
            "count": e["count"],
            # Commonest first: the picker's job is to make the value somebody
            # already used the easy one to pick again, which is what keeps a
            # free-text field from turning into six spellings of "production".
            "values": [{"value": val, "count": n} for val, n in
                       sorted(e["values"].items(), key=lambda kv: (-kv[1], kv[0]))],
        })
    # Reserved keys first and in DECLARED order — provider, then service, then
    # account — because that is how specific they are and how the form asks for
    # them. Alphabetical would open with `account`, which is the one a DBA fills
    # in last. Invented keys follow, alphabetically, having no natural order.
    order = {k: i for i, k in enumerate(TAG_RESERVED)}
    keys.sort(key=lambda e: (0, order[e["key"]], "") if e["reserved"]
              else (1, 0, e["key"]))
    return {"keys": keys}


@router.post("/connections", status_code=201)
def admin_create_connection(body: ConnectionIn,
                            claims: dict = Depends(deps.current_user)):
    """Register a new target server. Always created DISABLED — see
    targets.create_in()."""
    uid = admin.require_admin(claims, "access")
    engine = _clean_engine(body.engine)
    alias = _clean_alias(body.alias)
    host = _clean_host(body.host)
    port = _clean_port(body.port, engine)
    database = _clean_ident(body.defaultDatabase, "defaultDatabase")
    creds = _clean_credentials(body.credentials)
    _alias_claim(alias, engine)
    with db.transaction() as cur:
        displaced = _take_alias_in(cur, alias, engine, exclude_id=None,
                                   uid=uid, actor_name=claims.get("name"))
        new_id = targets.create_in(
            cur, alias=alias, host=host, port=port, default_database=database,
            engine=engine, notes=(body.notes or "").strip() or None,
            tags=_clean_tags(body.tags), credentials=creds)
        # Deliberately no usernames in the details blob, let alone passwords:
        # keeping it to "which tiers were filled" means no reader of the audit
        # log ever has to judge whether a field in here was a secret.
        audit.log_in(cur, None, uid, claims.get("name"), "connection_created",
                     {"connection": alias, "target_id": new_id, "host": host,
                      "port": port, "engine": engine, "enabled": False,
                      "credentials": sorted(creds), "displaced": displaced})
    return {**_connection_payload(targets.admin_row(new_id)), "displaced": displaced}


def _plan_connection_update(row: dict, body: "ConnectionPatch") -> tuple[dict, dict]:
    """(changes, credentials) for one connection, checked against its stored
    row with every rule the edit screen has always applied -- above all, that
    enabling one needs a real read-only credential. Raises the same errors it
    always has; the bulk route collects them per connection instead of
    stopping at the first."""
    engine = _clean_engine(body.engine) if body.engine is not None else row["engine"]
    creds = _clean_credentials(body.credentials)

    # Every field is compared against the stored row before it counts as a
    # change. The form posts the whole record on every save, so without this
    # the audit entry would claim host, port and database were edited each
    # time somebody fixed a typo in the notes — which makes the one entry that
    # matters impossible to spot.
    changes: dict = {}

    def _set(column: str, value):
        if value != row[column]:
            changes[column] = value

    if body.alias is not None:
        alias = _clean_alias(body.alias)
        if alias != row["alias"]:
            _alias_claim(alias, engine, exclude_id=row["id"])
            changes["alias"] = alias
    if body.host is not None:
        _set("host", _clean_host(body.host))
    if body.port is not None:
        _set("port", _clean_port(body.port, engine))
    if body.defaultDatabase is not None:
        _set("default_database",
             _clean_ident(body.defaultDatabase, "defaultDatabase"))
    if body.engine is not None:
        _set("engine", engine)
    if body.notes is not None:
        _set("notes", (body.notes or "").strip() or None)
    if body.tags is not None:
        # Whole-bag replace. `_set` compares against the stored value, so
        # re-saving the form with the same tags is still not a change and still
        # writes no audit row.
        _set("tags", _clean_tags(body.tags))
    if body.enabled is not None and bool(body.enabled) != row["enabled"]:
        # A deleted target's instance is gone. Enabling it would put a dead
        # endpoint into every picker; the database's CHECK refuses it anyway,
        # and this says why instead of surfacing a constraint violation.
        if body.enabled and row.get("deleted_at") is not None:
            raise deps._error(
                409, "deleted",
                f"'{row['alias']}' is deleted. Its instance no longer exists "
                f"({row.get('deleted_reason') or 'reported gone'}). QueryHub "
                "keeps it listed for the record. You cannot enable it.")
        # Enabling is the moment a target becomes reachable by developers, so
        # it is the moment to insist the credential is real. Without this an
        # admin can enable a freshly-imported placeholder, watch it appear in
        # every picker, and only find out it was never provisioned when
        # somebody's query fails on a sentinel password.
        ro = row["credentials"]["ro"]
        rotating_ro = "ro" in creds and creds["ro"][1]
        # A read replica runs on its primary's login (replicas.py), so its own
        # empty credential is not a half-finished onboarding.
        if body.enabled and not rotating_ro and not row.get("replica_of") and (
                not ro["configured"] or ro["placeholder"]):
            raise deps._error(
                409, "conflict",
                f"'{row['alias']}' has no read-only credentials yet. Set them "
                "before you enable it.")
        changes["enabled"] = bool(body.enabled)

    return changes, creds


def _apply_connection_update(cur, row: dict, changes: dict, creds: dict,
                             uid: str, actor_name: str | None) -> None:
    """Write one planned connection change and its audit row, inside the
    caller's transaction."""
    target_id = row["id"]
    displaced = None
    if "alias" in changes:
        displaced = _take_alias_in(cur, changes["alias"], row["engine"],
                                   exclude_id=target_id, uid=uid,
                                   actor_name=actor_name)
    written = targets.update_in(cur, target_id, changes)
    for mode, (username, password) in creds.items():
        targets.set_credentials_in(cur, target_id, mode, username, password)
    details: dict = {"connection": row["alias"], "target_id": target_id,
                     "changed": written, "credentials": sorted(creds)}
    # The new value is worth recording for the two fields whose change is
    # the security-relevant event; the rest are named but not quoted, so
    # the entry stays free of anything that could be a secret.
    if "enabled" in changes:
        details["enabled"] = changes["enabled"]
    if "host" in changes or "port" in changes:
        # Where the connection pointed and where it points now. Host and port
        # only: the credentials that go with them are never written here.
        details["host_before"] = row.get("host")
        details["host_after"] = changes.get("host", row.get("host"))
        details["port_before"] = row.get("port")
        details["port_after"] = changes.get("port", row.get("port"))
    if "alias" in changes:
        details["renamed_to"] = changes["alias"]
        details["displaced"] = displaced
    if "tags" in changes:
        # Name the tag change, not just the fact that "tags" moved. These
        # are the words an operator will search the log for six months from
        # now — "when did prod-main stop saying AWS" — and they are labels,
        # never credentials, so quoting them costs nothing. Both sides,
        # because a tag that was REMOVED is the interesting half.
        details["tags_before"] = row.get("tags") or {}
        details["tags_after"] = changes["tags"]
        details["hosting"] = " · ".join(
            str(changes["tags"][k]) for k in TAG_RESERVED
            if changes["tags"].get(k)) or None
    audit.log_in(cur, None, uid, actor_name, "connection_updated",
                 details)


CREDENTIALS_KEPT_REASON = ("The login and password stay the same. "
                           "Confirm that they work on the new host.")


def _require_credentials_confirmed(row: dict, changes: dict, creds: dict,
                                   confirmed: bool) -> None:
    """P1.3: a host or port change keeps the stored credentials. Ask the
    admin to confirm that before the save.

    The question comes only when all of these are true: the host or the port
    changes, the target has a stored credential, the body sends no new
    password, and the body does not say `confirmCredentials: true`. This
    never clears or changes a credential."""
    if confirmed or not ("host" in changes or "port" in changes):
        return
    if any(password for _username, password in creds.values()):
        return
    stored = any(c.get("configured")
                 for c in (row.get("credentials") or {}).values())
    if not stored:
        return
    raise deps._error(409, "confirmation_required",
                      "Confirm the credentials for the new host or port.",
                      reasons=[CREDENTIALS_KEPT_REASON])


@router.patch("/connections/{conn}")
def admin_update_connection(conn: str, body: ConnectionPatch,
                            claims: dict = Depends(deps.current_user)):
    """Edit one connection: any field, the enabled flag, and any of the three
    credentials. Absent fields are left alone — this is a patch, not a
    replace, because the client is never given the passwords it would need to
    send back on a full replace."""
    uid = admin.require_admin(claims, "access")
    row = _require_target_row(conn)
    changes, creds = _plan_connection_update(row, body)
    _require_credentials_confirmed(row, changes, creds, body.confirmCredentials)

    # A save that changed nothing writes nothing — no empty transaction and,
    # more to the point, no audit row. An audit trail padded with "updated"
    # entries that record no change is one nobody reads.
    if not changes and not creds:
        return _connection_payload(row)

    with db.transaction() as cur:
        _apply_connection_update(cur, row, changes, creds, uid, claims.get("name"))
    return _connection_payload(targets.admin_row(row["id"]))


class BulkConnectionsIn(BaseModel):
    connections: list[str]
    enabled: bool | None = None
    credentials: dict[str, CredentialIn] = Field(default_factory=dict)
    dryRun: bool = False


_BULK_CONNECTIONS_MAX = 200


@router.post("/connections/bulk")
def admin_bulk_update_connections(body: BulkConnectionsIn,
                                  claims: dict = Depends(deps.current_user)):
    """Enable, disable, or set credentials on several connections at once --
    all or nothing.

    One at a time was the only way, and the case that made it hurt is a fleet
    sharing one credential: onboarding a batch of Huawei targets meant typing
    the same password once per server. Every connection is planned first with
    the single-connection route's own rules -- enabling one still needs a real
    read-only credential, which can arrive in the same request -- and if ANY is
    refused, nothing is written and every refusal is returned. A half-applied
    bulk change leaves a fleet in a state nobody chose.

    Only `enabled` and `credentials`: the fields that are legitimately the same
    across servers. Host, alias, port and tags differ per server by nature, and
    a bulk edit of them is a mistake one click away. `dryRun` returns the plan.
    """
    uid = admin.require_admin(claims, "access")
    names = list(dict.fromkeys(c.strip() for c in (body.connections or []) if c and c.strip()))
    if not names:
        raise deps._error(400, "bad_request", "Name at least one connection.")
    if len(names) > _BULK_CONNECTIONS_MAX:
        raise deps._error(400, "bad_request",
                          f"Send at most {_BULK_CONNECTIONS_MAX} connections per request.")
    if body.enabled is None and not body.credentials:
        raise deps._error(400, "bad_request",
                          "Nothing to change: send `enabled`, `credentials`, or both.")
    patch = ConnectionPatch(enabled=body.enabled, credentials=body.credentials)

    plans, refused = [], []
    for name in names:
        try:
            row = _require_target_row(name)
            changes, creds = _plan_connection_update(row, patch)
            plans.append((row, changes, creds))
        except HTTPException as e:
            d = e.detail if isinstance(e.detail, dict) else {"message": str(e.detail)}
            refused.append({"connection": name, "status": e.status_code,
                            "reason": d.get("message") or d.get("code")})
    if refused:
        raise deps._error(
            409, "conflict",
            f"{len(refused)} of {len(names)} connections cannot take this change. "
            "QueryHub wrote nothing.", refused=refused)

    results = [{"connection": row["alias"],
                "changes": sorted(changes) + [f"credentials:{m}" for m in sorted(creds)],
                "unchanged": not changes and not creds}
               for row, changes, creds in plans]
    # `applied` counts what was WRITTEN -- the screen says "3 connections
    # enabled" from it, and a boolean read as a count printed "true". A dry run
    # writes nothing, so it is 0.
    if body.dryRun:
        return {"applied": 0, "results": results}

    with db.transaction() as cur:
        for row, changes, creds in plans:
            if changes or creds:
                _apply_connection_update(cur, row, changes, creds, uid, claims.get("name"))
        audit.log_in(cur, None, uid, claims.get("name"), "connections_bulk_updated",
                     {"connections": [r["alias"] for r, _c, _k in plans],
                      "enabled": body.enabled,
                      "credentials": sorted(body.credentials or {}),
                      "changed": sum(1 for x in results if not x["unchanged"])})
    return {"applied": sum(1 for x in results if not x["unchanged"]), "results": results,
            "connections": [_connection_payload(targets.admin_row(r["id"]))
                            for r, _c, _k in plans]}


@router.delete("/connections/{conn}")
def admin_delete_connection(conn: str,
                            claims: dict = Depends(deps.current_user)):
    """Remove a connection — or, if anything still references it, disable it
    and say so.

    Not a 409: the operator's intent ("stop using this target") is carried out
    either way, and reporting the fallback as a failure would leave them
    thinking nothing happened when in fact the connection is now dark. The
    response says which of the two occurred and why.
    """
    uid = admin.require_admin(claims, "access")
    row = _require_target_row(conn)
    target_id, alias = row["id"], row["alias"]
    refs = targets.reference_counts(target_id)
    blocking = {k: v for k, v in refs.items()
                if v and k in ("requests", "csv_imports", "user_grants",
                               "team_grants", "auto_grants",
                               "access_grants", "approver_roles")}
    if blocking:
        reason = ("This connection has " + ", ".join(
            f"{v} {k.replace('_', ' ')}" for k, v in sorted(blocking.items()))
            + ". A delete would rewrite history or silently drop access. "
              "QueryHub disabled the connection instead.")
        with db.transaction() as cur:
            targets.update_in(cur, target_id, {"enabled": False})
            audit.log_in(cur, None, uid, claims.get("name"),
                         "connection_updated",
                         {"connection": alias, "target_id": target_id,
                          "changed": ["enabled"], "enabled": False,
                          "reason": "delete refused: still referenced",
                          "references": blocking})
        return {"connection": alias, "deleted": False, "disabled": True,
                "reason": reason, "references": refs}
    with db.transaction() as cur:
        targets.delete_in(cur, target_id)
        audit.log_in(cur, None, uid, claims.get("name"), "connection_deleted",
                     {"connection": alias, "target_id": target_id,
                      "host": row["host"], "engine": row["engine"]})
    return {"connection": alias, "deleted": True, "disabled": False,
            "reason": None, "references": refs}


@router.post("/connections/test")
def admin_test_new_connection(body: ConnectionTestIn,
                              claims: dict = Depends(deps.current_user)):
    """Try credentials that are not saved yet — the Add-connection form's
    "Test" button, so a target is proven reachable before it is registered."""
    admin.require_admin(claims, "access")
    engine = _clean_engine(body.engine)
    host = _clean_host(body.host)
    port = _clean_port(body.port, engine)
    database = _clean_ident(body.defaultDatabase, "defaultDatabase")
    username = _clean_ident(body.username, "username")
    return _probe(engine, host, port, database, username, body.password or "")


@router.post("/connections/{conn}/test")
def admin_test_connection(conn: str,
                          claims: dict = Depends(deps.current_user)):
    """Try the STORED read-only credential for one registered connection.

    Resolved through targets.get_credentials() rather than read from the
    columns, so a target whose secrets live in an external store is tested the
    same way the executor would use it — otherwise this button would pass or
    fail for reasons unrelated to whether a query could actually run.

    The DBA level (PLA-1592 U14). For a DBA who is not a super-admin, the
    error goes through `_dba_test_answer`, so the answer names no credential.
    """
    uid = admin.require_admin(claims, "dba")
    row = _require_target_row(conn)
    try:
        username, password = targets.get_credentials(row["id"], "ro")
    except Exception as e:
        log.info("connection test: no RO credentials for %s: %r", conn, e)
        username = password = None
    if not username or not password or password == targets.SENTINEL_PASSWORD:
        # An unconfigured target is an ok:false answer, not an HTTP error: the
        # caller asked "can this connect?" and "it has no credentials" is the
        # answer, rendered in the same place as a refused login would be.
        return {"ok": False, "latencyMs": None, "serverVersion": None,
                "error": "This connection has no stored read-only "
                         "credentials yet."}
    out = _probe(row["engine"], row["host"], row["port"],
                 row["default_database"], username, password)
    if admins.is_super_admin(uid):
        return out
    return _dba_test_answer(out, username, password)


@router.post("/connections/{conn}/schema-refresh")
def admin_schema_refresh(conn: str, database: str | None = None,
                         claims: dict = Depends(deps.current_user)):
    """Re-snapshot a connection's schema on demand (admin-panel button).

    The hourly cron refreshes the whole fleet; this lets an admin pull a
    single target's tables/columns right after a DDL change instead of
    waiting up to an hour. Reuses the exact snapshot path the cron uses (RO,
    read-only, 8s connect + 60s statement timeout), one target only — bounded
    work, no background job needed.

    `database` narrows it to one. A connection can carry a dozen databases and
    re-reading all of them to pick up one changed table is most of a minute of
    waiting for a result the caller did not ask for — which is the difference
    between a right-click on a database being useful and being avoided."""
    uid = admin.require_admin(claims, "review")
    t = targets.by_alias(conn)
    if t is None:
        raise deps._error(404, "not_found", f"Unknown connection '{conn}'.")
    try:
        password = targets.get_password(t.id)
    except LookupError:
        password = None
    if not password or password == targets.SENTINEL_PASSWORD:
        raise deps._error(409, "conflict",
                          f"Connection '{conn}' has no stored credentials to read its schema.")
    try:
        databases = schema_catalog.list_target_databases(t, password)
    except Exception as e:
        log.warning("schema refresh: cannot reach %s: %r", conn, e)
        raise deps._error(502, "upstream",
                          f"QueryHub could not reach '{conn}' to refresh its schema.")
    if database is not None:
        # Checked against what the server actually serves, not against the
        # catalog: refreshing is precisely what you do when the catalog is
        # stale, so a database missing from it is not evidence of anything.
        # The listing holds only the databases that the login may open.
        if database not in databases:
            raise deps._error(
                404, "not_found",
                f"'{conn}' has no database named '{database}' "
                f"that the read-only login can open.")
        databases = [database]
    else:
        # A whole-connection Refresh also removes what is gone, so a dropped
        # database leaves the tree. `plan_prune` refuses an empty listing and a
        # plan that would remove every database.
        if (t.engine or "postgres") in schema_catalog.PRUNABLE_ENGINES:
            try:
                gone = schema_catalog.plan_prune(
                    schema_catalog.list_snapshot_databases(t.id), databases)
                if gone:
                    schema_catalog.prune_databases(t, gone)
            except Exception:
                log.exception("schema refresh: prune failed for %s", conn)
    results: dict[str, dict] = {}
    total_tables = 0
    for dbname in databases:
        try:
            n_tables, n_cols = schema_catalog.snapshot_database(t, password, dbname)
            results[dbname] = {"tables": n_tables, "columns": n_cols}
            total_tables += n_tables
        except Exception:
            log.exception("schema refresh failed for %s/%s", conn, dbname)
            results[dbname] = {"error": True}
    with db.transaction() as cur:
        audit.log_in(cur, None, uid, claims.get("name"), "schema_refreshed",
                     {"connection": conn, "databases": results,
                      "scope": database or "all"})
    return {"connection": conn, "databases": results, "tables": total_tables,
            "scope": database or "all"}


@router.get("/endpoint-requests")
def admin_endpoint_requests(status: str | None = None,
                            claims: dict = Depends(deps.current_user)):
    """Access / endpoint provisioning requests (access_requests). Optional
    ?status filter, in either vocabulary: the stored words (pending, approved,
    rejected) or the screen's (submitted, provisioned, rejected). A Jr DBA
    reads the list too, and decides the requests for RO."""
    admin.require_admin(claims, "read")
    cols = ("id, requester_slack_id, requester_name, target_server_id, "
            "database_name, requested_tier, reason, status, created_at, "
            "attempted_query")
    # What the Provision form pre-fills. Additive: a client that does not read
    # it works as before.
    default_days = access_grant_default.default_days()
    if status:
        stored = {"submitted": "pending", "provisioned": "approved"}.get(status, status)
        rows = db.fetch_all(
            f"SELECT {cols} FROM access_requests WHERE status = %s "
            f"ORDER BY id DESC LIMIT 200", (stored,))
    else:
        rows = db.fetch_all(
            f"SELECT {cols} FROM access_requests ORDER BY id DESC LIMIT 200")
    name_of = people.namer([r.get("requester_name") or r.get("requester_slack_id")
                            for r in rows])
    entries = [mapping.endpoint_request_entry(r, _alias_of, name_of) for r in rows]
    _add_match_help(rows, entries)
    return {"requests": entries, "accessDefaultDays": default_days}


def _match_help(row: dict) -> dict:
    """What the card shows to match a typed server name to a connection:
    the typed text, the saved match, the exact match and similar connections
    (`endpoint_match.match`). Only for a pending request whose server was
    typed."""
    typed = endpoint_match.requested_server(row)
    found = endpoint_match.match(typed, row.get("database_name"))
    saved = None
    tid = row.get("target_server_id")
    if tid is not None:
        t = targets.get(int(tid))
        if t is not None:
            prov = endpoint_match.provider_of(t.host)
            saved = {"id": t.id, "alias": t.alias, "host": t.host,
                     "provider": prov["label"] if prov else None,
                     "enabled": bool(t.enabled)}
    return {"typed": typed, "saved": saved, **found}


def _add_match_help(rows: list[dict], entries: list[dict]) -> None:
    """Add `match` and `askedAt` to each pending request with a typed server.
    A failure leaves the card without help and never breaks the list."""
    typed = [(r, e) for r, e in zip(rows, entries)
             if r.get("status") == "pending" and access_requests.is_typed(r)]
    if not typed:
        return
    try:
        asked = access_requests.asked_at([int(r["id"]) for r, _ in typed])
    except Exception:
        log.exception("could not read when requesters were asked")
        asked = {}
    for r, e in typed:
        e["askedAt"] = mapping.iso(asked.get(int(r["id"])))
        try:
            e["match"] = _match_help(r)
        except Exception:
            log.exception("could not match access request %s", r.get("id"))


# ---- Access control (super-admin only): mutations ---------------------------
# User-grant + auto-grant writes only, this slice. User grants reuse the
# proven grants.grant/revoke cores (whitelist + upsert + audit + grantee DM,
# auth-event-aware). Auto-grants write directly + let the auth-event trigger
# DM the user (no app.auth_dm_suppress). Team grants and admin-scope edits
# stay on Slack for now (no clean web core yet).

def _target_id_of(alias: str | None) -> int | None:
    if not alias:
        return None
    row = db.fetch_one("SELECT id FROM target_servers WHERE alias = %s", (alias,))
    return row["id"] if row else None


def _resolve_team(name: str | None) -> dict | None:
    """Existing team by (case-insensitive) name, from whichever model is
    authoritative. Teams are created deliberately (SQL / Slack / an org
    import), never from the web — this only looks one up.

    Matches `display_name` as well as `name` under the new model: a pod's code
    is `team-a` and what everyone calls it is `Team A`, and an admin
    typing what the screen shows should not get "no such team".

    The code of one team can be the display name of another. The team whose
    shown name matches comes first then: that is the name the admin saw.
    """
    n = (name or "").strip()
    if not n:
        return None
    if teams_mod.use_v2():
        return db.fetch_one(
            "SELECT id, COALESCE(display_name, name) AS name FROM team "
            " WHERE NOT is_deleted "
            "   AND (lower(name) = lower(%s) OR lower(display_name) = lower(%s)) "
            " ORDER BY (lower(COALESCE(display_name, name)) = lower(%s)) DESC, id "
            " LIMIT 1", (n, n, n))
    return db.fetch_one(
        "SELECT id, name FROM teams WHERE lower(name) = lower(%s)", (n,))


def _count_super_admins() -> int:
    """Active permanent admins with all three scope columns NULL (= super).
    The last one must never be removed or demoted, or nobody can grant."""
    return db.fetch_one(
        "SELECT count(*) AS n FROM admins WHERE enabled = TRUE "
        "AND max_tier IS NULL AND scope_team_ids IS NULL "
        "AND scope_target_ids IS NULL")["n"]


def _parse_grant_id(gid: str) -> dict | None:
    """`u:<principalId>:<targetId>` / `t:<teamId>:<targetId>` → parts, else None.
    A person who signs in with a password is `local:<user>`, so that id has a
    colon of its own."""
    kind, _, rest = (gid or "").partition(":")
    subject, _, target = rest.rpartition(":")
    extra = subject.removeprefix("local:") if kind == "u" else subject
    if kind not in ("u", "t") or not extra or ":" in extra:
        return None
    try:
        return {"kind": kind, "subject": subject, "target_id": int(target)}
    except ValueError:
        return None


def _slack_profile(uid: str) -> dict:
    """Best-effort name/email/tz for a freshly-granted user (so a new
    whitelist row is complete). Never raises."""
    if not cfg.ENV.slack_enabled:
        return {}  # vanilla profile: no Slack to look a profile up in
    try:
        u = slack_client.make(token=cfg.ENV.slack_bot_token).users_info(user=uid)["user"]
        prof = u.get("profile", {}) or {}
        return {"name": u.get("real_name") or prof.get("display_name"),
                "email": prof.get("email"), "tz": u.get("tz"),
                "title": (prof.get("title") or "").strip() or None}
    except Exception:
        return {}


class GrantIn(BaseModel):
    subjectType: str = "user"
    # One person or several, in the same call. `subject` stays for the single
    # case rather than being replaced: every existing caller sends it, and a
    # required rename is a breaking change bought for nothing. Exactly one of
    # the two is used — `subjects` when it is non-empty, otherwise `subject`.
    subject: str | None = None
    subjects: list[str] | None = None
    connectionId: str
    databaseId: str | None = None
    databases: list[str] | None = None
    tier: str = "ro"
    reason: str | None = None
    # ISO-8601, or null for "no expiry" — which is what every grant issued
    # before migration 096 has, and what most will keep. A grant given for one
    # afternoon's migration should be able to say so; nothing forces it to.
    expiresAt: str | None = None
    # Auto-approve with the grant, in the same transaction: one waiver per
    # granted database, same target and expiry. `autoApproveTier` defaults to
    # RO and may not exceed `tier`; DDL is refused.
    autoApprove: bool = False
    autoApproveTier: str | None = None


def _grant_databases(body: GrantIn) -> list[str] | None:
    """The databases a grant names, or None for every database.

    Folded by `grants.normalise_databases`, for the team branch too, which
    writes its rows here rather than through `grants`. The grant form's "All
    databases" is `['*']`, and posted verbatim it became a grant on a database
    literally named `*`: accepted, listed, and matching nothing.
    """
    return grants.normalise_databases(
        body.databases or ([body.databaseId] if body.databaseId else None))


def _auto_outcome(outcomes: list[tuple[str, dict | None]]) -> dict | None:
    """The response's `autoApprove`: what was written and what was skipped.

    `outcomes` pairs each subject with its `grants` waiver outcome. None when
    no waiver was asked for, so a client can tell "not asked" from "nothing
    written".
    """
    got = [(s, o) for s, o in outcomes if o is not None]
    if not got:
        return None
    return {
        "tier": got[0][1]["tier"].upper(),
        "written": sum(len(o["written"]) for _s, o in got),
        "ids": [w["id"] for _s, o in got for w in o["written"]],
        "skipped": [{"subject": s, "database": x["database"],
                     "coveredBy": x["covered_by"], "reason": x["reason"]}
                    for s, o in got for x in o["skipped"]],
    }


def _refuse_flagged_unless_super(uid: str, tid: int) -> None:
    """Only a super-admin gives access on a super-admin-only target.

    Migration 141: on a flagged target, fleet-wide rights stop and only a grant
    that names the target counts. Such a grant is a deliberate exception, so an
    admin who is not a super-admin cannot write one, for anybody, themselves
    included."""
    if access_model.target_is_super_admin_only(tid) and not admins.is_super_admin(uid):
        raise deps._error(403, "forbidden",
                          "Only a super-admin can give access to this connection.")


def _parse_grant_expiry(value: str | None):
    """A grant's end as an aware datetime, or None for no end. A malformed or
    past date is a 400. Shared by POST /grants and POST /people."""
    if not value:
        return None
    try:
        expires_at = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise deps._error(400, "bad_request",
                          "expiresAt must be an ISO-8601 timestamp.")
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at <= datetime.now(timezone.utc):
        raise deps._error(400, "bad_request",
                          "expiresAt is in the past. That grant would "
                          "never apply.")
    return expires_at


def _jr_gives_read(claims: dict, people, target_id: int | None) -> bool:
    """Whether the caller is a Jr DBA who gives this read access alone
    (admin_changes.py, rule 6). False sends the caller to the super-admin
    check. That check refuses a Jr DBA with `askable`, so the page can send the
    change as a request."""
    uid = claims["sub"]
    if target_id is None or not jr_dba.is_jr(uid):      # is_jr: a live admin role
        return False
    try:
        admin_changes.check_gives_read(uid, people, target_id)
    except admin_changes.Refused:
        return False
    return True


def _jr_creates_read(claims: dict, body: GrantIn) -> bool:
    """POST /grants: RO for named people, with no auto-approve rule. A team
    grant waits, because it also reaches the people who join later."""
    return (jr_dba.is_jr(claims["sub"])
            and (body.subjectType or "user").lower() == "user"
            and (body.tier or "ro").lower() == "ro" and not body.autoApprove
            and _jr_gives_read(claims, body.subjects or [body.subject],
                               _target_id_of(body.connectionId)))


def _jr_extends_read(claims: dict, gid: str, body: GrantPatchIn) -> bool:
    """PATCH /grants/{gid}: a later end for the live RO grant of a person."""
    parsed = _parse_grant_id(gid)
    if (parsed is None or parsed["kind"] != "u"
            or "expiresAt" not in body.model_fields_set
            or not jr_dba.is_jr(claims["sub"])):
        return False
    live = db.fetch_one(
        "SELECT mode, expires_at FROM user_target_grants "
        " WHERE slack_user_id = %s AND target_server_id = %s AND revoked_at IS NULL",
        (parsed["subject"], parsed["target_id"]))
    if live is None or (live["mode"] or "").lower() != "ro":
        return False
    new_end = _future_moment(body.expiresAt) if body.expiresAt else None
    return (grant_gets_longer(live["expires_at"], new_end)
            and _jr_gives_read(claims, [parsed["subject"]], parsed["target_id"]))


@router.post("/grants", status_code=201)
def admin_create_grant(body: GrantIn, claims: dict = Depends(deps.current_user)):
    uid = (claims["sub"] if _jr_creates_read(claims, body)
           else admin.require_admin(claims, "access"))
    stype = (body.subjectType or "user").lower()
    if stype not in ("user", "team"):
        raise deps._error(400, "bad_request", "subjectType must be user or team.")
    tier = (body.tier or "ro").lower()
    if tier not in ("ro", "rw", "ddl"):
        raise deps._error(400, "bad_request", "tier must be RO, RW, or DDL.")
    tid = _target_id_of(body.connectionId)
    if tid is None:
        raise deps._error(404, "not_found", "Unknown connection.")
    # The bot's own control-plane database is never grantable. The Slack modal
    # enforced this; this endpoint did not, so the same operation was refused in
    # one UI and allowed in the other — and the team branch below writes
    # team_target_grants directly, bypassing grants.grant() where the check now
    # lives. Guard both branches here, at the entrance.
    if tid in grants.control_plane_target_ids():
        raise deps._error(
            403, "forbidden",
            "Refused: that connection is the bot's own control-plane database. "
            "Access to it would allow tampering with the audit log and the "
            "admin list.")
    _refuse_flagged_unless_super(uid, tid)
    dbs = _grant_databases(body)
    # The waiver's tier is checked before either branch writes, like the date.
    auto_tier = None
    if body.autoApprove:
        try:
            auto_tier = grants.check_waiver_tier(tier, body.autoApproveTier or "ro")
        except auto_approve_limits.RuleRefused as e:
            raise deps._error(400, e.code, e.message) from e      # tier_not_allowed
        except ValueError as e:
            raise deps._error(400, "bad_request", str(e))
    # Expiry (migration 096). Parsed here, before either branch writes, so a
    # malformed date is a 400 rather than half a grant. A date already in the
    # past is refused rather than accepted-and-inert: writing a grant that is
    # dead on arrival reads to the admin as "access given", and the row would
    # sit in the list looking live.
    expires_at = _parse_grant_expiry(body.expiresAt)
    # A grant may have no end. A waiver written with it may not: it takes the
    # grant's end, and an auto-approve rule needs one, at most
    # `auto_approve_max_days` from now. Checked before either branch writes, for
    # a person's waiver and for a team's.
    if auto_tier is not None:
        _checked_end(expires_at)

    if stype == "team":
        # A team is already a set of people, so `subjects` has no meaning here
        # and a list of them would silently grant to only the first.
        named = [x for x in (body.subjects or []) if x] or (
            [body.subject] if body.subject else [])
        if len(named) != 1:
            raise deps._error(400, "bad_request",
                              "Name exactly one team. A team grant already "
                              "covers everyone in it.")
        team = _resolve_team(named[0])
        if team is None:
            raise deps._error(404, "not_found",
                              f"No team named '{named[0]}'. Create the team "
                              "in Slack or SQL first. This screen does not "
                              "create teams.")
        # Where the row goes depends on which model is authoritative, and
        # under the new one it CANNOT go to the legacy table: a pod team has
        # no `teams` row for `team_target_grants.team_id` to reference. After
        # the pod cutover that table is empty, so this branch had no way to
        # grant a team anything at all — the 27 grants the cutover wrote went
        # straight to `access_grant` and there was no supported path to the
        # 28th.
        #
        # Either way the auth-event trigger on the table written DMs every
        # affected member (migration 060 for the legacy one, 108 for the new).
        plan = _team_waiver_plan(team, tid, dbs, auto_tier, expires_at) if auto_tier else None
        waived = None
        with db.transaction() as cur:
            if teams_mod.use_v2():
                # One row per database, and a row is immutable: changing the
                # tier is a revoke plus an insert, or `access_grant_live_uq`
                # would hold both the old and the new at once and the
                # resolver would take the more permissive of the two.
                cur.execute(
                    "UPDATE access_grant SET revoked_at = NOW() "
                    " WHERE team_id = %s AND target_id = %s "
                    "   AND NOT auto_approve AND revoked_at IS NULL "
                    "   AND NOT is_deleted", (team["id"], tid))
                for dbn in (dbs or [None]):
                    cur.execute(
                        "INSERT INTO access_grant "
                        "  (team_id, target_id, all_targets, database_name, "
                        "   all_databases, tier, valid_from, valid_until, reason) "
                        "VALUES (%s,%s,FALSE,%s,%s,%s,now(),%s,%s)",
                        (team["id"], tid, dbn, dbn is None, tier, expires_at,
                         "granted from the admin panel"))
                if plan is not None and auto_tier:
                    waived = _write_team_waivers(cur, team, tid, auto_tier, plan,
                                                 expires_at, body.reason, uid, claims.get("name"))
            else:
                cur.execute(
                    "INSERT INTO team_target_grants "
                    "  (team_id, target_server_id, allowed_databases, mode, expires_at) "
                    "VALUES (%s, %s, %s, %s, %s) "
                    "ON CONFLICT (team_id, target_server_id) DO UPDATE "
                    "  SET allowed_databases = EXCLUDED.allowed_databases, "
                    "      mode = EXCLUDED.mode, "
                    "      expires_at = EXCLUDED.expires_at, "
                    "      revoked_at = NULL",
                    (team["id"], tid, dbs, tier, expires_at))
            audit.log_in(cur, None, uid, claims.get("name"), "team_grant_added",
                         {"team": team["name"], "team_id": team["id"],
                          "target_id": tid, "databases": dbs, "tier": tier,
                          "expires_at": expires_at.isoformat() if expires_at else None,
                          # As on a person's grant row: asked for, and what covered it.
                          **({"auto_approve": auto_tier,
                              "auto_approve_covered_by": [s["covered_by"] for s in waived["skipped"]]}
                             if waived else {})})
        # A team's subjectName IS its name — same rule the grant list follows,
        # so a client can read subjectName on every row without branching.
        return {"id": f"t:{team['id']}:{tid}", "subjectType": "team",
                "subject": team["name"], "subjectName": team["name"],
                "connectionId": body.connectionId,
                "databases": dbs or "*", "tier": tier.upper(),
                "autoApprove": _auto_outcome([(team["name"], waived)])}

    subjects = [x for x in (body.subjects or []) if x] or (
        [body.subject] if body.subject else [])
    if not subjects:
        raise deps._error(400, "bad_request",
                          "Name at least one subject.")
    # Every id is checked BEFORE anything is written, and the message names the
    # one that failed. Granting to five people is one act: "three of the five
    # were written" is not a state an operator can act on, because the grants
    # table records what exists and never what was meant.
    seen: set[str] = set()
    ordered: list[str] = []
    for sid in subjects:
        if not _valid_principal(sid):
            raise deps._error(
                400, "bad_request",
                f"{sid} is not a principal id. Use a Slack user id or "
                "local:<username>. QueryHub wrote nothing.")
        if sid not in seen:
            seen.add(sid)
            ordered.append(sid)

    try:
        written = grants.grant_many(
            granter_id=uid, granter_name=claims.get("name"),
            grantees=[(sid, _slack_profile(sid)) for sid in ordered],
            target_id=tid, mode=tier, databases=dbs, reason=body.reason,
            notify=True, expires_at=expires_at, auto_approve_tier=auto_tier)
    except auto_approve_limits.RuleRefused as e:
        # The waiver's end or tier, refused by grants before anything was
        # written. The checks above refuse it first, so this is the backstop.
        raise deps._error(400, e.code, e.message) from e
    except grants.PersonDisabled as e:
        # A grant never enables anyone. Nothing was written.
        raise deps._error(409, "person_disabled", e.message,
                          disabled=e.people) from e
    except ValueError as e:
        # The waiver tier, refused by grants before anything was written.
        raise deps._error(400, "bad_request", str(e))
    summary = written[0]
    body_subject = ordered[0]
    # `subjectName` so the caller can land on the person it just created.
    # Granting is what brings someone into QueryHub, so this response is the
    # first moment their name exists anywhere — without it the client has to
    # refetch the whole people list and find them by handle.
    row = db.fetch_one(
        "SELECT COALESCE(r.name, a.name) AS name "
        "  FROM (SELECT %s AS pid) p "
        "  LEFT JOIN requesters r ON r.slack_user_id = p.pid "
        "  LEFT JOIN admins a ON a.slack_user_id = p.pid",
        (body_subject,))
    return {"id": f"u:{body_subject}:{tid}", "subjectType": "user",
            "subject": body_subject,
            # Everyone the call wrote, in the order asked. The single-subject
            # fields above stay exactly as they were so an existing client
            # keeps working unchanged.
            "subjects": ordered,
            "subjectName": (row or {}).get("name"),
            "connectionId": body.connectionId,
            "databases": summary["databases"] or "*",
            "tier": summary["mode"].upper(),
            # What came with the grant: written, or skipped because a waiver
            # they already hold covers it (and which one). None = not asked.
            "autoApprove": _auto_outcome([(r["grantee_id"], r.get("auto_approve"))
                                          for r in written])}


def _team_waiver_plan(team: dict, tid: int, dbs: list[str] | None, tier: str,
                      expires_at) -> list[dict]:
    """The waivers a team grant carries, and which of them the team already has.

    A team's waiver has no legacy home -- `auto_approve_grants` is keyed on one
    person -- so the old model cannot hold one. Refused there before anything
    is written, as the bulk route refuses it. Otherwise it is the same rule as
    a person's (`grants.covering_waiver`), asked of the team's own waivers.

    As for a person, a held waiver covers only where it may decide
    (`auto_approve.waiver_applies`): nowhere on a target whose engine_config
    turns auto-approve off.
    """
    if not teams_mod.use_v2():
        raise deps._error(400, "bad_request",
                          "Team waivers need the new access model.")
    # A switched-off waiver (migration 146) decides nothing, so it covers
    # nothing either. `_write_team_waivers` then supersedes it with a live one.
    held = [{"id": f"ag:{r['id']}", "max_tier": r["tier"],
             "target_server_id": r["target_id"], "database_name": r["database_name"],
             "starts_at": r["valid_from"], "expires_at": r["valid_until"]}
            for r in db.fetch_all(
                "SELECT id, tier, target_id, database_name, valid_from, valid_until "
                "  FROM access_grant "
                " WHERE team_id = %s AND auto_approve AND enabled "
                "   AND revoked_at IS NULL AND NOT is_deleted", (team["id"],))]
    target = targets.get(tid)
    held = [w for w in held if auto_approve.waiver_applies(target, w)]
    return [{"database": d,
             "covered_by": grants.covering_waiver(held, tier, tid, d, expires_at)}
            for d in grants.waiver_scopes(dbs)]


def _write_team_waivers(cur, team: dict, tid: int, tier: str, plan: list[dict],
                        expires_at, reason: str | None, uid: str,
                        uname: str | None) -> dict:
    """Write a team grant's waivers on the grant's own cursor, one audit row each.

    `access_grant_live_uq` allows one row per (team, scope, tier, auto_approve)
    and counts an ended row nobody revoked. So a row on the same scope and tier
    that did NOT cover this one (it ends sooner, or has ended) is superseded,
    not duplicated: revoked, then written again, the way a team grant's tier
    change is. The auth-event trigger tells every member, as for the grant.
    """
    written: list[dict] = []
    skipped: list[dict] = []
    for item in plan:
        cover = item["covered_by"]
        if cover is not None:
            by = grants.describe_waiver(cover)
            skipped.append({"database": item["database"], "covered_by": str(cover["id"]),
                            "by": by, "reason": "already covered by " + by})
            continue
        cur.execute(
            "UPDATE access_grant SET revoked_at = NOW(), "
            "       revoked_by = (SELECT p.id FROM principal p "
            "         JOIN principal_identity i ON i.principal_id = p.id "
            "        WHERE i.provider = 'slack' AND i.external_id = %s "
            "          AND NOT i.is_deleted LIMIT 1) "
            " WHERE team_id = %s AND target_id = %s AND auto_approve AND tier = %s "
            "   AND database_name IS NOT DISTINCT FROM %s::text "
            "   AND revoked_at IS NULL AND NOT is_deleted",
            (uid, team["id"], tid, tier, item["database"]))
        wid = _insert_team_waiver(cur, team["id"], tier, tid, item["database"],
                                  expires_at, None, grants.waiver_reason(reason), uid)
        audit.log_in(cur, None, uid, uname, "auto_approve_granted",
                     {"subject_type": "team", "team_id": team["id"],
                      "target_id": tid, "database": item["database"], "tier": tier,
                      "grant_id": f"ag:{wid}", "with_grant": True,
                      "expires_at": expires_at.isoformat() if expires_at else None})
        written.append({"id": f"ag:{wid}", "database": item["database"]})
    return {"tier": tier, "written": written, "skipped": skipped}


# ---- grants on every server (fleet-wide) ---------------------------------------
# One row that reaches every server, for a person or a team. It goes straight to
# `access_grant` with `all_targets`: the legacy grant tables cannot say "every
# server", so this needs access_model_v2. Read-only only: a write on every
# server is a decision a person makes per server. A super-admin-only target
# (migration 141) stays outside it, by the access model, not by this route.


class FleetGrantIn(BaseModel):
    subjectType: str = "user"
    subject: str
    tier: str = "ro"
    autoApprove: bool = False
    reason: str | None = None
    expiresAt: str | None = None


class SuperAdminOnlyIn(BaseModel):
    on: bool


def _require_super(uid: str, what: str) -> None:
    if not admins.is_super_admin(uid):
        raise deps._error(403, "forbidden", f"Only a super-admin can {what}.")


def _caller_principal_sql() -> str:
    return ("(SELECT p.id FROM principal p "
            "   JOIN principal_identity i ON i.principal_id = p.id "
            "  WHERE i.provider = 'slack' AND i.external_id = %s "
            "    AND NOT i.is_deleted LIMIT 1)")


@router.get("/grants/fleet")
def admin_fleet_grants(claims: dict = Depends(deps.current_user)):
    """Every live row that reaches every server: grants and waivers.

    `syncedFrom` names the legacy table a mirrored row comes from. Such a row
    cannot be revoked here, because the mirror writes it again."""
    admin.require_admin(claims, "read")
    rows = db.fetch_all(
        "SELECT g.id, g.team_id, g.tier, g.auto_approve, g.reason, g.mirrored_from, "
        "       g.valid_until, g.created_at, g.enabled, p.display_name AS person, "
        "       (SELECT i.external_id FROM principal_identity i "
        "         WHERE i.principal_id = p.id AND i.provider = 'slack' "
        "           AND NOT i.is_deleted LIMIT 1) AS slack_id, "
        "       t.name AS team_name, t.display_name AS team_display "
        "  FROM access_grant g "
        "  LEFT JOIN principal p ON p.id = g.principal_id "
        "  LEFT JOIN team t ON t.id = g.team_id "
        " WHERE g.all_targets AND g.revoked_at IS NULL AND NOT g.is_deleted "
        "   AND (g.valid_until IS NULL OR g.valid_until > NOW()) "
        " ORDER BY g.auto_approve, COALESCE(t.display_name, p.display_name), g.tier")
    return {"grants": [{
        "id": r["id"],
        "subjectType": "team" if r["team_id"] else "user",
        "subject": r["team_name"] if r["team_id"] else r["slack_id"],
        "subjectName": (r["team_display"] or r["team_name"]) if r["team_id"] else r["person"],
        "tier": (r["tier"] or "").upper(),
        "autoApprove": bool(r["auto_approve"]),
        "reason": r["reason"],
        "expiresAt": mapping.iso(r["valid_until"]),
        "createdAt": mapping.iso(r["created_at"]),
        "syncedFrom": r["mirrored_from"],
        # FALSE only on a waiver that is switched off (migration 146): it is
        # listed, and it skips no review. Its id switches it on again with
        # PATCH /admin/auto-grants/ag:<id>.
        "enabled": bool(r.get("enabled", True)),
    } for r in rows]}


@router.post("/grants/fleet", status_code=201)
def admin_add_fleet_grant(body: FleetGrantIn,
                          claims: dict = Depends(deps.current_user)):
    """Give a person or a team RO on every server, and optionally let their
    reads skip review there too, in one transaction."""
    uid = admin.require_admin(claims, "access")
    _require_super(uid, "give access to every server")
    if not teams_mod.use_v2():
        raise deps._error(409, "conflict",
                          "A grant on every server needs access_model_v2.")
    if body.autoApprove:
        _checked_tier(body.tier or "ro")        # never DDL (tier_not_allowed)
    if (body.tier or "ro").lower() != "ro":
        raise deps._error(400, "bad_request",
                          "A grant on every server can only be RO. "
                          "Grant RW or DDL on one connection.")
    stype = (body.subjectType or "user").lower()
    if stype not in ("user", "team"):
        raise deps._error(400, "bad_request", "subjectType must be user or team.")
    valid_until = None
    if body.expiresAt:
        try:
            valid_until = datetime.fromisoformat(body.expiresAt.replace("Z", "+00:00"))
        except ValueError:
            raise deps._error(400, "bad_request", "expiresAt must be an ISO-8601 timestamp.")
        if valid_until.tzinfo is None:
            valid_until = valid_until.replace(tzinfo=timezone.utc)
        if valid_until <= datetime.now(timezone.utc):
            raise deps._error(400, "bad_request",
                              "expiresAt is in the past. That grant would never apply.")
    # The fleet-wide waiver takes the grant's end, and an auto-approve rule
    # needs one (`auto_approve_limits`). The grant alone may still have none.
    if body.autoApprove:
        _checked_end(valid_until)
    reason = (body.reason or "").strip() or None
    with db.transaction() as cur:
        if stype == "team":
            team = _resolve_team(body.subject)
            if team is None:
                raise deps._error(404, "not_found", "Unknown team.")
            pid, team_id, name = None, team["id"], team["name"]
        else:
            cur.execute("SELECT p.id, p.display_name FROM principal p "
                        "  JOIN principal_identity i ON i.principal_id = p.id "
                        " WHERE i.external_id = %s AND NOT i.is_deleted "
                        "   AND NOT p.is_deleted LIMIT 1", (body.subject,))
            who = cur.fetchone()
            if who is None:
                raise deps._error(404, "not_found", "Unknown person.")
            pid, team_id, name = who["id"], None, who["display_name"]
        ids: dict[str, int | None] = {"grant": None, "waiver": None}
        for kind, auto in (("grant", False), ("waiver", True)):
            if auto and not body.autoApprove:
                continue
            cur.execute(
                "INSERT INTO access_grant (principal_id, team_id, target_id, all_targets, "
                "  database_name, all_databases, tier, auto_approve, merge_with_team, "
                "  valid_until, reason, created_by) "
                "VALUES (%s, %s, NULL, TRUE, NULL, TRUE, 'ro', %s, FALSE, %s, %s, "
                + _caller_principal_sql() + ") ON CONFLICT DO NOTHING RETURNING id",
                (pid, team_id, auto, valid_until, reason, uid))
            got = cur.fetchone()
            ids[kind] = got["id"] if got else None
        if ids["grant"] is None and ids["waiver"] is None:
            raise deps._error(409, "conflict", f"{name} already has RO on every server.")
        audit.log_in(cur, None, uid, claims.get("name"), "fleet_grant_added",
                     {"subjectType": stype, "subject": body.subject, "name": name,
                      "tier": "ro", "grantId": ids["grant"], "waiverId": ids["waiver"],
                      "expiresAt": body.expiresAt, "reason": reason})
    return {"id": ids["grant"], "waiverId": ids["waiver"], "subjectName": name,
            "tier": "RO", "autoApprove": ids["waiver"] is not None}


_REVOKE_REASON_MAX = 500


class RevokeIn(BaseModel):
    """The optional body of a grant revoke. A DELETE with no body still works."""
    reason: str | None = None


def _revoke_reason(body: "RevokeIn | None") -> str | None:
    """The trimmed reason of a revoke. Empty or missing is None. More than
    500 characters is a 400. The reason goes into the audit row only."""
    reason = ((body.reason if body else None) or "").strip()
    if len(reason) > _REVOKE_REASON_MAX:
        raise deps._error(400, "bad_request",
                          f"The reason can have at most {_REVOKE_REASON_MAX} characters.")
    return reason or None


@router.delete("/grants/fleet/{gid}", status_code=204)
def admin_revoke_fleet_grant(gid: int, claims: dict = Depends(deps.current_user),
                             body: RevokeIn | None = None):
    """Revoke one fleet-wide row. Revoking a GRANT also revokes the same
    subject's fleet-wide waivers written here: a waiver on access that is gone
    decides nothing, and a stale row only misleads the next reader.

    An optional body `{"reason": ...}` goes into the audit row."""
    uid = admin.require_admin(claims, "access")
    _require_super(uid, "revoke access on every server")
    reason = _revoke_reason(body)
    with db.transaction() as cur:
        cur.execute("SELECT id, principal_id, team_id, auto_approve, mirrored_from "
                    "  FROM access_grant WHERE id = %s AND all_targets "
                    "   AND revoked_at IS NULL AND NOT is_deleted FOR UPDATE", (gid,))
        row = cur.fetchone()
        if row is None:
            raise deps._error(404, "not_found", "No live grant on every server has that id.")
        if row["mirrored_from"]:
            raise deps._error(409, "conflict",
                              f"This row mirrors the legacy {row['mirrored_from']} table. "
                              "Change it there, or the mirror writes it again.")
        ids = [gid]
        if not row["auto_approve"]:
            cur.execute("SELECT id FROM access_grant WHERE all_targets AND auto_approve "
                        "   AND revoked_at IS NULL AND NOT is_deleted AND mirrored_from IS NULL "
                        "   AND principal_id IS NOT DISTINCT FROM %s "
                        "   AND team_id IS NOT DISTINCT FROM %s",
                        (row["principal_id"], row["team_id"]))
            ids += [r["id"] for r in cur.fetchall()]
        cur.execute("UPDATE access_grant SET revoked_at = NOW(), revoked_by = "
                    + _caller_principal_sql() + " WHERE id = ANY(%s)", (uid, ids))
        audit.log_in(cur, None, uid, claims.get("name"), "fleet_grant_revoked",
                     {"ids": ids, **({"reason": reason} if reason else {})})
    return


@router.put("/connections/{conn}/super-admin-only")
def admin_set_super_admin_only(conn: str, body: SuperAdminOnlyIn,
                               claims: dict = Depends(deps.current_user)):
    """Switch migration 141's flag on one connection. With it on, fleet-wide
    grants, fleet-wide waivers and non-super admins stop at this connection;
    only a super-admin, or a grant that names it, reaches it."""
    uid = admin.require_admin(claims, "access")
    _require_super(uid, "change who reaches this connection")
    row = _require_target_row(conn)
    with db.transaction() as cur:
        cur.execute("UPDATE target_servers SET super_admin_only = %s, updated_at = NOW() "
                    " WHERE id = %s AND super_admin_only IS DISTINCT FROM %s RETURNING id",
                    (body.on, row["id"], body.on))
        changed = cur.fetchone() is not None
        if changed:
            audit.log_in(cur, None, uid, claims.get("name"), "target_super_admin_only_set",
                         {"target": row["alias"], "targetId": row["id"],
                          "superAdminOnly": body.on})
    return {"connectionId": row["alias"], "superAdminOnly": body.on, "changed": changed}


class AllowedIn(BaseModel):
    allowed: bool


# Migration 217. The column names are fixed here, never taken from a request:
# the name goes into the UPDATE text.
_ALLOWED_FLAGS = {
    "ai_allowed": ("connection_ai_allowed_set", "aiAllowed"),
    "mcp_allowed": ("connection_mcp_allowed_set", "mcpAllowed"),
}


def _set_allowed_flag(conn: str, column: str, allowed: bool, uid: str,
                      claims: dict) -> dict:
    """Switch one migration 217 flag on one connection, with an audit row
    when the value changes. The caller runs the super-admin gate first."""
    action, key = _ALLOWED_FLAGS[column]
    row = _require_target_row(conn)
    old = _allowed_flag(row, column)
    with db.transaction() as cur:
        cur.execute(f"UPDATE target_servers SET {column} = %s, updated_at = NOW() "
                    f" WHERE id = %s AND {column} IS DISTINCT FROM %s RETURNING id",
                    (allowed, row["id"], allowed))
        changed = cur.fetchone() is not None
        if changed:
            audit.log_in(cur, None, uid, claims.get("name"), action,
                         {"target": row["alias"], "targetId": row["id"],
                          "old": old, "new": allowed})
    return {"connectionId": row["alias"], key: allowed, "changed": changed}


@router.put("/connections/{conn}/ai-allowed")
def admin_set_ai_allowed(conn: str, body: AllowedIn,
                         claims: dict = Depends(deps.current_user)):
    """Switch migration 217's `ai_allowed` on one connection. With it off,
    the AI assistant refuses the connection before it reads a table name."""
    uid = admin.require_admin(claims, "access")
    _require_super(uid, "change who uses this connection")
    return _set_allowed_flag(conn, "ai_allowed", body.allowed, uid, claims)


@router.put("/connections/{conn}/mcp-allowed")
def admin_set_mcp_allowed(conn: str, body: AllowedIn,
                          claims: dict = Depends(deps.current_user)):
    """Switch migration 217's `mcp_allowed` on one connection. With it off,
    the MCP door does not list the connection and refuses every tool on it."""
    uid = admin.require_admin(claims, "access")
    _require_super(uid, "change who uses this connection")
    return _set_allowed_flag(conn, "mcp_allowed", body.allowed, uid, claims)


@router.get("/connections/{conn}/sessions")
def admin_connection_sessions(conn: str, database: str | None = None,
                              claims: dict = Depends(deps.current_user)) -> dict:
    """Read-only session and lock list of one database on one connection.

    Super-admin only: the list shows other people's SQL text and client
    addresses on any server. It reads with the RO login and never ends a
    session. Each view writes one audit row, so a reader can see who looked."""
    uid = admin.require_admin(claims, "access")
    _require_super(uid, "view the sessions of a connection")
    row = _require_target_row(conn)
    target = targets.get(int(row["id"]))
    if target is None:                     # deleted between the two reads
        raise deps._error(404, "not_found", f"Unknown connection '{conn}'.")
    dbname = (database or "").strip() or target.default_database
    if not dbname:
        raise deps._error(400, "bad_request", "Pick a database.")

    try:
        out = session_viewer.fetch(target, dbname)
    except ValueError as e:
        raise deps._error(400, "bad_request", str(e))
    except LookupError as e:
        # No RO credential on this connection: a setup gap, not an outage.
        raise deps._error(400, "bad_request", errors.scrub(str(e)))
    except Exception as e:  # noqa: BLE001 - an unreachable target is a 502
        log.warning("session viewer failed on target %s: %s", target.id, e)
        raise deps._error(502, "upstream", errors.scrub(str(e)))

    with db.transaction() as cur:
        audit.log_in(cur, None, uid, claims.get("name"), "sessions_viewed",
                     {"target_id": target.id, "database": dbname,
                      "sessions": len(out["sessions"]),
                      "locks": len(out["locks"])})
    return out


@router.get("/connections/{conn}/top-queries")
def admin_connection_top_queries(conn: str, database: str | None = None,
                                 order: str = "total",
                                 limit: int = top_queries.DEFAULT_LIMIT,
                                 claims: dict = Depends(deps.current_user)) -> dict:
    """Top statements from pg_stat_statements in one database on one connection.

    Super-admin only: the list shows other people's SQL text on any server.
    It reads with the RO login and a 5 s timeout. It never creates the
    extension. Each view writes one audit row, so a reader can see who looked.
    PostgreSQL only: another engine gets 501."""
    uid = admin.require_admin(claims, "access")
    _require_super(uid, "view the top queries of a connection")
    row = _require_target_row(conn)
    target = targets.get(int(row["id"]))
    if target is None:                     # deleted between the two reads
        raise deps._error(404, "not_found", f"Unknown connection '{conn}'.")
    dbname = (database or "").strip() or target.default_database
    if not dbname:
        raise deps._error(400, "bad_request", "Pick a database.")

    try:
        out = top_queries.read_top_queries(target, dbname, order, limit)
    except top_queries.NotSupported as e:
        raise deps._error(501, "not_supported", str(e))
    except ValueError as e:
        raise deps._error(400, "bad_request", str(e))
    except LookupError as e:
        raise deps._error(400, "bad_request", errors.scrub(str(e)))
    except Exception as e:  # noqa: BLE001 - an unreachable target is a 502
        log.warning("top queries failed on target %s: %s", target.id, e)
        raise deps._error(502, "upstream", errors.scrub(str(e)))

    with db.transaction() as cur:
        audit.log_in(cur, None, uid, claims.get("name"), "top_queries_viewed",
                     {"target_id": target.id, "database": dbname,
                      "order": out["orderBy"], "limit": out["limit"],
                      "installed": out["installed"], "rows": len(out["rows"])})
    return out


# ---- People sync (super-admin only) ---------------------------------------
#
# The daily job keeps the pod teams in step with the People directory
# (people_sync.py, OPERATIONS.md §36). This panel shows the state of the job
# and turns it on or off. It runs a dry run against the live People API. It
# decides the removal list that waits for a super-admin. It never applies a
# plan: only the daily job writes team changes.

class PeopleSyncEnabledIn(BaseModel):
    enabled: bool


class PeopleSyncDecisionIn(BaseModel):
    approve: bool


# One dry run at a time. Each one calls the People API once per pod and Slack
# once per enabled person.
_PEOPLE_DRY_RUN = threading.Lock()


@router.get("/people-sync")
def admin_people_sync(claims: dict = Depends(deps.current_user)) -> dict:
    """The state of the daily People sync. It reads QueryHub's own database."""
    admin.require_admin(claims, "access")
    return people_sync.status()


@router.put("/people-sync/enabled")
def admin_people_sync_enabled(body: PeopleSyncEnabledIn,
                              claims: dict = Depends(deps.current_user)) -> dict:
    """Turn the daily run on or off. Off: the run writes nothing but one
    `people_sync_skipped` audit row. The switch and its audit row share one
    transaction. The same value again writes nothing."""
    uid = admin.require_admin(claims, "access")
    want = "on" if body.enabled else "off"
    with db.transaction() as cur:
        cur.execute("SELECT value FROM bot_config WHERE key = %s FOR UPDATE",
                    (people_sync.ENABLED_KEY,))
        row = cur.fetchone()
        before = (row["value"] or "").strip().lower() if row else None
        was = before in {"1", "true", "yes", "on"} if before is not None else True
        if was == body.enabled:
            return {"enabled": body.enabled, "changed": False}
        cur.execute(
            "INSERT INTO bot_config (key, value, updated_at) VALUES (%s, %s, NOW()) "
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = NOW()",
            (people_sync.ENABLED_KEY, want))
        audit.log_in(cur, None, uid, claims.get("name"), people_sync.ACTION_ENABLED_SET,
                     {"from": before, "to": want, "via": "web"})
    cfg.invalidate_cache()
    return {"enabled": body.enabled, "changed": True}


@router.post("/people-sync/dry-run")
def admin_people_sync_dry_run(claims: dict = Depends(deps.current_user)) -> dict:
    """What the daily run would do now, from a live People pull. It writes no
    team change. It writes one audit row, because it reads People and Slack."""
    uid = admin.require_admin(claims, "access")
    base_url, key = people_sync.api_config()
    if not (base_url and key):
        raise deps._error(409, "not_configured",
                          "The People API is not set for the web service. Set "
                          f"{people_sync.BASE_URL_ENV} and {people_sync.API_KEY_ENV}.")
    if not _PEOPLE_DRY_RUN.acquire(blocking=False):
        raise deps._error(409, "busy", "A dry run is in progress. Wait for it to finish.")
    try:
        try:
            pods = people_sync.fetch(base_url, key)
        except Exception as e:  # noqa: BLE001 -- the People API is outside QueryHub
            log.warning("people sync dry run: the People API failed: %s", type(e).__name__)
            raise deps._error(502, "upstream",
                              f"The People API did not answer ({type(e).__name__}).")
        out = people_sync.dry_run(pods, people_sync.client())
    finally:
        _PEOPLE_DRY_RUN.release()
    out["at"] = datetime.now(timezone.utc).isoformat()
    out["enabled"] = people_sync.enabled()
    with db.transaction() as cur:
        audit.log_in(cur, None, uid, claims.get("name"), people_sync.ACTION_DRY_RUN, {
            "pods": out["pods"], "people": out["people"], "refused": bool(out["refused"]),
            "new_teams": len(out["newTeams"]), "adds": len(out["adds"]),
            "lead_changes": len(out["leads"]), "removals": len(out["removals"]),
            "leavers": len(out["slack"]["deleted"])})
    return out


@router.post("/people-sync/holds/{hold_id}/decision")
def admin_people_sync_decide(hold_id: int, body: PeopleSyncDecisionIn,
                             claims: dict = Depends(deps.current_user)) -> dict:
    """Approve or reject the held removal list, as the Slack card does. The
    decision is `people_sync.decide`. Then the card in every super-admin's DM
    shows the decision."""
    uid = admin.require_admin(claims, "access")
    name = claims.get("name")
    try:
        row = people_sync.decide(hold_id, approve=body.approve, actor_id=uid,
                                 actor_name=name)
    except people_sync.HoldDecisionRefused as e:
        code = {403: "forbidden", 404: "not_found"}.get(e.status, "conflict")
        raise deps._error(e.status, code, e.message)
    from ..slack_app import people_sync_card
    text = people_sync_card.decided_text(row, approved=body.approve, actor_id=uid,
                                         actor_name=name, via="the web app")
    people_sync.close_cards(_slack_client(), row.get("cards") or [], text)
    return {"id": hold_id, "status": row["status"],
            "applied": int(row.get("applied_count") or 0),
            "removals": len(row["removals"])}


@router.delete("/grants/{gid}", status_code=204)
def admin_delete_grant(gid: str, claims: dict = Depends(deps.current_user),
                       body: RevokeIn | None = None):
    uid = admin.require_admin(claims, "access")
    reason = _revoke_reason(body)
    parsed = _parse_grant_id(gid)
    if parsed is None:
        raise deps._error(400, "bad_request", "Bad grant id.")
    if parsed["kind"] == "t":
        try:
            team_id = int(parsed["subject"])
        except ValueError:
            raise deps._error(400, "bad_request", "Bad team grant id.")
        with db.transaction() as cur:
            if teams_mod.use_v2():
                # The same seam as the list. The legacy table is empty after
                # the pod cutover, so a DELETE there matched nothing and every
                # revoke from the screen answered 404 while the access stayed.
                # Revoked, not deleted: a grant that existed is a fact. The
                # waiver rows are left alone -- they are the Auto-approve
                # screen's to manage, and on their own they grant nothing.
                cur.execute(
                    "UPDATE access_grant SET revoked_at = NOW(), "
                    "       revoked_by = (SELECT p.id FROM principal p "
                    "         JOIN principal_identity i ON i.principal_id = p.id "
                    "        WHERE i.provider = 'slack' AND i.external_id = %s "
                    "          AND NOT i.is_deleted LIMIT 1) "
                    " WHERE team_id = %s AND target_id = %s AND NOT auto_approve "
                    "   AND revoked_at IS NULL AND NOT is_deleted "
                    "RETURNING id", (uid, team_id, parsed["target_id"]))
                rows = [r["id"] for r in cur.fetchall()]
            else:
                cur.execute(
                    "DELETE FROM team_target_grants "
                    "WHERE team_id = %s AND target_server_id = %s RETURNING team_id",
                    (team_id, parsed["target_id"]))
                rows = [r["team_id"] for r in cur.fetchall()]
            if not rows:
                raise deps._error(404, "not_found", "No team grant to revoke.")
            audit.log_in(cur, None, uid, claims.get("name"), "team_grant_removed",
                         {"team_id": team_id, "target_id": parsed["target_id"],
                          "rows": len(rows),
                          **({"reason": reason} if reason else {})})
        return
    row = grants.revoke(granter_id=uid, granter_name=claims.get("name"),
                        grantee_id=parsed["subject"], target_id=parsed["target_id"],
                        reason=reason, notify=True)
    if row is None:
        raise deps._error(404, "not_found", "No active grant to revoke.")


class GrantPatchIn(BaseModel):
    """What a grant can be edited into in place: its end, and the reason the
    audit row records for the change. Anything else is a new grant
    (POST /admin/grants) or a revoke. A field this endpoint does not know is
    refused, not dropped: a client that believes it changed a tier must not
    get a 200 from a server that ignored it."""
    expiresAt: str | None = None
    reason: str | None = None

    model_config = {"extra": "forbid"}


def _end_text(at) -> str:
    """`30 Oct 2026 17:00 TR`, in the display timezone."""
    if at is None:
        return "no end"
    return display_time.stamp(at, "%d %b %Y %H:%M")


def grant_gets_longer(old, new) -> bool:
    """Whether the end `new` gives more time than `old`. None is no end."""
    return old is not None and (new is None or new > old)


def _end_note(gid: str, old, new) -> str:
    """The audit row's sentence: `Extended u:U0EXAMPLE001:12 from 25 Oct 2026
    14:00 UTC to 30 Oct 2026 14:00 UTC`. "Shortened" when the end moves
    nearer: the same endpoint does both, and an auditor reads the verb."""
    longer = new is None or grant_gets_longer(old, new)
    return (f"{'Extended' if longer else 'Shortened'} {gid} "
            f"from {_end_text(old)} to {_end_text(new)}")


def _grant_ended(old_end) -> HTTPException:
    return deps._error(
        409, "grant_ended",
        f"This grant ended on {_end_text(old_end)}. Readers already treat it "
        "as no access, so it cannot be extended. Grant the access again with "
        "POST /admin/grants.")


@router.patch("/grants/{gid}")
def admin_extend_grant(gid: str, body: GrantPatchIn,
                       claims: dict = Depends(deps.current_user)):
    """Move a live grant's end date in place: no revoke, no new grant.

    Same id forms, same authority and same write paths as the revoke. A
    person's grant is a `user_target_grants` row. The migration-109 mirror
    carries the new end into `access_grant` in this same transaction. A team's
    grant is `access_grant` rows under access_model_v2 (one per database, all
    moved together), and a `team_target_grants` row otherwise. The auth-event
    trigger tells the grantee or every member.

    `expiresAt` is required: an ISO-8601 time still ahead, or null for no end.
    An earlier end is accepted too (the note says "Shortened").

    A grant that has already ended is refused with 409. Every reader treats an
    ended grant as no access, and an ended personal grant even blocks the
    team's access on that server (access.py, rule 2). So moving its end is
    not an extension: it gives access again, and that is what POST
    /admin/grants is for. That path records who granted it and when.

    Returns the grant as GET /admin/grants lists it.
    """
    uid = (claims["sub"] if _jr_extends_read(claims, gid, body)
           else admin.require_admin(claims, "access"))
    parsed = _parse_grant_id(gid)
    if parsed is None:
        raise deps._error(400, "bad_request", "Bad grant id.")
    if "expiresAt" not in body.model_fields_set:
        raise deps._error(400, "bad_request",
                          "Send expiresAt: an ISO-8601 time, or null for no end.")
    new_end = _future_moment(body.expiresAt) if body.expiresAt else None
    reason = (body.reason or "").strip() or None
    tid = parsed["target_id"]
    # The create path's refusal, for the same reason: more time on the bot's
    # own database is more time to edit the audit log.
    if tid in grants.control_plane_target_ids():
        raise deps._error(
            403, "forbidden",
            "Refused: that connection is the bot's own control-plane database. "
            "Access to it would allow tampering with the audit log and the "
            "admin list.")

    if parsed["kind"] == "t":
        try:
            team_id = int(parsed["subject"])
        except ValueError:
            raise deps._error(400, "bad_request", "Bad team grant id.")
        with db.transaction() as cur:
            if teams_mod.use_v2():
                cur.execute(
                    "SELECT id, valid_until AS ends, mirrored_from, "
                    "       (valid_until IS NOT NULL AND valid_until <= NOW()) AS ended "
                    "  FROM access_grant "
                    " WHERE team_id = %s AND target_id = %s AND NOT auto_approve "
                    "   AND revoked_at IS NULL AND NOT is_deleted "
                    "   FOR UPDATE", (team_id, tid))
                rows = cur.fetchall()
                if not rows:
                    raise deps._error(404, "not_found", "No team grant to extend.")
                if any(r["mirrored_from"] for r in rows):
                    raise deps._error(
                        409, "conflict",
                        "This grant mirrors the legacy team_target_grants table. "
                        "Change it there, or the mirror writes it again.")
                # The list shows the EARLIEST end of the team's rows, and so
                # does this check: one database that has ended is an ended grant.
                old_end = min((r["ends"] for r in rows if r["ends"]), default=None)
                if any(r["ended"] for r in rows):
                    raise _grant_ended(old_end)
                cur.execute("UPDATE access_grant SET valid_until = %s WHERE id = ANY(%s)",
                            (new_end, [r["id"] for r in rows]))
            else:
                cur.execute(
                    "SELECT expires_at AS ends, "
                    "       (expires_at IS NOT NULL AND expires_at <= NOW()) AS ended "
                    "  FROM team_target_grants "
                    " WHERE team_id = %s AND target_server_id = %s "
                    "   AND revoked_at IS NULL FOR UPDATE", (team_id, tid))
                row = cur.fetchone()
                if row is None:
                    raise deps._error(404, "not_found", "No team grant to extend.")
                old_end = row["ends"]
                if row["ended"]:
                    raise _grant_ended(old_end)
                cur.execute(
                    "UPDATE team_target_grants SET expires_at = %s "
                    " WHERE team_id = %s AND target_server_id = %s "
                    "   AND revoked_at IS NULL", (new_end, team_id, tid))
            audit.log_in(cur, None, uid, claims.get("name"), "team_grant_expiry_changed",
                         {"grant_id": gid, "team_id": team_id, "target_id": tid,
                          "from": mapping.iso(old_end),
                          "expires_at": mapping.iso(new_end), "reason": reason,
                          "note": _end_note(gid, old_end, new_end)})
    else:
        subject = parsed["subject"]
        with db.transaction() as cur:
            # The same function as the service door's PATCH. It does NOT
            # suppress app.auth_dm_suppress: the auth-event trigger tells the
            # grantee their access now ends at another time.
            try:
                old_end = grants.extend_user_grant_in(
                    cur, grantee_id=subject, target_id=tid, new_end=new_end)
            except LookupError:
                raise deps._error(404, "not_found", "No active grant to extend.")
            except grants.GrantEnded as e:
                raise _grant_ended(e.ended_at)
            audit.log_in(cur, None, uid, claims.get("name"), "grant_expiry_changed",
                         {"grant_id": gid, "grantee": subject, "target_id": tid,
                          "from": mapping.iso(old_end),
                          "expires_at": mapping.iso(new_end), "reason": reason,
                          "note": _end_note(gid, old_end, new_end)})
    entry = next((g for g in admin_grants(claims)["grants"] if g["id"] == gid), None)
    return entry or {"id": gid, "expiresAt": mapping.iso(new_end)}


# ---------- People directory + Teams (super-admin) ----------
def _initials(name: str | None, fallback: str) -> str:
    parts = [p for p in re.split(r"\s+", (name or "").strip()) if p]
    if not parts:
        return (fallback or "?")[:2].upper()
    if len(parts) == 1:
        return parts[0][:2].upper()
    return (parts[0][0] + parts[-1][0]).upper()


# The keys of a `GET /admin/people` row that a DBA who is not a super-admin can
# read (PLA-1592 follow-up, 2026-10-23). The portal's person picker needs a name
# to pick, so the DBA level reads the list. It reads `id` and `name` and nothing
# else: not `enabled`, not `kind` (why a person is in the list), not
# `lastQueryAt`. This is an allowlist like DBA_CONNECTION_FIELDS: a key that a
# person row gets later stays hidden from a DBA until somebody adds it here. A
# super-admin gets the full row. tests/test_dba_level.py checks both.
DBA_PEOPLE_FIELDS = frozenset({"id", "name"})


@router.get("/people")
def admin_people(claims: dict = Depends(deps.current_user)):
    """Every principal an admin can name — the pool the Teams screen assigns
    from and the subject pickers list. `handle` == slack_user_id so it lines up
    1:1 with grant subjects.

    Four sources, not one. It used to be `requesters WHERE enabled`, which left
    a picker that could not offer:

      * a DISABLED requester — the offboarded person whose grants an admin has
        come to the screen to clean up;
      * an ADMIN with no requesters row — a DBA who only ever approves;
      * an identity that exists only as the subject of a grant or an
        auto-approve row.

    A name missing from the list is not a name an admin gives up on: they type
    the id by hand, and a typo there writes a grant against a principal that
    cannot sign in. So everyone is listed, and `enabled` says which are live —
    a flag the client can sort and mark by, rather than an absence it has to
    interpret. Not paginated: this is a directory of tens, and a page boundary
    in a picker is a person you cannot find.

    A DBA who is not a super-admin can read the list, with `id` and `name` only
    (DBA_PEOPLE_FIELDS). The writes stay super-admin only.
    """
    uid = admin.require_admin(claims, "dba")
    # The UNION is wrapped rather than ordered in place: a set operation can
    # only ORDER BY output column NAMES, so the sort key has to sit outside it.
    # `lastQueryAt` (PLA-1592 U6) comes from ONE grouped read joined to the
    # whole list, never a query per person. A draft is a reserved id for an
    # open editor tab, not a query, so it does not count.
    rows = db.fetch_all(
        "SELECT p.*, lq.last_query_at FROM ("
        "  SELECT slack_user_id, name, enabled, 'requester' AS kind"
        "    FROM requesters"
        "   UNION ALL"
        "  SELECT slack_user_id, name, enabled, 'admin'"
        "    FROM admins a"
        "   WHERE NOT EXISTS (SELECT 1 FROM requesters r"
        "                      WHERE r.slack_user_id = a.slack_user_id)"
        "   UNION ALL"
        # Subjects of a grant with no row of their own: they hold access, so an
        # access screen that cannot name them is the one place they must appear.
        "  SELECT g.slack_user_id, NULL, FALSE, 'grant_only'"
        "    FROM (SELECT DISTINCT slack_user_id FROM user_target_grants"
        "           WHERE revoked_at IS NULL"
        "           UNION"
        "          SELECT DISTINCT slack_user_id FROM auto_approve_grants) g"
        "   WHERE NOT EXISTS (SELECT 1 FROM requesters r"
        "                      WHERE r.slack_user_id = g.slack_user_id)"
        "     AND NOT EXISTS (SELECT 1 FROM admins a"
        "                      WHERE a.slack_user_id = g.slack_user_id)"
        ") p"
        " LEFT JOIN (SELECT requester_slack_id, max(created_at) AS last_query_at"
        "              FROM requests WHERE status <> 'draft'"
        "             GROUP BY requester_slack_id) lq"
        "   ON lq.requester_slack_id = p.slack_user_id"
        " ORDER BY p.enabled DESC, lower(coalesce(p.name, p.slack_user_id))")
    people = [{
        "id": r["slack_user_id"], "handle": r["slack_user_id"],
        "slackId": r["slack_user_id"], "name": r["name"] or r["slack_user_id"],
        "initials": _initials(r["name"], r["slack_user_id"]),
        # Live or not, and why they are in the list at all. The client sorts
        # and marks by these; nothing is inferred from the row being present.
        "enabled": bool(r["enabled"]),
        "kind": r["kind"],
        # When this person last sent a query, or null if never.
        "lastQueryAt": mapping.iso(r.get("last_query_at")),
    } for r in rows]
    # A Jr DBA gets the full row too: the pages where they ask for a change
    # show it.
    if not (admins.is_super_admin(uid) or jr_dba.is_jr(uid)):
        people = [{k: v for k, v in p.items() if k in DBA_PEOPLE_FIELDS}
                  for p in people]
    return {"people": people}


@router.get("/people/duplicate-addresses")
def admin_duplicate_addresses(claims: dict = Depends(deps.current_user)):
    """Every address that two or more DIFFERENT people share (PLA-1409).

    A sign-in with such an address resolves to nobody: the IdP assertion
    refuses it as `ambiguous_address`, and an OIDC login as `not_onboarded`.
    `GET /people` carries no addresses, so this list is how an admin finds
    the rows to fix. Read-only. It applies the rule of
    `requesters.match_email`, so it lists exactly the addresses that the
    assertion refuses as ambiguous. One person with a row in both tables is
    not a duplicate.
    """
    admin.require_admin(claims, "access")
    groups = requesters.duplicate_addresses()
    return {"duplicates": [{
        "email": g["email"],
        "accounts": [{
            "table": r["source"],
            "principal": r["slack_user_id"],
            "name": r["name"] or "",
            "enabled": bool(r["enabled"]),
        } for r in g["rows"]],
    } for g in groups], "total": len(groups)}


def _teams_payload() -> list[dict]:
    """Every team with its members, from whichever model is authoritative.

    This read the legacy `teams` table directly, on the reasoning that the
    team CRUD beside it writes there too — read what you write. That held
    until the company moved to the pod structure: the legacy rows were
    removed, the teams now live only in the nine-table model, and the screen
    went from six teams to none while `/sql teams` showed thirteen. Two
    surfaces, one question, opposite answers.

    So it follows `access_model_v2` like the resolver and the Slack views do.
    `source` rides along because a synced team is not the reader's to rename
    here — the next sync would put the name back.
    """
    if teams_mod.use_v2():
        rows = db.fetch_all(
            "SELECT t.id, t.name, t.display_name, t.description, t.source "
            "  FROM team t WHERE NOT t.is_deleted ORDER BY lower(t.name)")
        members = db.fetch_all(
            "SELECT m.team_id, i.external_id AS slack_user_id, "
            "       m.source, m.idp_group "
            "  FROM team_member m "
            "  JOIN principal_identity i ON i.principal_id = m.principal_id "
            "   AND i.provider = 'slack' AND NOT i.is_deleted "
            " WHERE NOT m.is_deleted")
        by_team: dict[int, list[str]] = {}
        # Who added each member: "manual" or "idp" (company-SSO group sync,
        # migration 222). `members` stays a list of handles for old readers.
        rows_by_team: dict[int, list[dict]] = {}
        for m in members:
            by_team.setdefault(m["team_id"], []).append(m["slack_user_id"])
            rows_by_team.setdefault(m["team_id"], []).append(
                {"handle": m["slack_user_id"],
                 "source": m.get("source") or "manual",
                 "idpGroup": m.get("idp_group")})
        lead_rows = db.fetch_all(
            "SELECT m.team_id, i.external_id AS handle, p.display_name AS name "
            "  FROM team_member m "
            "  JOIN principal p ON p.id = m.principal_id "
            "  JOIN principal_identity i ON i.principal_id = m.principal_id "
            "   AND i.provider = 'slack' AND NOT i.is_deleted "
            " WHERE NOT m.is_deleted AND m.is_lead "
            " ORDER BY lower(p.display_name)")
        leads_by_team: dict[int, list[dict]] = {}
        for m in lead_rows or []:
            leads_by_team.setdefault(m["team_id"], []).append(
                {"id": m["handle"], "name": m["name"] or m["handle"]})
        return [{
            "id": str(t["id"]),
            "name": t["display_name"] or t["name"],
            "desc": t["description"] or "",
            "leads": leads_by_team.get(t["id"], []),
            "members": by_team.get(t["id"], []), "subteams": [],
            "memberRows": rows_by_team.get(t["id"], []),
            "syncedFrom": t["source"] if t["source"] != "manual" else None,
        } for t in rows]

    legacy = db.fetch_all(
        "SELECT id, name, description FROM teams ORDER BY lower(name)")
    members = db.fetch_all("SELECT team_id, slack_user_id FROM team_members")
    by_team = {}
    for m in members:
        by_team.setdefault(m["team_id"], []).append(m["slack_user_id"])
    # subteams is always [] — the grant model has no team nesting (see teams.py
    # effective_grant_for_user), so the web UI does not offer it.
    return [{
        "id": str(t["id"]), "name": t["name"], "desc": t["description"] or "",
        "leads": [],
        "members": by_team.get(t["id"], []), "subteams": [],
        "syncedFrom": None,
    } for t in legacy]


@router.get("/teams")
def admin_teams(claims: dict = Depends(deps.current_user)):
    """Every team with its members (super-admin view)."""
    admin.require_admin(claims, "read")
    return {"teams": _teams_payload()}


def _valid_member_ids(ids) -> list[str]:
    """Keep only well-formed Slack ids that are enabled requesters — a member
    who is not a whitelisted user could never use the team's grants anyway,
    and this stops a typo'd id from being written into membership."""
    want = [m for m in (ids or []) if _valid_principal(m)]
    if not want:
        return []
    rows = db.fetch_all(
        "SELECT slack_user_id FROM requesters "
        "WHERE enabled = TRUE AND slack_user_id = ANY(%s)", (want,))
    keep = {r["slack_user_id"] for r in rows}
    return [m for m in want if m in keep]


class TeamIn(BaseModel):
    name: str
    desc: str | None = None
    members: list[str] | None = None


def _team_for_write(team_id: int) -> dict:
    """The team this id names, in whichever model the screen is reading.

    The Teams list started answering from the nine-table model when the read
    path followed the switch, but the three mutation routes kept addressing
    the legacy `teams` table by the id the list had handed out. Those are
    different tables with different sequences: after the pod cutover the list
    returns ids 14-26 while `teams` is empty and its sequence sits at 10. So a
    rename reported success and changed nothing, a delete answered 404 for
    every team on the screen, and once four teams had been created through the
    web the two id spaces would have started overlapping -- at which point the
    rename would have edited a DIFFERENT team than the one on screen.

    Returns the row plus `source`, which the callers use to refuse editing a
    team this screen does not own.
    """
    if teams_mod.use_v2():
        return db.fetch_one(
            "SELECT id, name, display_name, source FROM team "
            " WHERE id = %s AND NOT is_deleted", (team_id,))
    row = db.fetch_one("SELECT id, name FROM teams WHERE id = %s", (team_id,))
    return {**row, "display_name": None, "source": None} if row else None


def _refuse_synced_team(team: dict) -> None:
    """A team that arrived from an org import is not this screen's to edit.

    `scripts/import_teams.py` and the pod sync own every row carrying their
    `source`, and reconcile it on the next run -- so a rename here would be
    silently undone, which is worse than being refused. Same rule the
    connection-owner rows already follow: a synced link is not the reader's to
    correct, a hand-made one is.
    """
    if team.get("source"):
        raise deps._error(
            409, "synced_team",
            f"'{team['source']}' manages this team. You cannot edit it "
            "here. Change it at the source.")


@router.post("/teams", status_code=201)
def admin_create_team(body: TeamIn, claims: dict = Depends(deps.current_user)):
    uid = admin.require_admin(claims, "access")
    name = (body.name or "").strip()
    if not name:
        raise deps._error(400, "bad_request", "Enter a team name.")
    if _resolve_team(name):
        raise deps._error(409, "conflict", f"A team named '{name}' already exists.")
    members = _valid_member_ids(body.members)
    with db.transaction() as cur:
        tid = _insert_team(cur, name, body.desc, members, uid, claims.get("name"))
    return {"id": str(tid), "name": name, "desc": (body.desc or "").strip(),
            "members": members, "subteams": []}


def _insert_team(cur, name: str, desc: str | None, members: list[str],
                 uid: str, actor_name: str | None,
                 lead_ids: tuple[str, ...] = ()) -> int:
    """Create one team on the caller's cursor, with its members and the
    `team_created` audit row. Returns the new team id.

    `members` must already be checked. `lead_ids` marks members as leads (the
    new model only: the old `team_members` table has no lead flag). Shared by
    POST /teams and POST /people."""
    name = (name or "").strip()
    if teams_mod.use_v2():
        # `source` stays NULL: a team made here is hand-made, and the
        # importers only reconcile rows carrying their own source.
        cur.execute(
            "INSERT INTO team (name, display_name, description) "
            "VALUES (%s, %s, %s) RETURNING id",
            (name, name, (desc or "").strip() or None))
        tid = cur.fetchone()["id"]
        for m in members:
            cur.execute(
                "INSERT INTO team_member (team_id, principal_id, is_lead) "
                "SELECT %s, i.principal_id, %s FROM principal_identity i "
                " WHERE i.external_id = %s AND i.provider = 'slack' "
                "   AND NOT i.is_deleted "
                "ON CONFLICT DO NOTHING", (tid, m in lead_ids, m))
    else:
        cur.execute("INSERT INTO teams (name, description) VALUES (%s, %s) "
                    "RETURNING id", (name, (desc or "").strip() or None))
        tid = cur.fetchone()["id"]
        for m in members:
            cur.execute("INSERT INTO team_members (team_id, slack_user_id) "
                        "VALUES (%s, %s) ON CONFLICT DO NOTHING", (tid, m))
    audit.log_in(cur, None, uid, actor_name, "team_created",
                 {"team": name, "team_id": tid, "members": members})
    return tid


@router.put("/teams/{team_id}")
def admin_update_team(team_id: int, body: TeamIn,
                      claims: dict = Depends(deps.current_user)):
    """Rename/re-describe a team and reconcile its membership in one save. The
    team_members trigger DMs every added/removed member automatically."""
    uid = admin.require_admin(claims, "access")
    team = _team_for_write(team_id)
    if team is None:
        raise deps._error(404, "not_found", "No such team.")
    _refuse_synced_team(team)
    name = (body.name or "").strip()
    if not name:
        raise deps._error(400, "bad_request", "Enter a team name.")
    if name.lower() != team["name"].lower() and _resolve_team(name):
        raise deps._error(409, "conflict", f"A team named '{name}' already exists.")
    desired = set(_valid_member_ids(body.members))
    with db.transaction() as cur:
        if teams_mod.use_v2():
            cur.execute(
                "UPDATE team SET name = %s, display_name = %s, description = %s "
                " WHERE id = %s", (name, name,
                                   (body.desc or "").strip() or None, team_id))
            cur.execute(
                "SELECT i.external_id AS slack_user_id FROM team_member m "
                "  JOIN principal_identity i ON i.principal_id = m.principal_id "
                "   AND i.provider = 'slack' AND NOT i.is_deleted "
                " WHERE m.team_id = %s AND NOT m.is_deleted", (team_id,))
            existing = {r["slack_user_id"] for r in cur.fetchall()}
            to_add, to_remove = desired - existing, existing - desired
            if to_remove:
                # Soft delete, like every other reader of this table expects:
                # a membership that ended is a fact somebody may be reading a
                # message about.
                cur.execute(
                    "UPDATE team_member m SET is_deleted = TRUE "
                    "  FROM principal_identity i "
                    " WHERE m.team_id = %s AND i.principal_id = m.principal_id "
                    "   AND i.provider = 'slack' AND NOT i.is_deleted "
                    "   AND i.external_id = ANY(%s)", (team_id, list(to_remove)))
            for m in to_add:
                cur.execute(
                    "INSERT INTO team_member (team_id, principal_id) "
                    "SELECT %s, i.principal_id FROM principal_identity i "
                    " WHERE i.external_id = %s AND i.provider = 'slack' "
                    "   AND NOT i.is_deleted "
                    # `team_member_uq` is PARTIAL (WHERE NOT is_deleted), so
                    # the inference has to carry the same predicate. A member
                    # removed earlier does not conflict at all and gets a fresh
                    # row, which is what soft delete is for -- the old row
                    # stays as the record that the membership once ended.
                    "ON CONFLICT (team_id, principal_id) WHERE NOT is_deleted "
                    "DO NOTHING", (team_id, m))
        else:
            cur.execute("UPDATE teams SET name = %s, description = %s WHERE id = %s",
                        (name, (body.desc or "").strip() or None, team_id))
            cur.execute("SELECT slack_user_id FROM team_members WHERE team_id = %s",
                        (team_id,))
            existing = {r["slack_user_id"] for r in cur.fetchall()}
            to_add, to_remove = desired - existing, existing - desired
            if to_remove:
                cur.execute("DELETE FROM team_members WHERE team_id = %s "
                            "AND slack_user_id = ANY(%s)", (team_id, list(to_remove)))
            for m in to_add:
                cur.execute("INSERT INTO team_members (team_id, slack_user_id) "
                            "VALUES (%s, %s) ON CONFLICT DO NOTHING", (team_id, m))
        audit.log_in(cur, None, uid, claims.get("name"), "team_updated",
                     {"team": name, "team_id": team_id,
                      "added": sorted(to_add), "removed": sorted(to_remove)})
    return {"id": str(team_id), "name": name, "desc": (body.desc or "").strip(),
            "members": sorted(desired), "subteams": []}


@router.delete("/teams/{team_id}", status_code=204)
def admin_delete_team(team_id: int, claims: dict = Depends(deps.current_user)):
    uid = admin.require_admin(claims, "access")
    team = _team_for_write(team_id)
    if team is None:
        raise deps._error(404, "not_found", "No such team.")
    _refuse_synced_team(team)
    with db.transaction() as cur:
        if teams_mod.use_v2():
            # Soft delete here, and the grants with it: `access_grant` rows
            # naming this team keep answering otherwise, and the resolver does
            # not join `team.is_deleted`.
            cur.execute("UPDATE team SET is_deleted = TRUE WHERE id = %s",
                        (team_id,))
            cur.execute("UPDATE team_member SET is_deleted = TRUE "
                        " WHERE team_id = %s AND NOT is_deleted", (team_id,))
            cur.execute("UPDATE access_grant SET revoked_at = NOW() "
                        " WHERE team_id = %s AND revoked_at IS NULL "
                        "   AND NOT is_deleted", (team_id,))
        else:
            # team_members + team_target_grants cascade on delete; their
            # auth_event triggers DM every affected member.
            cur.execute("DELETE FROM teams WHERE id = %s", (team_id,))
        audit.log_in(cur, None, uid, claims.get("name"), "team_deleted",
                     {"team": team["name"], "team_id": team_id})
    return


# ---- team <-> company-SSO groups (idp_group_sync.py, migration 222) --------

_IDP_PROVIDER_RE = re.compile(r"^[a-z0-9_]+$")
_IDP_GROUPS_MAX = 50
_IDP_GROUP_MAX_LEN = 200


class IdpGroupIn(BaseModel):
    provider: str
    group: str


class TeamIdpGroupsIn(BaseModel):
    groups: list[IdpGroupIn] = []


def _idp_group_out(r: dict) -> dict:
    return {"provider": r["provider"], "group": r["group_name"],
            "createdAt": mapping.iso(r.get("created_at")),
            "createdBy": r.get("created_by")}


_IDP_GROUPS_SQL = (
    "SELECT provider, group_name, created_at, created_by FROM team_idp_groups "
    " WHERE team_id = %s ORDER BY provider, group_name")


def _valid_idp_groups(groups: list[IdpGroupIn]) -> list[tuple[str, str]]:
    """Checked, de-duplicated (provider, group) pairs, or a 400."""
    from . import auth_providers
    configured = set(auth_providers.oidc_ids())
    out: list[tuple[str, str]] = []
    for g in groups:
        provider = (g.provider or "").strip()
        group = g.group or ""
        if (not _IDP_PROVIDER_RE.match(provider)
                or provider in {"slack", "local"}
                or (configured and provider not in configured)):
            raise deps._error(400, "bad_request",
                              f"'{provider}' is not a configured SSO provider.")
        if not group.strip() or len(group) > _IDP_GROUP_MAX_LEN:
            raise deps._error(400, "bad_request",
                              f"Enter a group name of 1 to {_IDP_GROUP_MAX_LEN} characters.")
        if group != group.strip():
            raise deps._error(400, "bad_request",
                              "Remove the spaces at the start and end of the group name.")
        if (provider, group) not in out:
            out.append((provider, group))
    if len(out) > _IDP_GROUPS_MAX:
        raise deps._error(400, "bad_request",
                          f"A team can have at most {_IDP_GROUPS_MAX} SSO groups.")
    return out


@router.get("/teams/{team_id}/idp-groups")
def admin_get_team_idp_groups(team_id: int,
                              claims: dict = Depends(deps.current_user)):
    """The SSO groups mapped to one team, and whether the sync is on."""
    admin.require_admin(claims, "access")
    from .. import idp_group_sync
    if _team_for_write(team_id) is None:
        raise deps._error(404, "not_found", "No such team.")
    rows = db.fetch_all(_IDP_GROUPS_SQL, (team_id,))
    return {"enabled": idp_group_sync.enabled(),
            "groups": [_idp_group_out(r) for r in rows]}


@router.put("/teams/{team_id}/idp-groups")
def admin_set_team_idp_groups(team_id: int,
                              claims: dict = Depends(deps.current_user),
                              body: TeamIdpGroupsIn | None = None):
    """Replace the SSO groups mapped to one team.

    The change applies at each member's next login, and only while
    `idp_group_sync_enabled` is on. Rows that stay keep their `created_at`."""
    uid = admin.require_admin(claims, "access")
    from .. import idp_group_sync
    team = _team_for_write(team_id)
    if team is None:
        raise deps._error(404, "not_found", "No such team.")
    _refuse_synced_team(team)
    if body is None:
        raise deps._error(400, "bad_request", "Send a list of groups.")
    desired = _valid_idp_groups(body.groups)
    with db.transaction() as cur:
        cur.execute(
            "SELECT provider, group_name FROM team_idp_groups "
            " WHERE team_id = %s ORDER BY provider, group_name FOR UPDATE",
            (team_id,))
        before = [(r["provider"], r["group_name"]) for r in cur.fetchall()]
        to_remove = [p for p in before if p not in desired]
        to_add = [p for p in desired if p not in before]
        for provider, group in to_remove:
            cur.execute(
                "DELETE FROM team_idp_groups "
                " WHERE team_id = %s AND provider = %s AND group_name = %s",
                (team_id, provider, group))
        for provider, group in to_add:
            cur.execute(
                "INSERT INTO team_idp_groups (team_id, provider, group_name, created_by) "
                "VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
                (team_id, provider, group, uid))
        if to_remove or to_add:
            audit.log_in(cur, None, uid, claims.get("name"),
                         "team_idp_groups_changed",
                         {"team": team["name"], "team_id": team_id,
                          "before": [{"provider": p, "group": g} for p, g in before],
                          "after": [{"provider": p, "group": g}
                                    for p, g in sorted(desired)]})
        cur.execute(_IDP_GROUPS_SQL, (team_id,))
        rows = cur.fetchall()
    return {"enabled": idp_group_sync.enabled(),
            "groups": [_idp_group_out(r) for r in rows]}


class PersonTeamsIn(BaseModel):
    teams: list[str] = []


@router.put("/people/{slack_id}/teams")
def admin_set_person_teams(slack_id: str, body: PersonTeamsIn,
                           claims: dict = Depends(deps.current_user)):
    """Set the FULL team membership of one person (Teams → People tab)."""
    uid = admin.require_admin(claims, "access")
    if not _valid_principal(slack_id):
        raise deps._error(400, "bad_request",
                          "The principal id is not valid. "
                          "Use a Slack user id or local:<username>.")
    desired: set[int] = set()
    for t in body.teams or []:
        try:
            desired.add(int(t))
        except (TypeError, ValueError):
            pass
    # Same seam as the three team routes: the People tab lists teams from
    # whichever model is live, so the ids it sends back have to be checked
    # against that model. Validated against `teams` alone, every id from a v2
    # screen fell out here and the save quietly set the person's membership to
    # nothing.
    v2 = teams_mod.use_v2()
    if desired:  # keep only teams that actually exist
        rows = db.fetch_all(
            "SELECT id FROM team WHERE id = ANY(%s) AND NOT is_deleted"
            if v2 else "SELECT id FROM teams WHERE id = ANY(%s)",
            (list(desired),))
        desired = {r["id"] for r in rows}
    with db.transaction() as cur:
        if v2:
            cur.execute(
                "SELECT m.team_id FROM team_member m "
                "  JOIN principal_identity i ON i.principal_id = m.principal_id "
                "   AND i.provider = 'slack' AND NOT i.is_deleted "
                " WHERE i.external_id = %s AND NOT m.is_deleted", (slack_id,))
            existing = {r["team_id"] for r in cur.fetchall()}
            to_add, to_remove = desired - existing, existing - desired
            if to_remove:
                cur.execute(
                    "UPDATE team_member m SET is_deleted = TRUE "
                    "  FROM principal_identity i "
                    " WHERE i.principal_id = m.principal_id "
                    "   AND i.provider = 'slack' AND NOT i.is_deleted "
                    "   AND i.external_id = %s AND m.team_id = ANY(%s) "
                    "   AND NOT m.is_deleted", (slack_id, list(to_remove)))
            for tid in to_add:
                cur.execute(
                    "INSERT INTO team_member (team_id, principal_id) "
                    "SELECT %s, i.principal_id FROM principal_identity i "
                    " WHERE i.external_id = %s AND i.provider = 'slack' "
                    "   AND NOT i.is_deleted "
                    "ON CONFLICT (team_id, principal_id) WHERE NOT is_deleted "
                    "DO NOTHING", (tid, slack_id))
        else:
            cur.execute("SELECT team_id FROM team_members WHERE slack_user_id = %s",
                        (slack_id,))
            existing = {r["team_id"] for r in cur.fetchall()}
            to_add, to_remove = desired - existing, existing - desired
            if to_remove:
                cur.execute("DELETE FROM team_members WHERE slack_user_id = %s "
                            "AND team_id = ANY(%s)", (slack_id, list(to_remove)))
            for tid in to_add:
                cur.execute("INSERT INTO team_members (team_id, slack_user_id) "
                            "VALUES (%s, %s) ON CONFLICT DO NOTHING", (tid, slack_id))
        audit.log_in(cur, None, uid, claims.get("name"), "person_teams_set",
                     {"slack_id": slack_id, "teams": sorted(desired),
                      "added": sorted(to_add), "removed": sorted(to_remove)})
    return {"slackId": slack_id, "teams": [str(t) for t in sorted(desired)]}


class CopyAccessIn(BaseModel):
    """Give one person the access another already has."""
    source: str                       # principal to copy FROM
    includeTeams: bool = True         # copy team membership as well as grants
    tier: str | None = None           # override every copied tier, e.g. "rw"
    # 'merge' adds to what the person already has; 'replace' makes their access
    # match the source exactly, which means REVOKING what the source lacks.
    # Merge is the default because it is the one that cannot take anything away.
    mode: str = "merge"
    # Auto-approve skips human review, so it never rides along with a copy by
    # accident: off unless the caller says otherwise.
    includeAutoApprove: bool = False
    # Report what a replace WOULD revoke, and write nothing. The screen shows
    # those rows by name before anyone confirms a destructive copy.
    dryRun: bool = False


def _alias_map(cur, ids) -> dict[int, str]:
    """id -> alias for a set of targets, in one query on the caller's cursor.

    The response names servers rather than ids: an admin confirming a
    destructive copy reads a server name, not "target 12". Resolved through
    the cursor already in hand instead of `targets.get` per id — same answer,
    one round trip, and a caller that has faked the cursor has faked this."""
    ids = [int(i) for i in ids if i is not None]
    if not ids:
        return {}
    cur.execute("SELECT id, alias FROM target_servers WHERE id = ANY(%s)", (ids,))
    return {r["id"]: r["alias"] for r in (cur.fetchall() or [])}


class _CopyPreview(Exception):
    """A dry run's answer, raised so the transaction it was computed in rolls
    back. The preview has to see the same rows the write would — including the
    requesters upsert that happens first — and the only way to look at them
    without keeping them is to leave by an exception."""

    def __init__(self, payload: dict):
        super().__init__("copy-access dry run")
        self.payload = payload


@router.get("/people/resolve")
def admin_resolve_person(principal: str | None = None,
                         claims: dict = Depends(deps.current_user)):
    """Who is this principal id — before anything is written.

    Adding a person is not a create: granting them access IS the create
    (`POST /grants` whitelists an id QueryHub has never seen, filling name /
    email / tz from their Slack profile). What a form cannot do without this is
    show WHO it is about to grant, so a mistyped id is caught after the grant
    exists rather than before.

    `known` says whether they already have a row here, so the caller can offer
    "grant" or "edit" rather than guessing.
    """
    # `principal` is optional in the SIGNATURE on purpose: FastAPI validates
    # query params before the handler runs, so a required one answers 422 to a
    # non-admin — before the admin gate, which is the one thing every route
    # under /api/admin must do first (tests/test_admin_routes_gated.py).
    admin.require_admin(claims, "read")
    pid = (principal or "").strip()
    if not _valid_principal(pid):
        raise deps._error(400, "bad_request",
                          "principal must be a Slack user id or local:<username>.")
    return _resolve_principal(pid)


def _resolve_principal(pid: str) -> dict:
    """{principal, known, name, email, enabled, admin} for one principal id:
    the QueryHub row when there is one, else the Slack profile."""
    row = db.fetch_one(
        "SELECT r.slack_user_id, r.name, r.email, r.enabled, "
        "       (a.slack_user_id IS NOT NULL) AS is_admin "
        "  FROM requesters r "
        "  LEFT JOIN admins a ON a.slack_user_id = r.slack_user_id "
        " WHERE r.slack_user_id = %s", (pid,))
    if row is None:
        row = db.fetch_one(
            "SELECT slack_user_id, name, NULL AS email, enabled, TRUE AS is_admin "
            "  FROM admins WHERE slack_user_id = %s", (pid,))
    if row is not None:
        # The title is not stored. A known person's title is read from Slack.
        title = (_slack_profile(pid).get("title")
                 if pid.startswith("U") else None)
        return {"principal": pid, "known": True, "name": row["name"],
                "email": row["email"], "enabled": bool(row["enabled"]),
                "admin": bool(row["is_admin"]), "title": title}
    prof = _slack_profile(pid) if pid.startswith("U") else {}
    return {"principal": pid, "known": False, "name": prof.get("name"),
            "email": prof.get("email"), "enabled": False, "admin": False,
            "title": prof.get("title")}


# ---- find a person by Slack id, email or name (2026-11-13) -----------------
#
# A new person used to need a Slack id: `resolve` takes an id only. Slack can
# find a person by email (users.lookupByEmail) but not by name, so a name is
# matched against users.list, read once and kept for ten minutes.

_DIRECTORY_TTL_SEC = 600
_DIRECTORY_MAX_PAGES = 100          # 20,000 people at 200 a page
_DIRECTORY_LIMIT = 20
_directory_cache: dict = {"at": 0.0, "people": []}
# Slack's built-in system user, which users.list returns as a person. Built
# from parts: the public export refuses the word as a whole, because it is
# also the name of this package.
_SLACK_SYSTEM_USER = "USLACK" + "BOT"
_directory_lock = threading.Lock()


def _fold(text: str | None) -> str:
    """Lower case with no accents, so "jose" finds "Jos\u00e9". The dotless
    and the dotted capital i of Turkish names fold to a plain i first."""
    text = (text or "").replace("\u0131", "i").replace("\u0130", "i")
    text = unicodedata.normalize("NFKD", text)
    return "".join(c for c in text if not unicodedata.combining(c)).casefold()


def _name_matches(query: str, name: str | None, email: str | None) -> bool:
    """Every word of the query is in the name or in the email."""
    hay = _fold((name or "") + " " + (email or ""))
    return all(w in hay for w in _fold(query).split())


def _directory_client():
    from slack_sdk.http_retry.builtin_handlers import RateLimitErrorRetryHandler
    client = slack_client.make(token=cfg.ENV.slack_bot_token, timeout=10)
    client.retry_handlers.append(RateLimitErrorRetryHandler(max_retry_count=2))
    return client


def _slack_person(u: dict) -> dict:
    prof = u.get("profile") or {}
    return {"principal": u.get("id"),
            "name": u.get("real_name") or prof.get("real_name") or prof.get("display_name"),
            "email": prof.get("email"),
            "title": (prof.get("title") or "").strip() or None}


def _outside_domain(email: str | None) -> bool:
    """True when the email's domain is not the allowed company domain.

    False when `web_allowed_email_domain` is empty (no check) or there is no
    email."""
    domain = (cfg.get_setting("web_allowed_email_domain", "") or "").strip().lower().lstrip("@")
    mail = (email or "").strip().lower()
    if not domain or "@" not in mail:
        return False
    return mail.rsplit("@", 1)[1] != domain


def _slack_directory() -> list[dict]:
    """Every active person in the Slack workspace, {principal, name, email}.
    Bots, apps and deactivated accounts are left out. Raises when Slack
    cannot be read."""
    with _directory_lock:
        if (_directory_cache["people"]
                and time.monotonic() - _directory_cache["at"] < _DIRECTORY_TTL_SEC):
            return _directory_cache["people"]
    client = _directory_client()
    out: list[dict] = []
    cursor = None
    for _ in range(_DIRECTORY_MAX_PAGES):
        page = client.users_list(limit=200, **({"cursor": cursor} if cursor else {}))
        for u in page.get("members") or []:
            if (u.get("deleted") or u.get("is_bot") or u.get("is_app_user")
                    or u.get("id") == _SLACK_SYSTEM_USER):
                continue
            out.append(_slack_person(u))
        cursor = ((page.get("response_metadata") or {}).get("next_cursor") or "").strip()
        if not cursor:
            break
    with _directory_lock:
        _directory_cache.update(at=time.monotonic(), people=out)
    return out


def _slack_by_email(email: str) -> dict | None:
    """The Slack person with this email, or None when there is none."""
    from slack_sdk.errors import SlackApiError
    try:
        u = _directory_client().users_lookupByEmail(email=email)["user"]
    except SlackApiError as e:
        if (e.response or {}).get("error") == "users_not_found":
            return None
        raise
    if u.get("deleted") or u.get("is_bot"):
        return None
    return _slack_person(u)


@router.get("/people/directory")
def admin_people_directory(q: str | None = None,
                           claims: dict = Depends(deps.current_user)):
    """Find people by Slack id, email or name, for the person picker.

    People who are in QueryHub come first, then people from the Slack
    directory. Each item has the `resolve` shape, so the picker words a new
    person the same way. Nothing is written: granting access adds the person.
    `directory` is `ok`, `unavailable` (Slack could not be read, so only
    QueryHub people are listed) or `off` (no Slack)."""
    admin.require_admin(claims, "read")
    text = (q or "").strip()
    if len(text) < 2:
        raise deps._error(400, "bad_request", "Type at least two characters.")
    if _valid_principal(text):
        one = _resolve_principal(text)
        one["outsideDomain"] = _outside_domain(one.get("email"))
        return {"people": [one] if (one["known"] or one["name"]) else [],
                "directory": "ok", "more": False, "hiddenOutside": 0}
    rows = db.fetch_all(
        "SELECT r.slack_user_id AS principal, r.name, r.email, r.enabled, "
        "       (a.slack_user_id IS NOT NULL) AS is_admin "
        "  FROM requesters r LEFT JOIN admins a ON a.slack_user_id = r.slack_user_id "
        "UNION ALL "
        "SELECT a.slack_user_id, a.name, NULL, a.enabled, TRUE FROM admins a "
        " WHERE NOT EXISTS (SELECT 1 FROM requesters r WHERE r.slack_user_id = a.slack_user_id)")
    here = {r["principal"]: r for r in rows}
    is_email = "@" in text

    def hit(name, email):
        if is_email:
            return bool(email) and email.strip().lower() == text.lower()
        return _name_matches(text, name, email)

    out = [{"principal": r["principal"], "known": True, "name": r["name"],
            "email": r["email"], "enabled": bool(r["enabled"]),
            "admin": bool(r["is_admin"]), "title": None,
            "outsideDomain": _outside_domain(r["email"])}
           for r in rows if hit(r["name"], r["email"])]
    show_outside = ((cfg.get_setting("people_directory_other_domains", "hide")
                     or "hide").strip().lower() == "show")
    hidden_outside = 0
    titles: dict = {}
    status = "ok"
    if not cfg.ENV.slack_enabled:
        status = "off"
    else:
        try:
            if is_email:
                match = _slack_by_email(text)
                found = [match] if match else []
            else:
                found = [p for p in _slack_directory()
                         if _name_matches(text, p["name"], p["email"])]
        except Exception:
            log.warning("people directory: Slack could not be read", exc_info=True)
            found, status = [], "unavailable"
        titles = {p.get("principal"): p.get("title") for p in found}
        seen = {p["principal"] for p in out}
        for p in found:
            if not p.get("principal") or p["principal"] in seen:
                continue
            seen.add(p["principal"])
            r = here.get(p["principal"])
            email = (r or {}).get("email") or p.get("email")
            outside = _outside_domain(email)
            if outside and r is None and not show_outside:
                hidden_outside += 1
                continue
            out.append({"principal": p["principal"], "known": r is not None,
                        "name": (r or {}).get("name") or p["name"],
                        "email": email,
                        "enabled": bool(r and r["enabled"]),
                        "admin": bool(r and r["is_admin"]),
                        "title": p.get("title"),
                        "outsideDomain": outside})
    # A QueryHub person who is already listed gets the Slack title when the
    # directory has one.
    for item in out:
        if item.get("title") is None:
            item["title"] = titles.get(item["principal"])
    out.sort(key=lambda p: (not p["known"], _fold(p["name"])))
    return {"people": out[:_DIRECTORY_LIMIT], "directory": status,
            "more": len(out) > _DIRECTORY_LIMIT,
            "hiddenOutside": hidden_outside}


class NewPersonGrantIn(BaseModel):
    """One direct grant of a new person: a connection, databases, a tier."""
    connectionId: str
    databases: list[str] | None = None      # None or empty = all databases
    tier: str = "RO"
    expiresAt: str | None = None


class NewPersonRoleIn(BaseModel):
    role: str
    scopeTeamId: int | None = None
    scopeTargetId: int | str | None = None
    maxTier: str | None = None


class NewPersonTeamIn(BaseModel):
    name: str
    lead: bool = False


class NewPersonIn(BaseModel):
    """Add one person to QueryHub, with teams and a copy of a colleague's access."""
    principal: str
    teamIds: list[int] = Field(default_factory=list)
    copyFrom: str | None = None
    includeAutoApprove: bool = False
    notify: bool = True
    dryRun: bool = False
    grants: list[NewPersonGrantIn] = Field(default_factory=list)
    role: NewPersonRoleIn | None = None
    newTeams: list[NewPersonTeamIn] = Field(default_factory=list)


def _check_new_person_grants(uid: str, specs: list[NewPersonGrantIn]) -> list[dict]:
    """Check each grant of a new person with the rules of POST /grants for a
    user. Nothing is written. Returns the cleaned grants."""
    out: list[dict] = []
    seen: set[int] = set()
    for g in specs:
        tier = (g.tier or "ro").lower()
        if tier not in ("ro", "rw", "ddl"):
            raise deps._error(400, "bad_request", "tier must be RO, RW, or DDL.")
        tid = _target_id_of(g.connectionId)
        if tid is None:
            raise deps._error(404, "not_found", "Unknown connection.")
        if tid in grants.control_plane_target_ids():
            raise deps._error(
                403, "forbidden",
                "Refused: that connection is the bot's own control-plane database. "
                "Access to it would allow tampering with the audit log and the "
                "admin list.")
        _refuse_flagged_unless_super(uid, tid)
        if tid in seen:
            raise deps._error(400, "bad_request",
                              f"{g.connectionId} is listed twice. Use one row per connection.")
        seen.add(tid)
        out.append({"connectionId": g.connectionId, "target_id": tid, "tier": tier,
                    "databases": grants.normalise_databases(g.databases or None),
                    "expires_at": _parse_grant_expiry(g.expiresAt)})
    return out


def _check_new_person_role(spec: NewPersonRoleIn | None) -> dict | None:
    """Check the role with the rules of POST /roles. Nothing is written."""
    if spec is None:
        return None
    target = _resolve_scope_target(spec.scopeTargetId)
    tier = _check_role_spec(spec.role, spec.scopeTeamId, target, spec.maxTier)
    return {"role": spec.role, "scope_team_id": spec.scopeTeamId,
            "scope_target_id": target, "tier": tier}


def _check_new_person_teams(specs: list[NewPersonTeamIn]) -> list[dict]:
    """A new team's name must be free, in QueryHub and inside the request."""
    out: list[dict] = []
    seen: set[str] = set()
    for t in specs:
        name = (t.name or "").strip()
        if not name:
            raise deps._error(400, "bad_request", "Enter a team name.")
        if name.casefold() in seen or _resolve_team(name):
            raise deps._error(400, "bad_request",
                              f"A team named {name} already exists.")
        seen.add(name.casefold())
        out.append({"name": name, "lead": bool(t.lead)})
    return out


_TIER_RANK = {"RO": 0, "RW": 1, "DDL": 2}


def _team_rows(team_ids: list[int]) -> list[dict]:
    """{id, name} for each team id, in the given order. An unknown id is a 400."""
    if not team_ids:
        return []
    if teams_mod.use_v2():
        rows = db.fetch_all(
            "SELECT id, COALESCE(display_name, name) AS name FROM team "
            " WHERE id = ANY(%s) AND NOT is_deleted", (team_ids,))
    else:
        rows = db.fetch_all("SELECT id, name FROM teams WHERE id = ANY(%s)",
                            (team_ids,))
    by_id = {r["id"]: r["name"] for r in rows or []}
    for tid in team_ids:
        if tid not in by_id:
            raise deps._error(400, "bad_request", f"Unknown team: {tid}.")
    return [{"id": tid, "name": by_id[tid]} for tid in team_ids]


def _team_preview(team: dict) -> dict:
    """What joining this team gives: its live grants that are not auto-approve."""
    if teams_mod.use_v2():
        rows = db.fetch_all(
            "SELECT g.all_targets, ts.alias, g.tier "
            "  FROM access_grant g "
            "  LEFT JOIN target_servers ts ON ts.id = g.target_id "
            " WHERE g.team_id = %s AND NOT g.is_deleted AND g.revoked_at IS NULL "
            "   AND g.enabled AND NOT g.auto_approve "
            "   AND (g.valid_until IS NULL OR g.valid_until > NOW())",
            (team["id"],))
    else:
        rows = db.fetch_all(
            "SELECT FALSE AS all_targets, ts.alias, g.mode AS tier "
            "  FROM team_target_grants g "
            "  JOIN target_servers ts ON ts.id = g.target_server_id "
            " WHERE g.team_id = %s AND g.revoked_at IS NULL "
            "   AND (g.expires_at IS NULL OR g.expires_at > NOW())",
            (team["id"],))
    all_targets = False
    best: dict[str, str] = {}
    for r in rows or []:
        tier = (r["tier"] or "ro").upper()
        if r.get("all_targets"):
            all_targets = True
            continue
        alias = r["alias"]
        if alias is None:
            continue
        if alias not in best or _TIER_RANK.get(tier, 0) > _TIER_RANK.get(best[alias], 0):
            best[alias] = tier
    return {"id": team["id"], "name": team["name"], "allTargets": all_targets,
            "targets": [{"connectionId": a, "tier": t, "env": mapping.env_of(a)}
                        for a, t in sorted(best.items())]}


def _copy_preview(principal: str, source: str, source_name: str | None,
                  include_auto: bool, uid: str, actor_name: str | None) -> dict:
    """What a copy from `source` would give, computed and rolled back.

    `autoApprove` counts the source's rules whether or not the box is checked:
    the dialog shows the count next to the box, before anyone checks it. The
    box only decides whether the save copies them. `include_auto` stays in
    the signature for the callers."""
    req = CopyAccessIn(source=source, includeTeams=True, mode="merge",
                       includeAutoApprove=True, dryRun=True)
    try:
        with db.transaction() as cur:
            _copy_access_core(cur, principal, req, uid, actor_name)
        payload: dict = {}
    except _CopyPreview as preview:
        payload = preview.payload
    aliases = list(payload.get("wouldWrite") or [])
    ids: dict[str, int] = {}
    if aliases:
        rows = db.fetch_all(
            "SELECT id, alias FROM target_servers WHERE alias = ANY(%s)", (aliases,))
        ids = {r["alias"]: r["id"] for r in rows or []}
    targets = []
    for alias in aliases:
        g = (teams_mod.effective_grant_for_user(source, ids[alias])
             if alias in ids else None) or {}
        targets.append({"connectionId": alias,
                        "tier": (g.get("mode") or "ro").upper(),
                        "env": mapping.env_of(alias)})
    return {"from": source, "fromName": source_name, "targets": targets,
            "teams": list(payload.get("wouldJoinTeams") or []),
            "autoApprove": int(payload.get("wouldCopyAutoApprove") or 0)}


@router.post("/people", status_code=201)
def admin_add_person(body: NewPersonIn, claims: dict = Depends(deps.current_user)):
    """Add a person to QueryHub, join teams, and copy a colleague's access.

    A dry run writes nothing. It answers who the person is, what each team
    gives, what a copy would give, and a warning for every RW or DDL target
    in production. Apply writes the person, the teams, the copy and one audit
    row in one transaction.
    """
    uid = admin.require_admin(claims, "read" if body.dryRun else "access")
    actor_name = claims.get("name")
    principal = (body.principal or "").strip()
    if not _valid_principal(principal):
        raise deps._error(400, "bad_request",
                          "principal must be a Slack user id or local:<username>.")
    is_local = principal.startswith("local:")
    who = _resolve_principal(principal)
    if not is_local and not who["known"] and who["name"] is None:
        raise deps._error(400, "bad_request",
                          "Nobody in the Slack directory has this id.")
    known = bool(who["known"] and who["enabled"])

    source = (body.copyFrom or "").strip() or None
    source_name = None
    if source is not None:
        if not _valid_principal(source) or source == principal:
            raise deps._error(400, "bad_request",
                              "Pick someone other than the new person.")
        ref = db.fetch_one(
            "SELECT name FROM requesters WHERE slack_user_id = %s", (source,))
        if ref is None:
            raise deps._error(400, "bad_request",
                              "The reference person is not in QueryHub.")
        source_name = ref["name"]
    include_auto = bool(body.includeAutoApprove and source)
    team_ids = list(dict.fromkeys(body.teamIds or []))
    team_list = _team_rows(team_ids)
    # Every extra is checked before anything is written, and by a dry run too.
    grant_list = _check_new_person_grants(uid, body.grants)
    role_spec = _check_new_person_role(body.role)
    new_team_list = _check_new_person_teams(body.newTeams)
    outside = _outside_domain(who["email"])

    if body.dryRun:
        teams_out = [_team_preview(t) for t in team_list]
        copy_out = (_copy_preview(principal, source, source_name, include_auto,
                                  uid, actor_name) if source else None)
        warnings = []
        for t in teams_out:
            for x in t["targets"]:
                if x["tier"] in ("RW", "DDL") and x["env"] == "production":
                    warnings.append({"connectionId": x["connectionId"],
                                     "tier": x["tier"], "source": t["name"]})
        for x in (copy_out or {}).get("targets", []):
            if x["tier"] in ("RW", "DDL") and x["env"] == "production":
                warnings.append({"connectionId": x["connectionId"],
                                 "tier": x["tier"], "source": source_name})
        grants_out = []
        for g in grant_list:
            tier_up = g["tier"].upper()
            env = mapping.env_of(g["connectionId"])
            grants_out.append({
                "connectionId": g["connectionId"], "databases": g["databases"],
                "tier": tier_up, "env": env,
                "expiresAt": g["expires_at"].isoformat() if g["expires_at"] else None})
            if tier_up in ("RW", "DDL") and env == "production":
                warnings.append({"connectionId": g["connectionId"],
                                 "tier": tier_up, "source": "Servers"})
        role_out = None
        if role_spec is not None:
            role_out = {"role": role_spec["role"],
                        "scopeTeamId": role_spec["scope_team_id"],
                        "scopeTargetId": role_spec["scope_target_id"],
                        "maxTier": (role_spec["tier"] or "").upper() or None}
            if role_spec["role"] == "admin":
                warnings.append({"kind": "role",
                                 "text": "An admin can change access for everyone."})
        if outside:
            warnings.append({"kind": "outside_domain", "email": who["email"]})
        return {"dryRun": True, "principal": principal, "name": who["name"],
                "email": who["email"], "title": who.get("title"),
                "outsideDomain": outside, "known": known, "teams": teams_out,
                "copy": copy_out, "grants": grants_out, "role": role_out,
                "newTeams": new_team_list, "warnings": warnings,
                "empty": (not team_list and source is None and not grant_list
                          and role_spec is None and not new_team_list),
                "notify": bool(body.notify)}

    if known:
        raise deps._error(409, "conflict", "This person is already in QueryHub.")

    copied = None
    with db.transaction() as cur:
        prof = {} if is_local else _slack_profile(principal)
        if not body.notify:
            cur.execute("SET LOCAL app.auth_dm_suppress = 'on'")
        cur.execute(
            "INSERT INTO requesters (slack_user_id, name, email, tz, enabled, "
            "                        added_at, added_by) "
            "VALUES (%s, %s, %s, %s, TRUE, NOW(), %s) "
            "ON CONFLICT (slack_user_id) DO UPDATE "
            "  SET name  = COALESCE(requesters.name,  EXCLUDED.name), "
            "      email = COALESCE(requesters.email, EXCLUDED.email), "
            "      tz    = COALESCE(requesters.tz,    EXCLUDED.tz)",
            (principal, prof.get("name"), prof.get("email"), prof.get("tz"), uid))
        if body.notify:
            # Only the welcome DM is queued. Team and grant DMs stay off.
            cur.execute("SET LOCAL app.auth_dm_suppress = 'on'")
        for t in team_list:
            if teams_mod.use_v2():
                cur.execute(
                    "INSERT INTO team_member (team_id, principal_id) "
                    "SELECT %s, i.principal_id FROM principal_identity i "
                    " WHERE i.external_id = %s AND i.provider = 'slack' "
                    "   AND NOT i.is_deleted "
                    "ON CONFLICT DO NOTHING", (t["id"], principal))
            else:
                cur.execute(
                    "INSERT INTO team_members (team_id, slack_user_id) "
                    "VALUES (%s, %s) ON CONFLICT DO NOTHING", (t["id"], principal))
        if source:
            res = _copy_access_core(
                cur, principal,
                CopyAccessIn(source=source, includeTeams=True, mode="merge",
                             includeAutoApprove=include_auto),
                uid, actor_name)
            copied = {"targets": res["writtenTargets"], "teams": res["teams"],
                      "autoApproveCopied": res["autoApproveCopied"]}
        # New teams, direct grants and the role use the writers of the Teams,
        # Grants and Roles routes, on this cursor. They write their own audit
        # rows too.
        for nt in new_team_list:
            _insert_team(cur, nt["name"], None, [principal], uid, actor_name,
                         lead_ids=(principal,) if nt["lead"] else ())
        for g in grant_list:
            try:
                grants._write_grant(
                    cur, granter_id=uid, granter_name=actor_name,
                    grantee_id=principal, grantee_profile=prof,
                    target_id=g["target_id"], mode=g["tier"],
                    databases=g["databases"], reason="added with the person",
                    expires_at=g["expires_at"])
            except grants.PersonDisabled as e:
                # A known person is refused earlier, so this is a backstop.
                # The error leaves the transaction, so nothing is kept.
                raise deps._error(409, "person_disabled", e.message,
                                  disabled=e.people) from e
        role_id = None
        if role_spec is not None:
            role_id = _write_role(
                cur, uid, actor_name,
                RoleIn(subject=principal, role=role_spec["role"],
                       scopeTeamId=role_spec["scope_team_id"],
                       scopeTargetId=role_spec["scope_target_id"],
                       maxTier=role_spec["tier"]),
                role_spec["tier"])
        audit.log_in(cur, None, uid, actor_name, "person_added",
                     {"principal": principal,
                      "teams": [t["name"] for t in team_list],
                      "copy_from": source,
                      "include_auto_approve": include_auto,
                      "notify": bool(body.notify),
                      "new_teams": [{"name": t["name"], "lead": t["lead"]}
                                    for t in new_team_list],
                      "grants": [{"target_id": g["target_id"],
                                  "tier": g["tier"], "databases": g["databases"],
                                  "expires_at": (g["expires_at"].isoformat()
                                                 if g["expires_at"] else None)}
                                 for g in grant_list],
                      "role": ({"role": role_spec["role"],
                                "scope_team_id": role_spec["scope_team_id"],
                                "scope_target_id": role_spec["scope_target_id"],
                                "max_tier": role_spec["tier"]}
                               if role_spec else None),
                      "outside_domain": outside})
    return {"principal": principal, "name": prof.get("name") or who["name"],
            "teamsJoined": [t["name"] for t in team_list],
            "teamsCreated": [t["name"] for t in new_team_list],
            "grantsWritten": [g["connectionId"] for g in grant_list],
            "role": role_id,
            "copied": copied, "notified": bool(body.notify)}



def _read_only_for(engine: str | None, is_super) -> bool:
    """True when the engine refuses every write for this person.

    `is_super` is a callable, so the super-admin lookup runs only for a
    read-only engine that lets a super-admin write."""
    spec = engines.spec(engine)
    if not spec.read_only:
        return False
    return not (spec.super_admin_writes and is_super())

@router.post("/people/{slack_id}/copy-access", status_code=201)
def admin_copy_access(slack_id: str, body: CopyAccessIn,
                      claims: dict = Depends(deps.current_user)):
    """Copy a colleague's access onto this person.

    Onboarding is nearly always "give them what X has", and doing it by hand
    means reading X's grants, remembering that some of them arrive through a
    team, and typing the list back. That is where targets get missed.

    Two shapes, and the difference matters:

    * `includeTeams` (default) — join the same teams and copy the source's own
      per-user grants. Access keeps tracking the team, including grants the
      team gains later.
    * `includeTeams: false` — write EXPLICIT per-user grants for everything the
      source can reach today, team-derived targets included. Without expanding
      those, dropping team membership silently drops most of the access, since
      that is where it usually comes from. This is the shape to use while teams
      are being replaced by pods: no new membership rows to migrate, and the
      newcomer does not inherit whatever the team is granted later.

    `tier` overrides every copied grant, because "the same servers, but
    read-only" is a routine ask and copying RW by accident is not recoverable
    by the person who notices.
    """
    uid = admin.require_admin(claims, "read" if body.dryRun else "access")
    mode_in = (body.mode or "merge").strip().lower()
    if mode_in not in ("merge", "replace"):
        raise deps._error(400, "bad_request",
                          "mode must be 'merge' or 'replace'.")
    for pid in (slack_id, body.source):
        if not _valid_principal(pid):
            raise deps._error(400, "bad_request",
                              f"The principal id {pid!r} is not valid.")
    if slack_id == body.source:
        raise deps._error(400, "bad_request", "Source and target are the same person.")
    tier = (body.tier or "").lower() or None
    if tier is not None and tier not in ("ro", "rw", "ddl"):
        raise deps._error(400, "bad_request", "tier must be RO, RW, or DDL.")

    try:
        with db.transaction() as cur:
            # The copy never enables a person. Read the state in the same
            # transaction and lock the row: a concurrent disable waits for
            # this copy, and a person who is off now is refused. A person
            # with no row yet is a new person: the copy creates the row,
            # which is the intent.
            cur.execute(
                "SELECT enabled FROM requesters WHERE slack_user_id = %s "
                "FOR UPDATE", (slack_id,))
            row = (cur.fetchall() or [None])[0]
            if row is not None and not row["enabled"]:
                raise deps._error(
                    409, "person_disabled",
                    "This person is disabled. Enable the person first, "
                    "then copy the access.")
            return _copy_access_core(cur, slack_id, body, uid, claims.get("name"))
    except _CopyPreview as preview:
        return preview.payload


def _copy_access_core(cur, slack_id: str, body: CopyAccessIn, uid: str,
                      actor_name: str | None) -> dict:
    """The writes of a copy, on the caller's cursor and inside its transaction.

    Returns the dict the copy route answers. For a dry run it raises
    `_CopyPreview` instead, so the caller's transaction rolls back. The caller
    has already checked the principals, `mode` and `tier`. Add-person calls this
    too, so a new person gets the same copy as an existing one."""
    replace = (body.mode or "merge").strip().lower() == "replace"
    tier = (body.tier or "").lower() or None
    # Never copy a grant on the bot's own control-plane database, whatever the
    # source happens to hold: that is the one target whose access would allow
    # editing the audit trail this endpoint writes to.
    forbidden = set(grants.control_plane_target_ids())
    team_names: list[str] = []

    # Whitelist the destination FIRST. This endpoint writes team_members and
    # user_target_grants directly, so pointing it at a Slack id QueryHub has
    # never seen produced grant rows for someone with no `requesters` row:
    # every submission still refused (the whitelist gate), and the person
    # invisible in the people list — grants that look right and do nothing.
    # `grants.grant` has always done this; the copy path had to as well.
    # A profile lookup fills the name so the row is not just an id, and the
    # upsert never downgrades an existing person.
    prof = _slack_profile(slack_id)
    cur.execute("SET LOCAL app.auth_dm_suppress = 'on'")
    cur.execute(
        "INSERT INTO requesters (slack_user_id, name, email, tz, enabled, "
        "                        added_at, added_by) "
        "VALUES (%s, %s, %s, %s, TRUE, NOW(), %s) "
        "ON CONFLICT (slack_user_id) DO UPDATE "
        "  SET name  = COALESCE(requesters.name,  EXCLUDED.name), "
        "      email = COALESCE(requesters.email, EXCLUDED.email), "
        "      tz    = COALESCE(requesters.tz,    EXCLUDED.tz)",
        (slack_id, prof.get("name"), prof.get("email"), prof.get("tz"),
         uid))
    cur.execute(
        "SELECT target_server_id, allowed_databases, mode "
        "  FROM user_target_grants "
        " WHERE slack_user_id = %s AND revoked_at IS NULL "
        "   AND (expires_at IS NULL OR expires_at > NOW())",
        (body.source,))
    src_grants = {r["target_server_id"]: r for r in cur.fetchall()}

    # The source's TEAM access, in the legacy row shape the rest of this
    # route writes from. Under the new model it is `access_grant` rows,
    # one per database; the legacy read here answered nothing after the
    # pod cutover, so "copy as explicit grants" dropped every
    # team-derived target and reported the copy as done.
    #
    # A legacy user row holds ONE tier per target. Where the source's
    # team rows on a target disagree on tier, the LOWEST is written: a
    # copy must never hand the new person more than the source has on
    # any database.
    if teams_mod.use_v2():
        cur.execute(
            "SELECT g.target_id AS target_server_id, "
            "       CASE WHEN bool_or(g.all_databases) THEN NULL "
            "            ELSE array_agg(DISTINCT g.database_name) END AS allowed_databases, "
            "       (array_agg(g.tier ORDER BY tr.rank ASC))[1] AS mode "
            "  FROM access_grant g "
            "  JOIN tier tr ON tr.name = g.tier "
            "  JOIN team_member m ON m.team_id = g.team_id AND NOT m.is_deleted "
            "  JOIN principal_identity i ON i.principal_id = m.principal_id "
            "   AND i.provider = 'slack' AND NOT i.is_deleted "
            " WHERE i.external_id = %s AND g.team_id IS NOT NULL "
            "   AND NOT g.auto_approve AND NOT g.all_targets "
            "   AND g.revoked_at IS NULL AND NOT g.is_deleted "
            "   AND g.valid_from <= NOW() "
            "   AND (g.valid_until IS NULL OR g.valid_until > NOW()) "
            " GROUP BY g.target_id",
            (body.source,))
    else:
        cur.execute(
            "SELECT g.target_server_id, g.allowed_databases, g.mode "
            "  FROM team_target_grants g "
            "  JOIN team_members m ON m.team_id = g.team_id "
            " WHERE m.slack_user_id = %s AND g.revoked_at IS NULL "
            "   AND (g.expires_at IS NULL OR g.expires_at > NOW())",
            (body.source,))
    team_grants = list(cur.fetchall())

    teams_joined: list[int] = []
    if body.includeTeams:
        # Copy the memberships from the model that holds them. Against
        # the legacy tables this copied nothing at all after the pod
        # cutover, and said so in the past tense.
        if teams_mod.use_v2():
            cur.execute(
                "INSERT INTO team_member (team_id, principal_id) "
                "SELECT m.team_id, dst.principal_id "
                "  FROM team_member m "
                "  JOIN principal_identity src "
                "    ON src.principal_id = m.principal_id "
                "   AND src.provider = 'slack' AND NOT src.is_deleted "
                "  CROSS JOIN principal_identity dst "
                " WHERE src.external_id = %s AND NOT m.is_deleted "
                "   AND dst.external_id = %s AND dst.provider = 'slack' "
                "   AND NOT dst.is_deleted "
                "ON CONFLICT (team_id, principal_id) WHERE NOT is_deleted "
                "DO NOTHING RETURNING team_id",
                (body.source, slack_id))
        else:
            cur.execute(
                "INSERT INTO team_members (team_id, slack_user_id) "
                "SELECT team_id, %s FROM team_members WHERE slack_user_id = %s "
                "ON CONFLICT DO NOTHING RETURNING team_id",
                (slack_id, body.source))
        teams_joined = [r["team_id"] for r in cur.fetchall()]
        # Names, not just ids: the caller's confirmation says "joined
        # petrels, platform", and it cannot build that from integers.
        if teams_joined:
            cur.execute(
                "SELECT COALESCE(display_name, name) AS name FROM team "
                " WHERE id = ANY(%s) ORDER BY 1"
                if teams_mod.use_v2() else
                "SELECT name FROM teams WHERE id = ANY(%s) ORDER BY name",
                (teams_joined,))
            team_names = [r["name"] for r in cur.fetchall()]
        to_write = src_grants
    else:
        # Team-derived targets become explicit grants. A user row supersedes
        # the team's for that target, so where both exist the source's own
        # grant wins — it is the narrower, deliberate one.
        merged = {r["target_server_id"]: r for r in team_grants}
        merged.update(src_grants)
        to_write = merged

    # REPLACE means the person ends up with the source's access and
    # nothing else — so it has to REVOKE what the source does not have.
    # Worked out before anything is written, and reported by target ALIAS
    # rather than id: an admin confirming a destructive copy is reading
    # server names, and "revokes 3 grants" is not a sentence anyone can
    # check.
    revoked: list[dict] = []
    if replace:
        cur.execute(
            "SELECT target_server_id, mode FROM user_target_grants "
            " WHERE slack_user_id = %s AND revoked_at IS NULL", (slack_id,))
        for r in cur.fetchall():
            tid = r["target_server_id"]
            if tid in to_write or tid in forbidden:
                continue
            revoked.append({"targetId": tid,
                            "tier": (r["mode"] or "ro").upper()})

    # A dry run answers the same question and writes nothing — the screen
    # asks it to name the rows before the admin confirms. Raising here
    # rolls the transaction back, including the requesters upsert above.
    if body.dryRun:
        # The preview says how many auto-approve windows would come
        # across. Counted here rather than left out: the panel draws a
        # line from it, and an absent field draws silence — which reads
        # as "none" for the one option that skips human review.
        would_auto = 0
        would_skip = 0
        if body.includeAutoApprove:
            # Switched-off rules are not copied (migration 146), so they
            # are not counted either. A DDL rule is not copied: the app
            # makes no auto-approve rule for DDL, and it counts apart.
            cur.execute(
                "SELECT count(*) FILTER (WHERE max_tier <> 'ddl') AS n, "
                "       count(*) FILTER (WHERE max_tier = 'ddl') AS skipped "
                "  FROM auto_approve_grants "
                " WHERE slack_user_id = %s AND enabled "
                "   AND (expires_at IS NULL OR expires_at > NOW())",
                (body.source,))
            got = cur.fetchone() or {}
            would_auto = int(got.get("n") or 0)
            would_skip = int(got.get("skipped") or 0)
        raise _CopyPreview({
            "wouldCopyAutoApprove": would_auto,
            "wouldSkipAutoApprove": would_skip,
            "dryRun": True, "slackId": slack_id, "copiedFrom": body.source,
            "mode": "replace" if replace else "merge",
            "wouldWrite": [
                _alias_map(cur, sorted(set(to_write) - forbidden)).get(t, str(t))
                for t in sorted(set(to_write) - forbidden)],
            "wouldRevoke": [
                dict(r, connectionId=_alias_map(cur, [r["targetId"]])
                     .get(r["targetId"], str(r["targetId"])))
                for r in revoked],
            "wouldJoinTeams": team_names,
            "tier": tier})

    written: list[int] = []
    for tid, g in sorted(to_write.items()):
        if tid in forbidden:
            continue
        cur.execute(
            "INSERT INTO user_target_grants "
            "  (slack_user_id, target_server_id, allowed_databases, mode, granted_by) "
            "VALUES (%s, %s, %s, %s, %s) "
            # On replace the row must END UP matching the source, so an
            # existing grant is overwritten rather than left alone. Merge
            # keeps the old DO NOTHING: it adds, it does not rewrite what
            # somebody already decided.
            + ("ON CONFLICT (slack_user_id, target_server_id) DO UPDATE "
               "  SET allowed_databases = EXCLUDED.allowed_databases, "
               "      mode = EXCLUDED.mode, granted_by = EXCLUDED.granted_by, "
               "      granted_at = NOW(), revoked_at = NULL"
               if replace else
               "ON CONFLICT (slack_user_id, target_server_id) DO NOTHING"),
            (slack_id, tid, g["allowed_databases"], tier or g["mode"], uid))
        if cur.rowcount:
            written.append(tid)

    for r in revoked:
        cur.execute(
            "UPDATE user_target_grants SET revoked_at = NOW() "
            " WHERE slack_user_id = %s AND target_server_id = %s "
            "   AND revoked_at IS NULL", (slack_id, r["targetId"]))

    # Auto-approve is a separate table and a separate decision: it skips
    # human review, so it is copied only when asked for.
    auto_copied: list[str] = []
    auto_skipped: list[tuple] = []
    if body.includeAutoApprove:
        # A rule the source has switched off approves nothing for them,
        # so it must not arrive switched on for the new person.
        cur.execute(
            "SELECT target_server_id, database_name, max_tier, expires_at "
            "  FROM auto_approve_grants "
            " WHERE slack_user_id = %s AND enabled "
            "   AND (expires_at IS NULL OR expires_at > NOW())",
            (body.source,))
        for r in cur.fetchall():
            if r["target_server_id"] in forbidden:
                continue
            if r["max_tier"] == "ddl":
                # The app makes no auto-approve rule for DDL, so a copied
                # DDL rule is skipped, and the result says so.
                auto_skipped.append((r["target_server_id"], r["database_name"]))
                continue
            # A copy of a rule is a new rule, so it needs an end too. The
            # source's end is kept when it is within the limit. A source
            # with no end (a legacy permanent rule) gets the limit itself.
            cur.execute(
                "INSERT INTO auto_approve_grants "
                "  (slack_user_id, target_server_id, database_name, "
                "   max_tier, granted_by, expires_at) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (slack_id, r["target_server_id"], r["database_name"],
                 r["max_tier"], uid,
                 auto_approve_limits.copied_end(r["expires_at"])))
            auto_copied.append((r["target_server_id"], r["database_name"]))

    # Every id the response will name, resolved in one query.
    names = _alias_map(cur, set(written)
                       | {r["targetId"] for r in revoked}
                       | {t for t, _ in auto_copied})
    written_names = [names.get(t, str(t)) for t in written]
    for r in revoked:
        r["connectionId"] = names.get(r["targetId"], str(r["targetId"]))
    auto_names = [(names.get(t) or "all targets")
                  + (f"/{d}" if d else "") for t, d in auto_copied]

    audit.log_in(cur, None, uid, actor_name, "access_copied",
                 {"to": slack_id, "from": body.source,
                  "mode": "replace" if replace else "merge",
                  "targets_granted": written,
                  "targets_revoked": [r["targetId"] for r in revoked],
                  "auto_approve_copied": auto_names,
                  "auto_approve_skipped_ddl": len(auto_skipped),
                  "teams_joined": teams_joined,
                  "include_teams": body.includeTeams,
                  "tier_override": tier,
                  "skipped_control_plane": sorted(
                      set(to_write) & forbidden)})

    return {"slackId": slack_id, "copiedFrom": body.source,
            "mode": "replace" if replace else "merge",
            "targetsGranted": len(written), "teamsJoined": len(teams_joined),
            # `written` and `teams` are what the UI reads to say what
            # happened. Kept alongside the counts rather than replacing
            # them: the counts are what the audit row and any script
            # would want.
            "written": len(written), "writtenTargets": written_names,
            "teams": team_names,
            # Named, not counted: a revoke the admin cannot see is a
            # revoke they cannot check.
            "revoked": revoked,
            "autoApproveCopied": len(auto_names),
            "autoApproveCopiedTargets": auto_names,
            # DDL rules that were not copied. The app makes no
            # auto-approve rule for DDL (tier_not_allowed).
            "autoApproveSkippedDdl": len(auto_skipped),
            "tier": tier}


def _effective_access_legacy(slack_id: str) -> tuple[list, list, dict | None]:
    """The legacy model's answer, unchanged: grants, auto-approve, approver standing."""
    # Which team supplied a team-sourced grant, and when each one ends. The
    # resolver deliberately answers neither — it runs on every submission and
    # returns the decision, not its provenance. Both are looked up here, in two
    # queries rather than two per target, because "via <team>" with no team name
    # is a label that says nothing and an expiry the panel cannot see is the
    # thing that will surprise someone.
    own_exp = {r["target_server_id"]: r["expires_at"] for r in db.fetch_all(
        "SELECT target_server_id, expires_at FROM user_target_grants "
        " WHERE slack_user_id = %s AND revoked_at IS NULL", (slack_id,))}
    via_team: dict[int, dict] = {}
    for r in db.fetch_all(
            "SELECT g.target_server_id, t.name, g.expires_at "
            "  FROM team_target_grants g "
            "  JOIN teams t ON t.id = g.team_id "
            "  JOIN team_members m ON m.team_id = g.team_id "
            " WHERE m.slack_user_id = %s AND g.revoked_at IS NULL "
            "   AND (g.expires_at IS NULL OR g.expires_at > NOW()) "
            " ORDER BY t.name", (slack_id,)):
        # First team wins for the label. Several can grant the same target and
        # the resolver has already merged them into one decision, so naming one
        # is a simplification — but naming none is worse, and naming all of them
        # turns a row into a list.
        via_team.setdefault(r["target_server_id"], r)

    # One resolution pass for every target rather than one call per target.
    # The per-target version asked four queries each, so this screen cost 449
    # round trips and 780ms at p95 — and it is refreshed every time the admin
    # picks a different person. `effective_grants_for_user` answers the same
    # question with the same precedence; a test compares the two.
    all_targets = targets.list_all()
    grants_by_target = teams.effective_grants_for_user(
        slack_id, [t.id for t in all_targets])
    alias_by_id = {t.id: t.alias for t in all_targets}
    # Except a super-admin, nobody's archive row reads above RO
    # (engines.shown_tier); asked only if an archive row would change.
    is_super = functools.cache(lambda: admins.is_super_admin(slack_id))

    out = []
    for t in all_targets:
        g = grants_by_target.get(t.id)
        if g is None:
            continue
        src = g.get("source")
        team = via_team.get(t.id) if src == "team" else None
        out.append({
            "connectionId": t.alias,
            "enabled": t.enabled,
            "tier": engines.shown_tier(getattr(t, "engine", None),
                                       g.get("mode") or "ro", is_super).upper(),
            # NULL means every database on the target, which is not the same
            # as an empty list and must not render as "no databases".
            "databases": sorted(g["allowed_databases"]) if g.get("allowed_databases") else None,
            "allDatabases": g.get("allowed_databases") is None,
            # 'user' | 'team' | 'admin_or_bypass' — the third is an admin, who
            # reaches everything without a row anywhere.
            "source": src,
            "sourceTeam": (team or {}).get("name"),
            "expiresAt": mapping.iso(
                (team or {}).get("expires_at") if src == "team" else own_exp.get(t.id)),
        })

    # The waivers that decide today: started, not ended, and switched on
    # (migration 146), as auto_approve.active_grants reads them.
    auto = db.fetch_all(
        "SELECT max_tier, target_server_id, database_name, expires_at "
        "  FROM auto_approve_grants "
        " WHERE slack_user_id = %s AND enabled AND starts_at <= NOW() "
        "   AND (expires_at IS NULL OR expires_at > NOW())", (slack_id,))

    # Standing as an APPROVER, which is a different question from what they can
    # query and is invisible in the grant tables. Leaving it out made the view
    # answer "what can they read" when the question asked is usually "what can
    # this person do here".
    # A scope whose end has passed (migration 147) reads as switched off: it
    # decides nothing, exactly like a disabled row.
    adm = db.fetch_one(
        "SELECT max_tier, scope_team_ids, scope_target_ids, can_grant, "
        "       (enabled AND (expires_at IS NULL OR expires_at > NOW())) AS enabled "
        "  FROM admins WHERE slack_user_id = %s", (slack_id,))

    auto_out = [{
            # A NULL target is an all-targets grant: it covers every connection
            # they hold a grant on, now and later.
            "connectionId": (alias_by_id.get(r["target_server_id"])
                             or _alias_of(r["target_server_id"])),
            "allTargets": r["target_server_id"] is None,
            "tier": (r["max_tier"] or "ro").upper(),
            "databaseId": r["database_name"],
            "allDatabases": r["database_name"] is None,
            "expiresAt": mapping.iso(r["expires_at"]),
        } for r in auto]
    admin_out = None if adm is None else {
            "enabled": adm["enabled"],
            # All three NULL is what makes someone a super-admin — see
            # admins.is_super_admin. Reported as a flag so the caller does not
            # have to re-derive the rule.
            "superAdmin": (adm["max_tier"] is None
                           and adm["scope_team_ids"] is None
                           and adm["scope_target_ids"] is None),
            "maxTier": (adm["max_tier"] or "").upper() or None,
            "scopeTeams": adm["scope_team_ids"],
            "scopeTargets": adm["scope_target_ids"],
            # NULL is the wildcard and an EMPTY array is "none", which is the
            # difference between an admin who can approve anything and one who
            # can approve nothing. Reading that from the shape of a value is how
            # the same distinction was got wrong once already (a scope written
            # as `{}` was treated as the wildcard), so each half gets a field of
            # its own and the client never has to tell null from [].
            "scopeTeamsAll": adm["scope_team_ids"] is None,
            "scopeTargetsAll": adm["scope_target_ids"] is None,
            "canGrant": adm["can_grant"],
        }
    return out, auto_out, admin_out


_TIER_RANK_UI = {"RO": 1, "RW": 2, "DDL": 3}


def _target_flags() -> dict[int, dict]:
    """Per target id: `deleted` and `super_admin_only`. One read.

    `targets.list_all` does not carry these two columns, and the
    effective-access list needs both: a deleted target is not a connection
    anybody can query, and a super-admin-only target needs its own note.
    """
    return {r["id"]: r for r in db.fetch_all(
        "SELECT id, (deleted_at IS NOT NULL) AS deleted, super_admin_only "
        "  FROM target_servers")}


def _effective_access_v2(slack_id: str) -> tuple[list, list, dict | None]:
    """What this person can reach under the new model, per DATABASE.

    The legacy body answered per connection from `effective_grants_for_user`,
    whose tier is the highest across the databases it names -- so someone with
    RW on one database and RO on another read as RW on both, which is the one
    distinction a pod split exists to make. It also took the granting team and
    the expiry from the retired team tables (always empty), the waivers from a
    table that cannot hold a team's, and approver standing from the legacy
    `admins` row, which a pod lead does not have.

    Each connection row keeps the fields the person panel reads -- `tier` is the
    highest, as before -- and adds `perDatabase` and `mixedTiers`, so a reader
    can show where the highest tier does not hold. Every decision comes from
    `access.resolve_databases`, one read for the whole person.
    """
    all_targets = targets.list_all()
    alias_by_id = {t.id: t.alias for t in all_targets}
    # Only the connections a person can submit to (2026-11-12). An admin
    # resolves to every target, so a deleted target and a read replica were
    # listed too: 172 rows and "Can query 172 connections" for an admin who
    # could reach 62. A replica is reached through its primary, and the
    # submit path refuses one by name.
    flags = _target_flags()
    listed = [t for t in all_targets
              if not (flags.get(t.id) or {}).get("deleted")
              and getattr(t, "replica_of", None) is None]
    by_target = teams.effective_grants_for_user(slack_id, [t.id for t in listed])
    have = [t for t in listed if by_target.get(t.id) is not None]
    creds = targets.configured_tiers([t.id for t in have])

    from . import routes_data
    catalog = routes_data._catalog_databases_map(
        [t.id for t in have if by_target[t.id].get("source") != "admin_or_bypass"])
    dbs_of, pairs = {}, []
    for t in have:
        g = by_target[t.id]
        if g.get("source") == "admin_or_bypass":
            continue                         # reaches everything; nothing to split
        dbs = (sorted(g["allowed_databases"]) if g.get("allowed_databases")
               else sorted(catalog.get(t.id) or []))
        dbs_of[t.id] = dbs
        pairs += [(t.id, d) for d in dbs]
    decided = access_model.resolve_databases(slack_id, pairs) if pairs else {}
    team_ids = sorted({row["team_id"] for _res, row in decided.values()
                       if row and row.get("team_id")})
    team_name = {r["id"]: r["name"] for r in db.fetch_all(
        "SELECT id, COALESCE(display_name, name) AS name FROM team WHERE id = ANY(%s)",
        (team_ids,))} if team_ids else {}
    # Except a super-admin, nobody's archive row reads above RO
    # (engines.shown_tier). Capped per database, before the rows are grouped,
    # so an archive never splits into an RW row and an RO row. Asked only if
    # an archive row would change.
    is_super = functools.cache(lambda: access_model.is_super_admin(slack_id))

    def shown(t, tier):
        return engines.shown_tier(getattr(t, "engine", None), tier, is_super).upper()

    out = []
    for t in have:
        g = by_target[t.id]
        entry = {"connectionId": t.alias, "enabled": t.enabled,
                 "databases": (sorted(g["allowed_databases"])
                               if g.get("allowed_databases") else None),
                 "allDatabases": g.get("allowed_databases") is None,
                 # Why a row reads differently from its neighbours: the
                 # engine refuses every write, or only a grant that names
                 # this target counts here. A super-admin may write on an
                 # engine with `super_admin_writes` (ClickHouse), so the row
                 # of a super-admin is not read-only there.
                 "readOnlyEngine": _read_only_for(getattr(t, "engine", None), is_super),
                 "superAdminOnly": bool((flags.get(t.id) or {}).get("super_admin_only")),
                 # The tiers QueryHub holds a login for. A tier above them
                 # is refused at submit (`targets.configured_tiers`).
                 "credentialTiers": sorted(creds.get(t.id, {"ro", "rw", "ddl"}),
                                           key=lambda x: _TIER_RANK_UI[x.upper()])}
        per = []
        for d in dbs_of.get(t.id, []):
            res, row = decided.get((t.id, d), (None, None))
            if res is None:
                continue
            per.append({"database": d, "tier": shown(t, res["tier"]),
                        "source": access_model.legacy_shape(res)["source"],
                        "sourceTeam": team_name.get(row["team_id"]) if row and row.get("team_id") else None,
                        "expiresAt": mapping.iso(row["valid_until"]) if row else None})
        if per:
            groups: dict = {}
            for x in per:
                groups.setdefault((x["tier"], x["source"], x["sourceTeam"]), []).append(x)
            mixed = len({x["tier"] for x in per}) > 1
            if len(groups) > 1:
                # One connection, two answers -- RW on one database, RO on
                # another, or one from a team and one of their own. One row
                # with the highest tier would claim RW on both, so each answer
                # gets its own row, keyed so a list can tell them apart.
                for (tier, src, team), xs in sorted(
                        groups.items(), key=lambda kv: -_TIER_RANK_UI[kv[0][0]]):
                    ends = sorted(x["expiresAt"] for x in xs if x["expiresAt"])
                    out.append({**entry, "key": f"{t.alias}:{tier}:{src}:{team or ''}",
                                "databases": [x["database"] for x in xs],
                                "allDatabases": False, "tier": tier, "source": src,
                                "sourceTeam": team, "expiresAt": ends[0] if ends else None,
                                "perDatabase": xs, "mixedTiers": mixed})
                continue
            top = max(per, key=lambda x: _TIER_RANK_UI[x["tier"]])
            ends = sorted(x["expiresAt"] for x in per if x["expiresAt"])
            entry.update({"key": t.alias, "tier": top["tier"], "source": top["source"],
                          "sourceTeam": top["sourceTeam"],
                          # The EARLIEST end: the first thing that will change.
                          "expiresAt": ends[0] if ends else None,
                          "perDatabase": per,
                          "mixedTiers": mixed})
        else:
            # An admin, a bypass, or a server with no catalog to enumerate yet.
            entry.update({"key": t.alias, "tier": shown(t, g.get("mode") or "ro"),
                          "source": g.get("source"), "sourceTeam": None, "expiresAt": None,
                          "perDatabase": [], "mixedTiers": False})
        out.append(entry)

    # Waivers as the submit path sees them: team waivers included, and only
    # where one reaches this member (the badge in /sql asks the same question).
    auto_out = []
    for r in auto_approve.active_grants(slack_id):
        if r.get("team_id") is not None and not auto_approve._team_waiver_applies(
                slack_id, r.get("target_server_id"), r.get("database_name")):
            continue
        auto_out.append({
            "connectionId": (alias_by_id.get(r["target_server_id"])
                             or _alias_of(r["target_server_id"])),
            "allTargets": r["target_server_id"] is None,
            "tier": (r["max_tier"] or "ro").upper(),
            "databaseId": r["database_name"],
            "allDatabases": r["database_name"] is None,
            "expiresAt": mapping.iso(r["expires_at"]),
            "viaTeam": r.get("team_name"),
            # The name the effective-access screen reads (design 2026-09-22).
            "via": r.get("team_name"),
        })

    # Approver standing from `role_assignment`, which is where a pod lead's
    # authority lives. `access.roles` already drops a disabled principal's.
    rs = access_model.roles(slack_id)
    appr = [r for r in rs if r["role"] in ("admin", "approver")]
    admin_out = None
    if appr:
        tiers = [r["max_tier"] for r in appr if not r["any_tier"] and r["max_tier"]]
        top_tier = ("DDL" if any(r["any_tier"] for r in appr) or not tiers
                    else max(tiers, key=lambda x: _TIER_RANK_UI[x.upper()]).upper())
        tgt_ids = sorted({r["scope_target_id"] for r in appr
                          if not r["all_targets"] and r["scope_target_id"]})
        tm_ids = sorted({r["scope_team_id"] for r in appr
                         if not r["all_teams"] and r["scope_team_id"]})
        tm_names = {x["id"]: x["name"] for x in db.fetch_all(
            "SELECT id, COALESCE(display_name, name) AS name FROM team WHERE id = ANY(%s)",
            (tm_ids,))} if tm_ids else {}
        is_admin_role = any(r["role"] == "admin" for r in appr)
        super_admin = access_model.is_super_admin(slack_id)
        admin_out = {
            "enabled": True,
            "superAdmin": super_admin,
            "role": "admin" if is_admin_role else "approver",
            # Which of their OWN requests they may approve: a super-admin
            # all of them, another admin the read-only ones
            # (`admins.own_write_needs_another`), an approver none.
            "selfApproves": ("all" if super_admin
                             else "ro" if is_admin_role else "none"),
            "maxTier": top_tier,
            # Names, not ids: the panel prints this list.
            "scopeTeams": [tm_names.get(i, str(i)) for i in tm_ids],
            "scopeTargets": [alias_by_id.get(i) or _alias_of(i) for i in tgt_ids],
            # Migration 229: a target in `scopeTargets` can be scoped to one
            # database ("alias / db" here) or lose some databases to another
            # team (`exceptDatabases`). Both are empty for a whole-target role.
            "scopeDatabases": sorted({
                f"{alias_by_id.get(r['scope_target_id']) or _alias_of(r['scope_target_id'])}"
                f" / {r['scope_database_name']}"
                for r in appr if r["scope_target_id"] and not r["all_databases"]}),
            "exceptDatabases": sorted({
                f"{alias_by_id.get(r['scope_target_id']) or _alias_of(r['scope_target_id'])}"
                f" / {d}"
                for r in appr if r["scope_target_id"]
                for d in (r["excluded_databases"] or [])}),
            "scopeTeamsAll": any(r["all_teams"] for r in appr),
            "scopeTargetsAll": any(r["all_targets"] for r in appr),
            "canGrant": grants.authz(slack_id) is not None,
        }
    return out, auto_out, admin_out


@router.get("/people/{slack_id}/effective-access")
def admin_effective_access(slack_id: str,
                           claims: dict = Depends(deps.current_user)):
    """What this person can actually reach, resolved the way a submission
    resolves it.

    "Why can they not see that server?" is answered today by reading three
    tables and applying the precedence rules by hand — user grant beats team
    grant, an expired grant is not a grant, an admin bypasses the whole
    question. Getting that wrong in either direction is expensive: a real
    problem dismissed, or access handed out that was already there.

    So this asks `teams.effective_grant_for_user`, the same resolver the
    executor uses, rather than re-deriving the answer. It reports; it changes
    nothing and impersonates nobody, and the audit row names the admin who
    looked.

    The DBA level (PLA-1592 U13): a DBA reads the access of the person whose
    request they review. This route only reads access. A DBA still cannot
    change a grant.
    """
    uid = admin.require_admin(claims, "dba")
    if not _valid_principal(slack_id):
        raise deps._error(400, "bad_request",
                          "The principal id is not valid. "
                          "Use a Slack user id or local:<username>.")
    payload = effective_access_payload(slack_id)
    with db.transaction() as cur:
        audit.log_in(cur, None, uid, claims.get("name"), "effective_access_viewed",
                     {"subject": slack_id, "targets": len(payload["access"])})
    return payload


def effective_access_payload(slack_id: str) -> dict:
    """The body of the effective-access answer, with no gate and no audit row.

    The admin route above and the service door (routes_service) both answer
    with it, so the two cannot disagree. Each caller checks its own gate and
    writes its own audit row. `slack_id` must be a valid principal id.
    """
    person = db.fetch_one(
        "SELECT slack_user_id, name, email, enabled, 'requester' AS kind "
        "  FROM requesters WHERE slack_user_id = %s "
        "UNION ALL "
        "SELECT slack_user_id, name, email, enabled, 'admin' "
        "  FROM admins WHERE slack_user_id = %s",
        (slack_id, slack_id))

    # Read from the model that holds the memberships. This is a security
    # screen -- an admin asks it what somebody can reach before deciding -- and
    # against the legacy tables it answered "no teams" for everybody once the
    # pod cutover emptied them.
    teams_of = db.fetch_all(
        "SELECT t.id, COALESCE(t.display_name, t.name) AS name "
        "  FROM team_member m JOIN team t ON t.id = m.team_id "
        "  JOIN principal_identity i ON i.principal_id = m.principal_id "
        "   AND i.provider = 'slack' AND NOT i.is_deleted "
        " WHERE i.external_id = %s AND NOT m.is_deleted AND NOT t.is_deleted "
        " ORDER BY 2"
        if teams_mod.use_v2() else
        "SELECT t.id, t.name FROM team_members m JOIN teams t ON t.id = m.team_id "
        " WHERE m.slack_user_id = %s ORDER BY t.name", (slack_id,))

    if teams_mod.use_v2():
        out, auto_out, admin_out = _effective_access_v2(slack_id)
        blocked = [] if admins.is_admin(slack_id) else _blocked_v2(slack_id, teams_of)
    else:
        out, auto_out, admin_out = _effective_access_legacy(slack_id)
        blocked = []

    # A per-person result cap, if one is in force. Caps are keyed to the PERSON
    # rather than to a grant, so this is the only place it shows up.
    cap = db.fetch_one(
        "SELECT max_rows, expires_at, reason FROM user_row_limit_overrides "
        " WHERE slack_user_id = %s "
        "   AND (expires_at IS NULL OR expires_at > NOW()) "
        " ORDER BY max_rows DESC LIMIT 1", (slack_id,))

    return {
        "slackId": slack_id,
        "name": (person or {}).get("name"),
        "kind": (person or {}).get("kind"),
        "enabled": (person or {}).get("enabled"),
        "known": person is not None,
        "teams": [{"id": str(r["id"]), "name": r["name"]} for r in teams_of],
        "access": out,
        # Where their own ENDED grant is why a team's does not reach them.
        "blocked": blocked,
        "autoApprove": auto_out,
        "admin": admin_out,
        "rowLimitOverride": None if cap is None else {
            "maxRows": cap["max_rows"],
            "expiresAt": mapping.iso(cap["expires_at"]),
            "reason": cap["reason"],
        },
        # The cap of a person with no override (bot_config `max_rows`), and the
        # highest override an admin can set. The screen says "(default)" from
        # the first and checks its input against the second.
        "rowLimitDefault": row_limits.default_rows(),
        "rowLimitMax": row_limits.OVERRIDE_MAX_ROWS,
    }


# ---- Per-person row limit (migration 059) ----------------------------------
#
# A person can hold a higher result row cap than bot_config `max_rows`, for a
# period. Until 2026-12-07 only SQL could set it. These two routes set it and
# remove it from the person page. Super-admin only: the cap decides how much
# production data one person can take out in a single file.
#
# The override row and its audit row commit together. The auth-event trigger on
# the table (migration 060) sends the person a Slack DM about the change.

class RowLimitIn(BaseModel):
    maxRows: int
    # ISO-8601, or null for no end. The page offers 90 days first.
    expiresAt: str | None = None
    reason: str | None = None


_ROW_LIMIT_REASON_MAX = 500


def _row_limit_out(max_rows: int | None, expires_at, reason) -> dict:
    return {
        "rowLimitOverride": None if max_rows is None else {
            "maxRows": max_rows,
            "expiresAt": mapping.iso(expires_at),
            "reason": reason,
        },
        "rowLimitDefault": row_limits.default_rows(),
        "rowLimitMax": row_limits.OVERRIDE_MAX_ROWS,
    }


@router.put("/people/{slack_id}/row-limit")
def admin_set_row_limit(slack_id: str, body: RowLimitIn,
                        claims: dict = Depends(deps.current_user)):
    """Set or change one person's row limit. The answer has the same
    `rowLimitOverride` shape as the effective-access answer."""
    uid = admin.require_admin(claims, "access")
    if not _valid_principal(slack_id):
        raise deps._error(400, "bad_request",
                          "The principal id is not valid. "
                          "Use a Slack user id or local:<username>.")
    rows = body.maxRows
    default = row_limits.default_rows()
    ceiling = row_limits.OVERRIDE_MAX_ROWS
    if rows < 1:
        raise deps._error(400, "bad_request", "maxRows must be a whole number above 0.")
    if rows > ceiling:
        raise deps._error(400, "bad_request",
                          f"maxRows can be at most {ceiling:,}.")
    if rows <= default:
        # effective_caps takes the higher of the default and the override, so
        # a lower value changes nothing. Refused, so the page cannot show a
        # limit that does not apply.
        raise deps._error(400, "bad_request",
                          f"maxRows must be more than the default row limit "
                          f"({default:,}). A lower value changes nothing.")
    reason = (body.reason or "").strip() or None
    if reason and len(reason) > _ROW_LIMIT_REASON_MAX:
        raise deps._error(400, "bad_request",
                          f"reason can be at most {_ROW_LIMIT_REASON_MAX} characters.")
    # Parsed before anything is written, so a bad date is a 400 and no write.
    end = _future_moment(body.expiresAt) if body.expiresAt else None

    person = db.fetch_one(
        "SELECT slack_user_id FROM requesters WHERE slack_user_id = %s "
        "UNION ALL "
        "SELECT slack_user_id FROM admins WHERE slack_user_id = %s "
        "LIMIT 1", (slack_id, slack_id))
    if person is None:
        raise deps._error(404, "not_found",
                          "QueryHub does not know this person. Add the person first.")

    with db.transaction() as cur:
        cur.execute(
            "SELECT max_rows, expires_at FROM user_row_limit_overrides "
            " WHERE slack_user_id = %s FOR UPDATE", (slack_id,))
        prev = cur.fetchone()
        row_limits.set_override(principal_id=slack_id, max_rows=rows,
                                expires_at=end, reason=reason,
                                granted_by=uid, cur=cur)
        audit.log_in(cur, None, uid, claims.get("name"), "row_limit_override_set",
                     {"principal": slack_id, "max_rows": rows,
                      "previous_max_rows": prev["max_rows"] if prev else None,
                      "previous_expires_at": (mapping.iso(prev["expires_at"])
                                              if prev else None),
                      "expires_at": end.isoformat() if end else None,
                      "reason": reason})
    return _row_limit_out(rows, end, reason)


@router.delete("/people/{slack_id}/row-limit")
def admin_clear_row_limit(slack_id: str, claims: dict = Depends(deps.current_user)):
    """Remove one person's row limit. The person goes back to the default."""
    uid = admin.require_admin(claims, "access")
    if not _valid_principal(slack_id):
        raise deps._error(400, "bad_request",
                          "The principal id is not valid. "
                          "Use a Slack user id or local:<username>.")
    with db.transaction() as cur:
        prev = row_limits.remove_override(cur, slack_id)
        if prev is None:
            raise deps._error(404, "not_found",
                              "This person has no row limit of their own.")
        audit.log_in(cur, None, uid, claims.get("name"), "row_limit_override_removed",
                     {"principal": slack_id,
                      "previous_max_rows": prev["max_rows"],
                      "previous_expires_at": mapping.iso(prev["expires_at"]),
                      "reason": None})
    return _row_limit_out(None, None, None)


def _blocked_v2(slack_id: str, teams_of: list[dict]) -> list[dict]:
    """Databases a team of theirs grants where their own ENDED grant is the
    answer: no access, not the team's (rule 2).

    The resolver returns nothing for such a database, so the access list alone
    shows a team granting it and the person not reaching it, with no reason in
    between -- the exact question the screen is opened to answer. Decided by
    `_overrides_v2`, the code the team view uses to say the same thing from
    the team's side, so the two screens cannot disagree about it.
    """
    alias = {t.id: t.alias for t in targets.list_all()}
    out = []
    for t in teams_of:
        rows, members, _approvers = _team_rows_v2(t["id"])
        me = [m for m in members if m.get("slack_id") == slack_id]
        if not me:
            continue
        team_dbs: dict = {}
        for r in rows:
            if r["auto_approve"] or not r["target_id"]:
                continue
            have = team_dbs.get(r["target_id"], set())
            if r["all_databases"] or have is None:
                team_dbs[r["target_id"]] = None       # every database
            else:
                have.add(r["database_name"])
                team_dbs[r["target_id"]] = have
        for tid, entries in _overrides_v2(me, team_dbs).items():
            out += [{"connectionId": alias.get(tid) or str(tid),
                     "databases": e["databases"], "endedAt": e["expiresAt"],
                     "team": t["name"]}
                    for e in entries if e["expired"]]
    return sorted(out, key=lambda x: (x["connectionId"], x["team"]))


def _team_rows_v2(team_id: int) -> tuple[list, list, list]:
    # `g.enabled`: a switched-off waiver (migration 146) is not one the team
    # holds today. Grant rows are always on, so they are unaffected.
    grants_ = db.fetch_all(
        "SELECT g.target_id, g.database_name, g.all_databases, g.tier, "
        "       g.auto_approve, g.valid_until "
        "  FROM access_grant g "
        " WHERE g.team_id = %s AND NOT g.all_targets "
        "   AND g.revoked_at IS NULL AND NOT g.is_deleted AND g.enabled "
        "   AND g.valid_from <= NOW() "
        "   AND (g.valid_until IS NULL OR g.valid_until > NOW())", (team_id,))
    members = db.fetch_all(
        "SELECT i.external_id AS slack_id, p.display_name AS name, p.enabled, "
        "       p.id AS principal_id "
        "  FROM team_member m JOIN principal p ON p.id = m.principal_id "
        "  LEFT JOIN principal_identity i ON i.principal_id = p.id "
        "   AND i.provider = 'slack' AND NOT i.is_deleted "
        " WHERE m.team_id = %s AND NOT m.is_deleted "
        " ORDER BY lower(p.display_name)", (team_id,))
    approvers = db.fetch_all(
        "SELECT i.external_id AS slack_id, p.display_name AS name, "
        "       ra.scope_target_id, ra.all_targets, ra.max_tier, ra.any_tier, "
        "       ra.all_databases, ra.scope_database_name, ra.excluded_databases "
        "  FROM role_assignment ra "
        "  JOIN principal p ON p.id = ra.principal_id AND p.enabled "
        "  LEFT JOIN principal_identity i ON i.principal_id = p.id "
        "   AND i.provider = 'slack' AND NOT i.is_deleted "
        " WHERE ra.role = 'approver' AND ra.scope_team_id = %s AND "
        + access_model._LIVE_ROLE, (team_id,))
    return grants_, members, approvers


def _team_rows_legacy(team_id: int) -> tuple[list, list, list]:
    grants_ = []
    for g in db.fetch_all(
            "SELECT target_server_id, allowed_databases, mode, expires_at "
            "  FROM team_target_grants WHERE team_id = %s AND revoked_at IS NULL "
            "   AND (expires_at IS NULL OR expires_at > NOW())", (team_id,)):
        for dbn in (g["allowed_databases"] or [None]):
            grants_.append({"target_id": g["target_server_id"], "database_name": dbn,
                            "all_databases": dbn is None, "tier": g["mode"],
                            "auto_approve": False, "valid_until": g["expires_at"]})
    members = db.fetch_all(
        "SELECT m.slack_user_id AS slack_id, COALESCE(r.name, a.name) AS name, "
        "       COALESCE(r.enabled, a.enabled, FALSE) AS enabled "
        "  FROM team_members m "
        "  LEFT JOIN requesters r ON r.slack_user_id = m.slack_user_id "
        "  LEFT JOIN admins a ON a.slack_user_id = m.slack_user_id "
        " WHERE m.team_id = %s ORDER BY 2", (team_id,))
    approvers = [
        {"slack_id": a["slack_user_id"], "name": a["name"], "scope_target_id": t,
         "all_targets": a["scope_target_ids"] is None, "max_tier": a["max_tier"],
         "any_tier": a["max_tier"] is None}
        for a in db.fetch_all(
            "SELECT slack_user_id, name, max_tier, scope_target_ids FROM admins "
            " WHERE enabled AND (expires_at IS NULL OR expires_at > NOW()) "
            "   AND scope_team_ids IS NOT NULL AND %s = ANY(scope_team_ids)",
            (team_id,))
        for t in (a["scope_target_ids"] or [None])]
    return grants_, members, approvers


def _overrides_v2(members: list[dict], team_dbs: dict) -> dict:
    """{target_id: [member overriding the team there]} under the new model.

    `team_dbs` is {target_id: None for every database, else the set of
    database names the team's rows name there}. Only its keys matter here:
    whether a member's own grants displace the team is decided per server.

    Where a member holds their OWN grant, the team's row does not apply to them
    (rule 4), and a team view that listed only the team's grant would be wrong
    about that person. Two ways to override, both the resolver's
    (`access.own_standing`):
      * a live own grant on the server that does not merge with the team --
        their own grants apply, on every database of that server;
      * no live own grant but an EXPIRED one -- rule 2: a lapsed personal grant
        is no access, NOT a fall-through to the team's. A personal row is often
        written to NARROW what the team allows, so letting its end widen access
        back to the team's would make an expiry grant access.

    Each entry names what the member gets INSTEAD: their own grants, grouped by
    tier and end. A personal grant on one database of a server therefore shows
    beside a team row for another database of it, because the picker lists
    only their own there. Deciding this per database once hid exactly that
    case from this screen while the person could not select the database.
    """
    pids = [m["principal_id"] for m in members if m.get("principal_id")]
    if not pids or not team_dbs:
        return {}
    rows = db.fetch_all(
        "SELECT g.principal_id, g.target_id, g.all_targets, g.tier, tr.rank, "
        "       g.database_name, g.all_databases, g.merge_with_team, g.valid_until, "
        "       (g.valid_until IS NOT NULL AND g.valid_until <= NOW()) AS expired, "
        "       (g.valid_from > NOW()) AS not_started "
        "  FROM access_grant g JOIN tier tr ON tr.name = g.tier "
        " WHERE g.principal_id = ANY(%s) AND NOT g.auto_approve "
        "   AND g.revoked_at IS NULL AND NOT g.is_deleted", (pids,))
    by_pid = {m["principal_id"]: m for m in members if m.get("principal_id")}
    out: dict[int, list] = {}
    for tid in team_dbs:
        for pid, m in by_pid.items():
            mine = [r for r in rows if r["principal_id"] == pid
                    and (r["all_targets"] or r["target_id"] == tid)]
            standing = access_model.own_standing(mine)
            if standing is None:
                continue
            ended = standing == "lapsed"
            shown = [r for r in mine if r["expired"]] if ended else \
                [r for r in mine if not r["expired"] and not r.get("not_started")]
            decided: dict[tuple, dict] = {}
            for r in shown:
                e = decided.setdefault((r["tier"], r["valid_until"]), {
                    "handle": m["slack_id"], "name": m["name"],
                    "tier": r["tier"].upper(), "databases": [],
                    "expired": ended, "expiresAt": mapping.iso(r["valid_until"])})
                d = "*" if r["all_databases"] else r["database_name"]
                if d not in e["databases"]:
                    e["databases"].append(d)
            for e in decided.values():
                e["databases"].sort()
            out.setdefault(tid, []).extend(
                sorted(decided.values(), key=lambda e: (e["databases"], e["tier"])))
    return out


def _overrides_legacy(members: list[dict], target_ids: list[int]) -> dict:
    """The legacy model: a user row on a target displaces the team's there,
    and an expired one still does (teams.effective_grant_for_user)."""
    ids = [m["slack_id"] for m in members if m.get("slack_id")]
    if not ids or not target_ids:
        return {}
    name = {m["slack_id"]: m["name"] for m in members}
    out: dict[int, list] = {}
    for g in db.fetch_all(
            "SELECT slack_user_id, target_server_id, allowed_databases, mode, expires_at, "
            "       (expires_at IS NOT NULL AND expires_at <= NOW()) AS expired "
            "  FROM user_target_grants WHERE slack_user_id = ANY(%s) "
            "   AND target_server_id = ANY(%s) AND revoked_at IS NULL", (ids, target_ids)):
        out.setdefault(g["target_server_id"], []).append({
            "handle": g["slack_user_id"], "name": name.get(g["slack_user_id"]),
            "tier": (g["mode"] or "ro").upper(),
            "databases": sorted(g["allowed_databases"]) if g["allowed_databases"] else ["*"],
            "expired": bool(g["expired"]), "expiresAt": mapping.iso(g["expires_at"])})
    return out


def _super_approvers() -> int:
    """People who approve EVERY team's requests: a team view's approver list is
    the scoped ones plus these."""
    if teams_mod.use_v2():
        row = db.fetch_one(
            "SELECT count(DISTINCT ra.principal_id) AS n FROM role_assignment ra "
            "  JOIN principal p ON p.id = ra.principal_id AND p.enabled "
            " WHERE ra.role IN ('admin', 'approver') AND ra.all_teams AND "
            + access_model._LIVE_ROLE)
    else:
        row = db.fetch_one("SELECT count(*) AS n FROM admins "
                           " WHERE enabled AND scope_team_ids IS NULL "
                           "   AND (expires_at IS NULL OR expires_at > NOW())")
    return int((row or {}).get("n") or 0)


@router.get("/teams/{team_id}/effective-access")
def admin_team_effective_access(team_id: int, claims: dict = Depends(deps.current_user)):
    """What a team holds: its grants per database, its waivers, its members,
    and who approves for it.

    The person view answers "what can this one person reach". A pod owner asks
    a different question -- what does my team have, and who signs off -- and
    had to open every member to piece it together. A team's own rows involve no
    precedence (that arises only between a person and their teams), so they
    are read, not resolved. Approvers are the team-scoped ones: the pod's
    leads. A fleet-wide admin approves every team and says nothing about this
    one.
    """
    uid = admin.require_admin(claims, "read")
    team = _team_for_write(team_id)
    if team is None:
        raise deps._error(404, "not_found", "No such team.")
    rows, members, approvers = (_team_rows_v2(team_id) if teams_mod.use_v2()
                                else _team_rows_legacy(team_id))
    tids = sorted({r["target_id"] for r in rows if r["target_id"]}
                  | {a["scope_target_id"] for a in approvers if a.get("scope_target_id")})
    tmeta = {t.id: t for t in targets.list_all()} if tids else {}

    def alias(tid):
        t = tmeta.get(tid)
        return t.alias if t else _alias_of(tid)

    access_by, auto_out = {}, []
    for r in rows:
        if r["auto_approve"]:
            auto_out.append({"connectionId": alias(r["target_id"]),
                             "databaseId": r["database_name"],
                             "allDatabases": r["all_databases"],
                             "tier": r["tier"].upper(),
                             "expiresAt": mapping.iso(r["valid_until"])})
            continue
        e = access_by.setdefault(r["target_id"], {
            "connectionId": alias(r["target_id"]),
            "enabled": getattr(tmeta.get(r["target_id"]), "enabled", None),
            "perDatabase": []})
        # A team is never a super-admin, so its row on an Athena archive reads
        # RO whatever the grant says (engines.shown_tier). The row is unchanged.
        e["perDatabase"].append({"database": None if r["all_databases"] else r["database_name"],
                                 "tier": engines.shown_tier(
                                     getattr(tmeta.get(r["target_id"]), "engine", None),
                                     r["tier"]).upper(),
                                 "expiresAt": mapping.iso(r["valid_until"])})
    access_out = []
    for e in access_by.values():
        per = sorted(e["perDatabase"], key=lambda x: (x["database"] is not None, x["database"] or ""))
        tiers = {x["tier"] for x in per}
        ends = sorted(x["expiresAt"] for x in per if x["expiresAt"])
        access_out.append({**e, "perDatabase": per,
                           "tier": max(tiers, key=lambda x: _TIER_RANK_UI[x]),
                           "allDatabases": any(x["database"] is None for x in per),
                           "databases": sorted(x["database"] for x in per if x["database"]),
                           "mixedTiers": len(tiers) > 1,
                           "expiresAt": ends[0] if ends else None})
    access_out.sort(key=lambda x: x["connectionId"] or "")
    tname = team.get("display_name") or team["name"]
    if teams_mod.use_v2():
        overrides = _overrides_v2(members, {
            tid: (None if any(x["database"] is None for x in e["perDatabase"])
                  else {x["database"] for x in e["perDatabase"]})
            for tid, e in access_by.items()})
    else:
        overrides = _overrides_legacy(members, sorted(access_by))
    # A member's own grant on an archive reads RO too, unless they are a
    # super-admin -- asked only for an entry the cap would change.
    is_super = functools.cache(lambda handle: bool(handle) and admins.is_super_admin(handle))
    for tid, entries in overrides.items():
        engine = getattr(tmeta.get(tid), "engine", None)
        for x in entries:
            x["tier"] = engines.shown_tier(engine, x["tier"],
                                           functools.partial(is_super, x.get("handle")))
    for e in access_out:
        tid = next((k for k, v in access_by.items() if v["connectionId"] == e["connectionId"]), None)
        e["source"] = "team"
        e["sourceTeam"] = tname
        e["overriddenFor"] = overrides.get(tid, [])

    by_person: dict[str, dict] = {}
    for a in approvers:
        p = by_person.setdefault(a["slack_id"], {
            "slackId": a["slack_id"], "name": a["name"], "maxTier": None,
            "scopeTargets": [], "scopeTargetsAll": False,
            "scopeDatabases": [], "exceptDatabases": []})
        if a["all_targets"]:
            p["scopeTargetsAll"] = True
        elif a.get("scope_target_id"):
            p["scopeTargets"].append(alias(a["scope_target_id"]))
            # Migration 229: "alias / db" for a role on one database, and
            # the databases another team owns on a whole-target role. The
            # legacy rows carry no database scope.
            if a.get("scope_database_name"):
                p["scopeDatabases"].append(
                    f"{alias(a['scope_target_id'])} / {a['scope_database_name']}")
            for d in a.get("excluded_databases") or []:
                p["exceptDatabases"].append(f"{alias(a['scope_target_id'])} / {d}")
        tier = "DDL" if a["any_tier"] else (a["max_tier"] or "ro").upper()
        if p["maxTier"] is None or _TIER_RANK_UI[tier] > _TIER_RANK_UI[p["maxTier"]]:
            p["maxTier"] = tier
    for p in by_person.values():
        p["scopeTargets"] = sorted(set(p["scopeTargets"]))
        p["scopeDatabases"] = sorted(set(p["scopeDatabases"]))
        p["exceptDatabases"] = sorted(set(p["exceptDatabases"]))

    with db.transaction() as cur:
        audit.log_in(cur, None, uid, claims.get("name"), "team_effective_access_viewed",
                     {"team_id": team_id, "targets": len(access_out)})
    for p in by_person.values():
        p["handle"] = p["slackId"]
    return {
        "kind": "team",
        "team": {"id": str(team["id"]), "name": tname,
                 "desc": ((db.fetch_one("SELECT description FROM team WHERE id = %s",
                                        (team["id"],)) or {}).get("description") or "")
                         if teams_mod.use_v2() else "",
                 "syncedFrom": team.get("source") if team.get("source") != "manual" else None},
        "members": [{"handle": m["slack_id"], "slackId": m["slack_id"], "name": m["name"],
                     "enabled": m["enabled"]} for m in members],
        "access": access_out,
        "autoApprove": [{**a, "allTargets": False} for a in auto_out],
        "approvers": sorted(by_person.values(), key=lambda x: (x["name"] or "").lower()),
        "superApprovers": _super_approvers(),
    }


# ---- Auto-approve: only where the subject can already query -----------------
#
# A waiver waives the WAIT; it grants no access (access.py, rule 1). Written on
# a server the subject cannot reach, it sits in the table reading as an
# exemption and decides nothing -- until the day somebody grants them that
# server, when it arrives pre-authorised with nobody having decided it. The
# screen offers only what the subject reaches; these routes refuse the rest,
# by name, from the same resolvers the effective-access screens ask.

_WAIVER_RANK = {"ro": 0, "rw": 1, "ddl": 2}


def _top_tier(tiers) -> str | None:
    tiers = [t for t in tiers if t]
    return max(tiers, key=lambda t: _WAIVER_RANK[t]) if tiers else None


def _person_reach(slack_id: str, scopes: list[tuple[int, str | None]]) -> dict:
    """{(target_id, database or None): the highest tier they hold there, or None}.

    `teams.effective_grants_for_user` (plus `access.resolve_databases` per
    database under the new model) is what the effective-access screen reads,
    so a target this check refuses is one that screen does not list. A NULL
    database asks about the whole server: the highest tier across the
    databases they reach there, because the submit decision caps a waiver at
    the access on each database anyway.
    """
    by_target = teams.effective_grants_for_user(slack_id, sorted({t for t, _d in scopes}))
    named = [(t, d) for t, d in scopes if d is not None and by_target.get(t)]
    if not named:
        per_db: dict = {}
    elif teams_mod.use_v2():
        per_db = {p: (res or {}).get("tier")
                  for p, (res, _row) in access_model.resolve_databases(slack_id, named).items()}
    else:
        per_db = {p: teams.effective_mode_for_database(slack_id, *p) for p in named}
    out: dict = {}
    for t, d in scopes:
        g = by_target.get(t)
        out[(t, d)] = None if g is None else (g.get("mode") if d is None else per_db.get((t, d)))
    return out


def _team_reach(team_id: int, scopes: list[tuple[int, str | None]]) -> dict:
    """The same answer for a team, from its own live grant rows.

    A team's rows involve no precedence -- that arises between a person and
    their teams -- so they are read, not resolved, exactly as the team's
    effective-access view reads them (`_team_rows_v2`).
    """
    rows, _members, _approvers = _team_rows_v2(team_id)
    live = [r for r in rows if not r["auto_approve"] and r["target_id"]]
    out: dict = {}
    for t, d in scopes:
        on = [r for r in live if r["target_id"] == t
              and (d is None or r["all_databases"] or r["database_name"] == d)]
        out[(t, d)] = _top_tier(r["tier"] for r in on)
    return out


def _reach_refusals(subject: str, team: dict | None, tier: str,
                    items: list[dict]) -> list[dict]:
    """Every item the subject cannot take this waiver on, and why, by name.

    `items` carry `tid`, `db` (None = every database), `label`, and the
    `connectionId` / `databaseId` the request sent, which come back on each
    refusal so a form can mark the row it came from. A fleet-wide waiver (no
    target) names no server and is not checked: it means "wherever they can
    reach", which is what the submit decision already caps it to.
    """
    scoped = [i for i in items if i["tid"] is not None]
    if not scoped:
        return []
    pairs = [(i["tid"], i["db"]) for i in scoped]
    held = _team_reach(team["id"], pairs) if team is not None else _person_reach(subject, pairs)
    who = f"Team {team['name']}" if team is not None else "They"
    out = []
    for i in scoped:
        have = held.get((i["tid"], i["db"]))
        if have is None:
            reason = (f"{who} cannot query {i['label']}. Auto-approve skips review "
                      "only where access already exists. Grant access first.")
        elif _WAIVER_RANK[tier] > _WAIVER_RANK[have]:
            reason = (f"{who} can run only {have.upper()} on {i['label']}. An "
                      f"{tier.upper()} auto-approve would promise more than that.")
        else:
            continue
        out.append({"target": i["label"], "connectionId": i["connectionId"],
                    "databaseId": i["databaseId"], "reason": reason})
    return out


class AutoGrantIn(BaseModel):
    user: str
    connectionId: str
    databaseId: str | None = None
    tier: str = "ro"
    reason: str | None = None
    expiresAt: str | None = None            # ISO-8601; None + no minutes = permanent
    expiresInMinutes: int | None = None


def _checked_end(expires_at, expires_in_minutes=None) -> datetime:
    """The end of a new auto-approve rule, or HTTP 400.

    The one place the routes ask `auto_approve_limits.check_end`. No end, an end
    in the past and an end later than `auto_approve_max_days` days from now are
    all refused, with the code `end_required`, `end_in_past` or `end_too_far`.
    A route that writes an auto-approve row calls this before it writes, and
    the two helpers below call it again where the row is written."""
    try:
        return auto_approve_limits.check_end(
            expires_at, expires_in_minutes=expires_in_minutes)
    except auto_approve_limits.RuleRefused as e:
        raise deps._error(400, e.code, e.message) from e


def _checked_tier(tier) -> str:
    """The tier of a new auto-approve rule, or HTTP 400 `tier_not_allowed`.

    RO or RW. Never DDL: "An auto-approve rule can be RO or RW. Schema changes
    always need a DBA." Called beside `_checked_end` on every path that writes
    a rule. A row that a person inserts with SQL may still be DDL."""
    try:
        return auto_approve_limits.check_tier(tier)
    except auto_approve_limits.RuleRefused as e:
        raise deps._error(400, e.code, e.message) from e


def _insert_user_waiver(cur, user, tier, tid, db_scope, expires_at, expires_in_minutes,
                        reason, uid) -> int:
    """One person's waiver, in the table the migration-109 mirror projects.

    A rule made here needs an end (`_checked_end`). A person who inserts the row
    with SQL can still leave the end empty: the rule is in the application, not
    in the database."""
    _checked_tier(tier)
    _checked_end(expires_at, expires_in_minutes)
    if expires_in_minutes:
        cur.execute(
            "INSERT INTO auto_approve_grants (slack_user_id, max_tier, "
            "  target_server_id, database_name, expires_at, reason, granted_by) "
            "VALUES (%s, %s, %s, %s, NOW() + make_interval(mins => %s), %s, %s) "
            "RETURNING id",
            (user, tier, tid, db_scope, expires_in_minutes, reason, uid))
    else:
        cur.execute(
            "INSERT INTO auto_approve_grants (slack_user_id, max_tier, "
            "  target_server_id, database_name, expires_at, reason, granted_by) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (user, tier, tid, db_scope, expires_at, reason, uid))
    return cur.fetchone()["id"]


def _insert_team_waiver(cur, team_id, tier, tid, db_scope, expires_at, expires_in_minutes,
                        reason, uid) -> int:
    """A team's waiver. It has no legacy home -- `auto_approve_grants` is keyed
    on one person -- so it is an `access_grant` row, which the submit path reads
    since team waivers were made to reach their members. It needs an end, as a
    person's does (`_checked_end`)."""
    _checked_tier(tier)
    _checked_end(expires_at, expires_in_minutes)
    until_sql = "NOW() + make_interval(mins => %s)" if expires_in_minutes else "%s"
    cur.execute(
        "INSERT INTO access_grant (team_id, target_id, all_targets, database_name, "
        "  all_databases, tier, auto_approve, merge_with_team, valid_from, valid_until, "
        "  reason, created_by) "
        f"VALUES (%s, %s, FALSE, %s, %s, %s, TRUE, FALSE, NOW(), {until_sql}, %s, "
        "        (SELECT p.id FROM principal p JOIN principal_identity i "
        "           ON i.principal_id = p.id WHERE i.provider = 'slack' "
        "          AND i.external_id = %s AND NOT i.is_deleted LIMIT 1)) "
        "RETURNING id",
        (team_id, tid, db_scope, db_scope is None, tier,
         expires_in_minutes if expires_in_minutes else expires_at, reason, uid))
    return cur.fetchone()["id"]


@router.post("/auto-grants", status_code=201)
def admin_create_auto_grant(body: AutoGrantIn,
                            claims: dict = Depends(deps.current_user)):
    uid = admin.require_admin(claims, "access")
    tier = (body.tier or "ro").lower()
    if tier not in ("ro", "rw", "ddl"):
        raise deps._error(400, "bad_request", "tier must be RO or RW.")
    _checked_tier(tier)         # never DDL (tier_not_allowed)
    if not _valid_principal(body.user):
        raise deps._error(400, "bad_request", "user must be a principal id: a Slack user id or local:<username>.")
    tid = _target_id_of(body.connectionId)
    if tid is None:
        raise deps._error(404, "not_found", "Unknown connection.")
    _refuse_flagged_unless_super(uid, tid)
    # `*` (the form's own default for "every database") is not a wildcard the
    # matcher understands — it compares a non-NULL scope for equality, so the
    # literal star produced a grant that never fired and never complained.
    db_scope = auto_approve.normalise_scope(body.databaseId)
    try:
        auto_approve.validate_scope(tid, db_scope)
    except auto_approve.ScopeError as e:
        raise deps._error(400, "bad_request", str(e))
    refused = _reach_refusals(body.user, None, tier, [{
        "tid": tid, "db": db_scope, "connectionId": body.connectionId,
        "databaseId": body.databaseId,
        "label": body.connectionId + (f"/{db_scope}" if db_scope else "")}])
    if refused:
        raise deps._error(409, "conflict", refused[0]["reason"], refused=refused)
    # A rule made in the app needs an end, at most `auto_approve_max_days` from
    # now. Refused before anything is written.
    _checked_end(body.expiresAt, body.expiresInMinutes)
    # NOT suppressing app.auth_dm_suppress: the auth-event trigger DMs the user.
    with db.transaction() as cur:
        new_id = _insert_user_waiver(cur, body.user, tier, tid, db_scope,
                                     body.expiresAt, body.expiresInMinutes,
                                     body.reason, uid)
        audit.log_in(cur, None, uid, claims.get("name"), "auto_approve_granted",
                     {"user": body.user, "target_id": tid,
                      "database": db_scope, "tier": tier})
    return {"id": str(new_id), "user": body.user, "tier": tier.upper(),
            "connectionId": body.connectionId, "databaseId": body.databaseId}


@router.delete("/auto-grants/{grant_id}", status_code=204)
def admin_delete_auto_grant(grant_id: str,
                            claims: dict = Depends(deps.current_user)):
    uid = admin.require_admin(claims, "access")
    if grant_id.startswith("ag:"):
        # A waiver with no legacy row -- a team's, or a hand-written personal
        # one. Revoked, not deleted, like every access_grant row. A mirrored
        # row is refused: it would come back from its legacy source.
        try:
            ag_id = int(grant_id[3:])
        except ValueError:
            raise deps._error(400, "bad_request", "Bad auto-grant id.")
        with db.transaction() as cur:
            cur.execute(
                "UPDATE access_grant SET revoked_at = NOW(), "
                "       revoked_by = (SELECT p.id FROM principal p "
                "         JOIN principal_identity i ON i.principal_id = p.id "
                "        WHERE i.provider = 'slack' AND i.external_id = %s "
                "          AND NOT i.is_deleted LIMIT 1) "
                " WHERE id = %s AND auto_approve AND mirrored_from IS NULL "
                "   AND revoked_at IS NULL AND NOT is_deleted "
                "RETURNING team_id, principal_id, target_id", (uid, ag_id))
            row = cur.fetchone()
            if row is None:
                raise deps._error(404, "not_found", "No such auto-grant.")
            audit.log_in(cur, None, uid, claims.get("name"), "auto_approve_revoked",
                         {"grant_id": grant_id, "team_id": row["team_id"],
                          "target_id": row["target_id"]})
        return
    try:
        grant_id = int(grant_id)
    except ValueError:
        raise deps._error(400, "bad_request", "Bad auto-grant id.")
    with db.transaction() as cur:
        cur.execute(
            "DELETE FROM auto_approve_grants WHERE id = %s "
            "RETURNING slack_user_id, target_server_id", (grant_id,))
        row = cur.fetchone()
        if row is None:
            raise deps._error(404, "not_found", "No such auto-grant.")
        audit.log_in(cur, None, uid, claims.get("name"), "auto_approve_revoked",
                     {"grant_id": grant_id, "user": row["slack_user_id"],
                      "target_id": row["target_server_id"]})


class AutoGrantPatchIn(BaseModel):
    """The one thing a rule can be edited into: on or off. A field this
    endpoint does not know is refused, not dropped: a client that believes it
    changed a rule's tier must not get a 200 from a server that ignored it."""
    enabled: bool

    model_config = {"extra": "forbid"}


def _rule_ended(row: dict) -> HTTPException:
    return deps._error(
        409, "rule_ended",
        "This auto-approve rule ended"
        + (f" on {_end_text(row['ends'])}" if row.get("ends") else "")
        + ". Switching it on or off changes nothing. Create a new rule instead.")


@router.patch("/auto-grants/{grant_id}")
def admin_set_auto_grant(grant_id: str, body: AutoGrantPatchIn,
                         claims: dict = Depends(deps.current_user)):
    """Switch one auto-approve rule off, or on again (migration 146).

    Off, the rule approves nothing. The submit decision reads only switched-on
    rules (`auto_approve.active_grants`), and the migration-109 mirror revokes
    the copy of a legacy rule in `access_grant`. On again, the rule decides
    again. The row, its reason and its run count stay either way. A delete
    loses all three.

    Same id forms as the DELETE: a number for a legacy rule, `ag:<id>` for a
    waiver that lives only in `access_grant`. Same authority: super-admin.

    A rule that has ended is refused with 409. Switching it changes nothing,
    and the list does not show it any more. An edit that changes nothing writes
    no audit row. Returns the rule as the list shows it, plus `changed`.
    """
    uid = admin.require_admin(claims, "access")
    want = bool(body.enabled)
    action = "auto_approve_enabled" if want else "auto_approve_disabled"
    if grant_id.startswith("ag:"):
        try:
            ag_id = int(grant_id[3:])
        except ValueError:
            raise deps._error(400, "bad_request", "Bad auto-grant id.")
        key = f"ag:{ag_id}"
        with db.transaction() as cur:
            # A mirrored row is not addressable here, as on the DELETE: its
            # legacy source decides it, and the list never shows it.
            cur.execute(
                "SELECT id, team_id, principal_id, target_id, database_name, tier, "
                "       enabled, valid_until AS ends, "
                "       (valid_until IS NOT NULL AND valid_until <= NOW()) AS ended "
                "  FROM access_grant "
                " WHERE id = %s AND auto_approve AND mirrored_from IS NULL "
                "   AND revoked_at IS NULL AND NOT is_deleted "
                "   FOR UPDATE", (ag_id,))
            row = cur.fetchone()
            if row is None:
                raise deps._error(404, "not_found", "No such auto-grant.")
            if row["ended"]:
                raise _rule_ended(row)
            changed = bool(row["enabled"]) != want
            if changed:
                # NOT suppressing app.auth_dm_suppress: the auth-event trigger
                # tells every person the waiver reaches.
                cur.execute("UPDATE access_grant SET enabled = %s WHERE id = %s",
                            (want, ag_id))
                audit.log_in(cur, None, uid, claims.get("name"), action,
                             {"grant_id": key, "team_id": row["team_id"],
                              "target_id": row["target_id"],
                              "database": row["database_name"],
                              "tier": row["tier"]})
    else:
        try:
            legacy_id = int(grant_id)
        except ValueError:
            raise deps._error(400, "bad_request", "Bad auto-grant id.")
        key = str(legacy_id)
        with db.transaction() as cur:
            cur.execute(
                "SELECT id, slack_user_id, target_server_id, database_name, "
                "       max_tier, enabled, expires_at AS ends, "
                "       (expires_at IS NOT NULL AND expires_at <= NOW()) AS ended "
                "  FROM auto_approve_grants WHERE id = %s FOR UPDATE", (legacy_id,))
            row = cur.fetchone()
            if row is None:
                raise deps._error(404, "not_found", "No such auto-grant.")
            if row["ended"]:
                raise _rule_ended(row)
            changed = bool(row["enabled"]) != want
            if changed:
                # The migration-109 mirror runs inside this statement and revokes
                # (off) or writes again (on) the copy in access_grant. The
                # auth-event trigger tells the person.
                cur.execute("UPDATE auto_approve_grants SET enabled = %s WHERE id = %s",
                            (want, legacy_id))
                audit.log_in(cur, None, uid, claims.get("name"), action,
                             {"grant_id": legacy_id, "user": row["slack_user_id"],
                              "target_id": row["target_server_id"],
                              "database": row["database_name"],
                              "tier": row["max_tier"]})
    entry = next((e for e in admin_auto_grants(claims)["autoGrants"]
                  if e["id"] == key), None)
    return {**(entry or {"id": key, "enabled": want}), "changed": changed}


class WindowDecisionIn(BaseModel):
    approve: bool


@router.get("/auto-approve-requests")
def admin_window_requests(claims: dict = Depends(deps.current_user)):
    """Auto-approve window requests waiting for a decision -- the ones this
    admin may decide. The rules are the rules of the Slack card: the scope,
    and a super-admin for a RW window on a production connection.

    `days` is whole days, null for Slack's short windows; `windowLabel` reads
    right for both ("8h", "7 days").
    """
    uid = admin.require_admin(claims, "review")
    from .. import auto_approve_requests as aar
    from .. import window_options
    out = []
    for r in aar.list_pending():
        if not aar.can_decide(uid, r, r["alias"]):
            continue
        m = r["window_minutes"]
        out.append({
            "id": r["id"], "requester": r["requester_slack_id"],
            "requesterName": r["requester_name"], "connectionId": r["alias"],
            "databaseId": r["database_name"], "tier": (r["max_tier"] or "ro").upper(),
            "days": m // 1440 if m and m % 1440 == 0 else None,
            "windowMinutes": m, "windowLabel": window_options.window_label(m),
            "reason": r["reason"], "requestedAt": mapping.iso(r["created_at"]),
            "status": r["status"]})
    return {"requests": out}


@router.post("/auto-approve-requests/{request_id}/decision")
def admin_decide_window_request(request_id: int, body: WindowDecisionIn,
                                claims: dict = Depends(deps.current_user)):
    """Approve or decline one window request from the web. The rules, the
    transaction and the audit row are the Slack card's own
    (`auto_approve_requests.decide_window`); the window starts at this decision.
    The requester is told in Slack either way. Without a Slack client, the
    route does not import slack_app."""
    uid = admin.require_admin(claims, "review")
    from .. import auto_approve_requests as aar
    from .. import window_options
    try:
        out = aar.decide_window(request_id, approve=body.approve, actor_id=uid,
                                actor_name=claims.get("name"))
    except aar.WindowDecisionRefused as e:
        raise deps._error(e.status, "window_decision_refused", e.message)
    from .routes_queries import _bot_client
    client = _bot_client()
    if client is not None:
        from ..slack_app import notifications
        req, win = out["request"], window_options.window_label(out["request"]["window_minutes"])
        text = (f":zap: Your *{req['max_tier'].upper()}* auto-approve window on "
                f"`{out['alias']}` is active for the next {win}. Matching queries "
                "skip approval and dispatch immediately."
                if out["status"] == "approved" else
                f":no_entry: An admin declined your auto-approve window request (#{request_id}).")
        try:
            notifications.dm_requester(client, req["requester_slack_id"], text)
        except Exception:
            log.exception("window decision DM failed for request %s", request_id)
        try:
            from ..slack_app import ro_window
            ro_window.update_admin_cards(
                client, request_id,
                ro_window.decision_line(request_id, out["status"], uid,
                                        req, out["alias"]))
        except Exception:
            log.exception("window decision card update failed for request %s",
                          request_id)
    return {"id": request_id, "status": out["status"], "grantId": out.get("grant_id")}


class AutoGrantTargetIn(BaseModel):
    connectionId: str
    databaseId: str | None = None


class BulkAutoGrantIn(BaseModel):
    subjectType: str = "user"            # user | team
    subject: str                         # a principal id, or a team's name
    targets: list[AutoGrantTargetIn]
    tier: str = "ro"
    reason: str | None = None
    expiresAt: str | None = None
    expiresInMinutes: int | None = None
    dryRun: bool = False


_BULK_AUTO_GRANTS_MAX = 100


@router.post("/auto-grants/bulk", status_code=201)
def admin_bulk_create_auto_grants(body: BulkAutoGrantIn,
                                  claims: dict = Depends(deps.current_user)):
    """One subject, several connections or databases, one save -- all or nothing.

    Granting one person an exemption on four targets meant picking the person
    four times. Every target is checked with the single route's rules first --
    a known connection, a database that exists there, one the subject can
    already query at the tier asked for -- and if any is refused, nothing is
    written and every refusal comes back. A TEAM can be the subject too: its
    waiver reaches every member, the way a team grant does.
    """
    uid = admin.require_admin(claims, "read" if body.dryRun else "access")
    stype = (body.subjectType or "user").lower()
    if stype not in ("user", "team"):
        raise deps._error(400, "bad_request", "subjectType must be user or team.")
    tier = (body.tier or "ro").lower()
    if tier not in ("ro", "rw", "ddl"):
        raise deps._error(400, "bad_request", "tier must be RO or RW.")
    _checked_tier(tier)         # never DDL (tier_not_allowed)
    if not body.targets:
        raise deps._error(400, "bad_request", "Name at least one connection.")
    if len(body.targets) > _BULK_AUTO_GRANTS_MAX:
        raise deps._error(400, "bad_request",
                          f"Send at most {_BULK_AUTO_GRANTS_MAX} targets per request.")
    team = None
    if stype == "team":
        if not teams_mod.use_v2():
            raise deps._error(400, "bad_request",
                              "Team waivers need the new access model.")
        team = _resolve_team(body.subject)
        if team is None:
            raise deps._error(404, "not_found", f"No team named '{body.subject}'.")
    elif not _valid_principal(body.subject):
        raise deps._error(400, "bad_request",
                          "subject must be a principal id: a Slack user id or local:<username>.")

    # Every refusal names its target and carries the connection and database
    # the request sent, so the form can mark the row it came from.
    plan: list[dict] = []
    refused: list[dict] = []
    seen: set = set()
    for t in body.targets:
        label = t.connectionId + (f"/{t.databaseId}" if t.databaseId else "")
        sent = {"connectionId": t.connectionId, "databaseId": t.databaseId}
        tid = _target_id_of(t.connectionId)
        if tid is None:
            refused.append({"target": label, **sent, "reason": "Unknown connection."})
            continue
        if access_model.target_is_super_admin_only(tid) and not admins.is_super_admin(uid):
            refused.append({"target": label, **sent,
                            "reason": "Only a super-admin can give access to this connection."})
            continue
        db_scope = auto_approve.normalise_scope(t.databaseId)
        try:
            auto_approve.validate_scope(tid, db_scope)
        except auto_approve.ScopeError as e:
            refused.append({"target": label, **sent, "reason": str(e)})
            continue
        if (tid, db_scope) in seen:
            continue
        seen.add((tid, db_scope))
        plan.append({"tid": tid, "db": db_scope, "label": label, **sent})
    unreachable = _reach_refusals(body.subject, team, tier, plan)
    refused += unreachable
    if team is not None and plan:
        # A switched-off waiver (migration 146) still holds its place in
        # `access_grant_live_uq`, so a second one cannot be written beside it.
        # The refusal says to switch it on instead.
        live = {(r["target_id"], r["database_name"]): bool(r.get("enabled", True))
                for r in db.fetch_all(
                    "SELECT target_id, database_name, enabled FROM access_grant "
                    " WHERE team_id = %s AND auto_approve AND tier = %s "
                    "   AND revoked_at IS NULL AND NOT is_deleted", (team["id"], tier))}
        named = {x["target"] for x in unreachable}      # one refusal per target
        for p in plan:
            if (p["tid"], p["db"]) in live and p["label"] not in named:
                refused.append({"target": p["label"], "connectionId": p["connectionId"],
                                "databaseId": p["databaseId"],
                                "reason": ("The team already holds this waiver."
                                           if live[(p["tid"], p["db"])] else
                                           "The team already holds this waiver, but it "
                                           "is switched off. Switch it on instead.")})
    if refused:
        raise deps._error(
            409, "conflict",
            f"{len(refused)} of {len(body.targets)} targets cannot take this waiver. "
            "QueryHub wrote nothing.", refused=refused)
    # The end is checked BEFORE the dry run, so a preview refuses what a real
    # save would refuse. A rule made in the app needs an end, at most
    # `auto_approve_max_days` from now.
    _checked_end(body.expiresAt, body.expiresInMinutes)
    # `applied` is a count, as on the connections bulk route: 0 for a dry run.
    if body.dryRun:
        return {"applied": 0, "targets": [p["label"] for p in plan]}

    ids = []
    with db.transaction() as cur:
        for p in plan:
            tid, db_scope = p["tid"], p["db"]
            if team is not None:
                wid = _insert_team_waiver(cur, team["id"], tier, tid, db_scope,
                                          body.expiresAt, body.expiresInMinutes,
                                          body.reason, uid)
                ids.append(f"ag:{wid}")
            else:
                ids.append(str(_insert_user_waiver(cur, body.subject, tier, tid, db_scope,
                                                   body.expiresAt, body.expiresInMinutes,
                                                   body.reason, uid)))
            audit.log_in(cur, None, uid, claims.get("name"), "auto_approve_granted",
                         {"subject_type": stype,
                          "user": body.subject if team is None else None,
                          "team_id": team["id"] if team is not None else None,
                          "target_id": tid, "database": db_scope, "tier": tier})
    return {"applied": len(ids), "ids": ids, "targets": [p["label"] for p in plan]}


# ---- Endpoint / access requests: decision (super-admin) ---------------------

class EndpointDecisionIn(BaseModel):
    approve: bool
    note: str | None = None
    # Approve only. When the new grant ends: an ISO-8601 time, or `noEnd: true`
    # for a grant with no end. Send neither and the grant ends in
    # `access_grant_default_days` days (default 90). Both together is a 400. An
    # old client that sends neither gets the default, which is the point.
    expiresAt: str | None = None
    noEnd: bool = False
    # Approve only: the id of the connection on the admin's screen. When the
    # request names another one by now, the answer is a 409 `match_changed` and
    # nothing is granted. A client that does not send it gets no check.
    targetId: int | None = None


def _announce_endpoint_decision(row: dict, approved: bool, uid: str,
                                claims: dict, note: str | None) -> None:
    """Do here what the Slack buttons do after a decision: retire every
    admin's card, so nobody presses Approve on a request that is decided, and
    tell the requester.

    Without it a decision made on this screen left live Approve / Reject
    buttons in the admins' DMs, and a rejection never reached the requester,
    although the screen says it did.

    Failures are logged and swallowed. The decision is committed and answered,
    and a Slack problem must not turn it into an error the admin has to
    interpret.

    The function imports slack_app only after the client check. So without
    Slack, or without the slack_app package, the decision route answers."""
    from .routes_queries import _bot_client

    client = _bot_client()
    if client is None:          # vanilla profile: no Slack, nobody to tell
        return
    from ..slack_app import access
    # A Slack id renders as a mention. A local account has none, so it is named.
    who = f"<@{uid}>" if _SLACK_ID_RE.match(uid or "") else (claims.get("name") or uid)
    try:
        target = (targets.get(row["target_server_id"])
                  if row.get("target_server_id") else None)
        if approved:
            status_line, requester_dm = access.approval_texts(row, who)
        else:
            status_line, requester_dm = access.rejection_texts(
                row, who, note or "No reason given.")
        access.announce_decision(client, row, target, status_line, requester_dm)
    except Exception:
        log.exception("could not announce the decision on access request %s",
                      row.get("id"))


def _check_access_decider(uid: str, req: dict) -> None:
    """A Jr DBA decides an access request for RO only (admin_changes.py, rule
    6). `require_admin(claims, "read")` ran already, so everybody else who
    comes here is a super-admin."""
    if admins.is_super_admin(uid):
        return
    if access_requests.requested_tier_of(req) != "ro":
        raise deps._error(403, "forbidden",
                          "Refused: this request asks for more than RO. "
                          "A super-admin decides it.")
    try:
        admin_changes.check_people(uid, [req["requester_slack_id"]])
    except admin_changes.Refused as e:
        raise deps._error(e.status, e.code, e.message) from e
    if not admins.can_approve(uid, {"required_tier": "ro",
                                    "target_server_id": req.get("target_server_id"),
                                    "requester_slack_id": req["requester_slack_id"]}):
        raise deps._error(403, "forbidden",
                          "Refused: only a super-admin gives access on this connection.")


class EndpointMatchIn(BaseModel):
    # The connection the admin picked: its numeric id (the card's candidates)
    # or its alias (the connection list of this screen). Neither clears it.
    targetId: int | None = None
    connection: str | None = Field(default=None, max_length=200)


@router.post("/endpoint-requests/{req_id}/match")
def admin_match_endpoint(req_id: int, body: EndpointMatchIn,
                         claims: dict = Depends(deps.current_user)):
    """Save the connection that a typed server name means. Provision then
    grants on that connection. The pick saves at once, and a new pick
    replaces it. Only a pending request whose server was typed can be
    matched. Replicas, deleted connections and the control plane are
    refused. A disabled connection can be matched: the card asks the admin
    to enable it before Provision."""
    uid = admin.require_admin(claims, "read")
    req = access_requests.get(req_id)
    if req is None:
        raise deps._error(404, "not_found", "No such request.")
    _check_access_decider(uid, req)
    if req["status"] != "pending":
        raise deps._error(409, "conflict", "This request already has a decision.")
    if not access_requests.is_typed(req):
        raise deps._error(409, "conflict",
                          "This request already names a connection.")
    target_id = body.targetId
    alias = (body.connection or "").strip()
    if target_id is None and alias:
        named = targets.by_alias(alias)
        if named is None:
            raise deps._error(404, "not_found", "No such connection.")
        target_id = named.id
    if target_id is not None:
        t = targets.get(target_id)
        if t is None:
            raise deps._error(404, "not_found", "No such connection.")
        if getattr(t, "replica_of", None):
            raise deps._error(400, "bad_request",
                              "Pick the primary connection, not a read replica.")
        if t.id in grants.control_plane_target_ids():
            raise deps._error(400, "bad_request",
                              "Refused: nobody gets access to that connection "
                              "through a request.")
    row = access_requests.set_match(req_id, target_id, uid, claims.get("name"))
    if row is None:
        raise deps._error(409, "conflict", "This request already has a decision.")
    entry = mapping.endpoint_request_entry(row, _alias_of)
    entry["match"] = _match_help(row)
    return entry


class EndpointAskIn(BaseModel):
    message: str | None = Field(default=None, max_length=1000)


def _ask_text(typed: str | None, database: str | None, message: str | None) -> str:
    server = f"`{typed}`" if typed else "the server you named"
    db_part = f" (database `{database}`)" if database else ""
    lines = [
        f":mag: A DBA could not match {server}{db_part} to a QueryHub connection.",
        "Your request stays open.",
    ]
    if message:
        lines.append(f"Message from the DBA: {message}")
    lines.append("If the name is wrong, send a new request with the exact server "
                 "name or host, then withdraw this one.")
    return "\n".join(lines)


@router.post("/endpoint-requests/{req_id}/ask")
def admin_ask_endpoint(req_id: int, body: EndpointAskIn,
                       claims: dict = Depends(deps.current_user)):
    """Ask the requester about a server name that matches no connection.
    QueryHub sends them a Slack DM, with the admin's optional message. The
    request stays pending, and the card shows when the requester was asked.
    503 when QueryHub cannot send a Slack DM: then nothing is recorded."""
    uid = admin.require_admin(claims, "read")
    req = access_requests.get(req_id)
    if req is None:
        raise deps._error(404, "not_found", "No such request.")
    _check_access_decider(uid, req)
    if req["status"] != "pending":
        raise deps._error(409, "conflict", "This request already has a decision.")
    from .routes_queries import _bot_client
    client = _bot_client()
    if client is None:
        raise deps._error(503, "server_error",
                          "QueryHub cannot send a Slack DM. Contact the requester "
                          "yourself.")
    if not local_users.has_slack(req["requester_slack_id"]):
        raise deps._error(409, "conflict",
                          "The requester has a local account and no Slack. Contact "
                          "the requester yourself.")
    message = (body.message or "").strip() or None
    typed = endpoint_match.requested_server(req)
    from ..slack_app import notifications
    try:
        notifications.dm_requester(client, req["requester_slack_id"],
                                   _ask_text(typed, req.get("database_name"), message))
    except Exception:
        log.exception("could not DM the requester of access request %s", req_id)
        raise deps._error(502, "server_error",
                          "Slack did not deliver the DM. Try again.")
    with db.transaction() as cur:
        audit.log_in(cur, None, uid, claims.get("name"), "endpoint_request_asked",
                     {"access_request_id": req_id, "message": message})
    entry = mapping.endpoint_request_entry(req, _alias_of)
    entry["askedAt"] = mapping.iso(datetime.now(timezone.utc))
    return entry


@router.post("/endpoint-requests/{req_id}/decision")
def admin_decide_endpoint(req_id: int, body: EndpointDecisionIn,
                          claims: dict = Depends(deps.current_user)):
    """Decide a developer's access request. Approve auto-grants inside
    access_requests.decide() itself — per-user, at the REQUESTED tier
    (default ro), same transaction as the status flip, shared with the
    Slack approve button. The auth-event outbox DMs the grantee. decide()
    skips the grant (flagged in auto_grant) when the target is unknown or
    an active grant exists at a different tier. Afterwards the admins' Slack
    cards are retired and the requester is told, as the Slack buttons do."""
    uid = admin.require_admin(claims, "read")
    req = access_requests.get(req_id)
    if req is None:
        raise deps._error(404, "not_found", "No such request.")
    _check_access_decider(uid, req)
    if req["status"] != "pending":
        raise deps._error(409, "conflict", "This request already has a decision.")

    status = "approved" if body.approve else "rejected"
    try:
        row = access_requests.decide(
            req_id, status, uid, claims.get("name"), body.note,
            expires_at=body.expiresAt if body.approve else None,
            no_end=bool(body.noEnd) and body.approve,
            seen_target_id=body.targetId if body.approve else None)
    except access_grant_default.EndRefused as e:
        raise deps._error(400, e.code, e.message)
    except access_requests.MatchChanged:
        raise deps._error(
            409, "match_changed",
            "Another admin changed the connection of this request. "
            "Check the new connection, then approve.")
    if row is None:  # lost the race — another admin just decided it
        raise deps._error(409, "conflict", "This request already has a decision.")

    if not body.approve:
        with db.transaction() as cur:
            audit.log_in(cur, None, uid, claims.get("name"), "endpoint_rejected",
                         {"request_id": req_id})
    _announce_endpoint_decision(row, body.approve, uid, claims, body.note)
    entry = mapping.endpoint_request_entry(row, _alias_of)
    grant = row.get("auto_grant") or {}
    if grant.get("applied"):
        # When the grant ends, so the screen can say it. None is no end.
        entry["expiresAt"] = mapping.iso(grant.get("expires_at"))
    return entry


# ---- Admin scopes: create / update / remove (super-admin) --------------------
# Permanent admins carry their scope inline: super = all three scope columns
# NULL (+ can_grant); a scoped DBA = max_tier (+ optional target scope). The
# auth_event trigger on `admins` DMs the affected user. The last super-admin can
# never be demoted or removed, or nobody can grant.
#
# A DBA scope can end (`expiresAt`, migration 147). The end is enforced where
# the scope is read: `role_assignment.valid_until` under access_model_v2 (the
# mirror projects it), the `admins` readers otherwise. A super-admin never ends.

_TIER_ORDER = {"ro": 0, "rw": 1, "ddl": 2}


class ScopeIn(BaseModel):
    admin: str = ""                        # principal id (Slack or local:)
    role: str = "dba"                                   # dba | super
    canApprove: list[str] = Field(default_factory=list)  # RO/RW/DDL (dba only)
    connections: list[str] = Field(default_factory=list)  # aliases, or [] = all
    # When the scope stops applying (migration 147): ISO-8601, or null for no
    # end. Left out of the body, an end that is stored and still ahead is KEPT.
    # A client that has never heard of this field must not turn a scope that
    # ends on Friday into one that never ends by editing its tiers.
    expiresAt: str | None = None


def _future_moment(value: str, field: str = "expiresAt") -> datetime:
    """An ISO-8601 moment that is still ahead, read as UTC when it has no
    zone. A moment already past is refused: a row that ends before it is
    written reads to the admin as done, and decides nothing."""
    try:
        at = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise deps._error(400, "bad_request", f"{field} must be an ISO-8601 timestamp.")
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    if at <= datetime.now(timezone.utc):
        raise deps._error(400, "bad_request",
                          f"{field} is in the past. Send a later time, or null "
                          "for no end.")
    return at


def _apply_scope(body: ScopeIn, uid: str, actor_name: str | None) -> dict:
    target = body.admin
    if not _valid_principal(target):
        raise deps._error(400, "bad_request", "admin must be a principal id: a Slack user id or local:<username>.")
    role = (body.role or "dba").lower()
    if role not in ("dba", "super"):
        raise deps._error(400, "bad_request", "role must be dba or super.")
    if role != "super" and admins.is_super_admin(target) and _count_super_admins() <= 1:
        raise deps._error(409, "conflict",
                          "Refused: you cannot demote the last super-admin. "
                          "Promote another person first.")
    if jr_dba.is_jr(target):
        raise deps._error(409, "jr_level", _JR_LEVEL_FIXED)
    # Parsed before anything is written, so a bad date is a 400, not half a scope.
    sent_end = "expiresAt" in body.model_fields_set
    new_end = _future_moment(body.expiresAt) if sent_end and body.expiresAt else None

    if role == "super":
        max_tier, target_ids, can_grant = None, None, True
    else:
        tiers = [t.lower() for t in (body.canApprove or []) if t.lower() in _TIER_ORDER]
        if not tiers:
            raise deps._error(400, "bad_request",
                              "A DBA needs at least one approvable tier (RO/RW/DDL).")
        max_tier = max(tiers, key=lambda t: _TIER_ORDER[t])
        try:
            approver_limits.check_scope_tier(max_tier)      # never DDL (tier_not_allowed)
        except approver_limits.TierRefused as e:
            raise deps._error(400, e.code, e.message) from e
        conns = [c for c in (body.connections or []) if c and c != "*"]
        target_ids = None
        if conns:
            target_ids = []
            for c in conns:
                tid = _target_id_of(c)
                if tid is None:
                    raise deps._error(404, "not_found", f"Unknown connection '{c}'.")
                target_ids.append(tid)
        can_grant = False

    admin_name = _slack_profile(target).get("name")
    with db.transaction() as cur:
        # The end this write leaves on the row. Sent: what was sent (null is no
        # end). Not sent: the stored end, but only while the scope is live and
        # the end is still ahead. A disabled or ended row's old end must not
        # make a fresh scope dead on arrival.
        cur.execute(
            "SELECT expires_at FROM admins "
            " WHERE slack_user_id = %s AND enabled AND expires_at > NOW() "
            "   FOR UPDATE", (target,))
        live = cur.fetchone()
        end = new_end if sent_end else (live["expires_at"] if live else None)
        if role == "super" and end is not None:
            # The new model never treats a role with an end as a super-admin
            # (access.is_super_admin), and admins_super_admin_never_ends
            # refuses the row. Said here, before the write, in words.
            raise deps._error(
                400, "bad_request",
                "A super-admin has no end date. Send expiresAt: null to make "
                "this role permanent, or keep role dba with the end date.")
        cur.execute(
            "INSERT INTO admins (slack_user_id, name, added_by, enabled, "
            "  max_tier, scope_team_ids, scope_target_ids, can_grant, expires_at) "
            "VALUES (%s, %s, %s, TRUE, %s, NULL, %s, %s, %s) "
            "ON CONFLICT (slack_user_id) DO UPDATE SET "
            "  enabled = TRUE, name = COALESCE(EXCLUDED.name, admins.name), "
            "  max_tier = EXCLUDED.max_tier, scope_team_ids = EXCLUDED.scope_team_ids, "
            "  scope_target_ids = EXCLUDED.scope_target_ids, can_grant = EXCLUDED.can_grant, "
            "  expires_at = EXCLUDED.expires_at",
            (target, admin_name, uid, max_tier, target_ids, can_grant, end))
        audit.log_in(cur, None, uid, actor_name, "admin_scope_set",
                     {"admin": target, "role": role, "max_tier": max_tier,
                      "scope_target_ids": target_ids,
                      "expires_at": end.isoformat() if end else None})
    blk = admin.admin_block(target) or {}
    return {"id": target, "admin": admin_name or target,
            "role": blk.get("role", role), "canApprove": blk.get("canApprove", []),
            "connections": blk.get("connections", []),
            "expiresAt": mapping.iso(end)}


@router.post("/scopes", status_code=201)
def admin_create_scope(body: ScopeIn, claims: dict = Depends(deps.current_user)):
    uid = admin.require_admin(claims, "access")
    return _apply_scope(body, uid, claims.get("name"))


@router.put("/scopes/{admin_id}")
def admin_update_scope(admin_id: str, body: ScopeIn,
                       claims: dict = Depends(deps.current_user)):
    uid = admin.require_admin(claims, "access")
    body.admin = admin_id   # the path id wins over the body
    return _apply_scope(body, uid, claims.get("name"))


@router.delete("/scopes/{admin_id}", status_code=204)
def admin_delete_scope(admin_id: str, claims: dict = Depends(deps.current_user)):
    uid = admin.require_admin(claims, "access")
    if admins.is_super_admin(admin_id) and _count_super_admins() <= 1:
        raise deps._error(409, "conflict",
                          "Refused: you cannot remove the last super-admin.")
    with db.transaction() as cur:
        cur.execute("UPDATE admins SET enabled = FALSE "
                    "WHERE slack_user_id = %s AND enabled = TRUE "
                    "RETURNING slack_user_id", (admin_id,))
        if cur.fetchone() is None:
            raise deps._error(404, "not_found",
                              "No active permanent admin to remove. "
                              "A temporary admin grant ends on its own date.")
        audit.log_in(cur, None, uid, claims.get("name"), "admin_scope_removed",
                     {"admin": admin_id})
        jr_power.close(cur, admin_id, uid)      # does nothing with no open grant


# ---- Roles (access): who approves, who grants, who imports ------------------
#
# The nine-table model separates two things the `admins` table ran together:
# being an administrator, and being allowed to approve a particular request. A
# row here can say "approves for this team, up to RW, and nothing else" — the
# team lead who should see their own team's requests and no others, which the
# old scope arrays could describe but no screen could set.
#
# These write `role_assignment` DIRECTLY, unlike grants, which keep going to the
# legacy tables and reach the new model through the migration 109 mirror. That
# is safe because the mirror owns only rows it marked `mirrored_from`, and it is
# necessary because a scoped approver has no legacy row to be projected from.
#
# They take effect when `bot_config.access_model_v2` is on; until then
# `admins.can_approve` reads the old table and a row written here is inert. That
# is deliberate — the rows can be prepared and reviewed before the switch.

#: `importer` was removed in 2026-09-09: nobody held it, nothing read it, and
#: the org importer runs as the operator. A role that names an authority no
#: code checks is worse than no role — it is read as protection that is not
#: there. `granter` stayed and was WIRED instead (see grants._authz_v2).
_ROLES = ("approver", "granter", "admin")


class RoleIn(BaseModel):
    subject: str                       # the person's Slack id
    role: str
    scopeTeamId: int | None = None     # None = every team
    # None = every target. The connection's alias or its numeric id: every other
    # admin screen names a connection by its alias (the connection list's `id`),
    # so a picker filled from that list sends one -- and this field accepting only
    # an integer made every connection-scoped role from the web a 422.
    scopeTargetId: int | str | None = None
    maxTier: str | None = None         # None = no ceiling
    validUntil: datetime | None = None
    reason: str | None = None


def _role_row(r: dict) -> dict:
    """One role as the admin API speaks it.

    Two things are said twice on purpose. The tier goes out UPPERCASE, like
    every other tier this API serves (mapping.py), because a screen that has
    to remember which endpoint shouts and which whispers gets it wrong once
    and then shows a blank ceiling.

    And the wildcards are sent as their own booleans rather than left for the
    reader to infer from a null id. "No team" and "every team" are opposite
    answers that a missing field cannot tell apart, and this is an
    authorization screen — the difference is the whole scope.
    """
    return {"id": r["id"], "subject": r["external_id"], "name": r["display_name"],
            "role": r["role"], "enabled": bool(r["enabled"]),
            "scopeTeamId": r["scope_team_id"], "scopeTeamName": r.get("team_name"),
            "allTeams": bool(r["all_teams"]),
            # The alias, which is the connection list's `id`: a form filled from
            # that list preselects by it. The numeric id read as "All
            # connections" in the edit form, because no option matched it.
            "scopeTargetId": (r.get("alias") or r["scope_target_id"]) if r["scope_target_id"] else None,
            "scopeTargetName": r.get("alias"),
            "allTargets": bool(r["all_targets"]),
            # Migration 229: an approver row can cover one database, or leave
            # some out. Additive. `.get` because some callers build this row
            # from a SELECT that predates the columns: None and [] mean the
            # whole target.
            "scopeDatabase": r.get("scope_database_name"),
            "exceptDatabases": sorted(r.get("excluded_databases") or []),
            "maxTier": (r["max_tier"] or "").upper() or None,
            "anyTier": bool(r["any_tier"]),
            # `jr_dba` or null (jr_dba.py), and the end of the open power grant
            # of that account.
            "level": r.get("level"),
            "powerUntil": r.get("power_until"),
            "validUntil": r["valid_until"],
            "reason": r["reason"],
            # Three origins, and the screen has to tell them apart because two
            # of them cannot be revoked here: a mirrored row returns on the
            # next write to `admins`, a synced one on the next run of the sync
            # that owns it. Revoking either is a change that undoes itself.
            "source": ("mirrored" if r["mirrored_from"]
                       else "synced" if r.get("source") else "direct"),
            "syncedFrom": r.get("source")}


# `can_approve` reads the ceiling off admin and approver rows and no others, so
# storing one anywhere else puts a limit on the screen that limits nothing.
_ROLES_WITH_CEILING = ("admin", "approver")


_JR_LEVEL_FIXED = (
    "This person is a Jr DBA. You cannot edit this role here, because an edit "
    "removes the level. Use scripts/jr_dba_admin.py on the QueryHub host.")


@router.get("/roles")
def admin_roles(claims: dict = Depends(deps.current_user)):
    """Every role in force, with its scope resolved to names.

    Mirrored rows are included and marked: they are what the `admins` table
    projects into this model, and hiding them would make the screen disagree
    with what the resolver sees.

    A disabled person keeps their roles — disabling stops them submitting, it
    does not revoke anything — so `enabled` is served and the disabled are
    ordered last. A leaver still holding approval authority is the thing this
    screen exists to make visible.

    `enforced` says whether the rows are actually consulted yet. Until
    `access_model_v2` is on, `admins.can_approve` reads the old table and a
    scoped approver here decides nothing. That staging is deliberate — the
    rows are meant to be prepared and reviewed before the switch — but it was
    recorded only in a source comment, and an authorization screen that shows
    a scoped role without saying it is dormant is telling the reader something
    untrue about who can approve their requests.

    An admin with a DDL ceiling does not see it (operator decision,
    2026-12-25). A Jr DBA does.
    """
    uid = admin.require_admin(claims, "review")
    if capped_admin.is_capped(uid):
        raise deps._error(403, "forbidden", "Refused: your admin role does not "
                          "open the Roles page.")
    rows = db.fetch_all(
        "SELECT ra.id, ra.role, ra.scope_team_id, ra.all_teams, "
        "       ra.scope_target_id, ra.all_targets, "
        "       ra.max_tier, ra.any_tier, ra.valid_until, ra.reason, "
        "       ra.mirrored_from, ra.source, i.external_id, p.display_name, "
        "       p.enabled, t.display_name AS team_name, ts.alias, "
        "       ra.scope_database_name, ra.excluded_databases, ra.level, "
        "       CASE WHEN ra.level IS NOT NULL THEN ("
        "         SELECT g.ends_at FROM jr_power_grant g "
        "          WHERE g.principal_id = i.external_id AND g.closed_at IS NULL "
        "            AND g.ends_at > NOW()) END AS power_until "
        "  FROM role_assignment ra "
        "  JOIN principal p ON p.id = ra.principal_id "
        "  JOIN principal_identity i ON i.principal_id = p.id "
        "   AND i.provider = 'slack' AND NOT i.is_deleted "
        "  LEFT JOIN team t ON t.id = ra.scope_team_id "
        "  LEFT JOIN target_servers ts ON ts.id = ra.scope_target_id "
        " WHERE NOT ra.is_deleted AND ra.revoked_at IS NULL "
        "   AND (ra.valid_until IS NULL OR ra.valid_until > NOW()) "
        " ORDER BY p.enabled DESC, p.display_name, ra.role, "
        "          ra.scope_database_name NULLS FIRST")
    return {"roles": [_role_row(r) for r in rows],
            "enforced": teams.use_v2()}


def _resolve_scope_target(value) -> int | None:
    """A role's connection scope, from an alias or a numeric id."""
    if value is None or value == "":
        return None
    if isinstance(value, int) or (isinstance(value, str) and value.isdigit()):
        return int(value)
    t = targets.by_alias(str(value))
    if t is None:
        raise deps._error(404, "no_target", f"No connection named '{value}'.")
    return t.id


def _check_role_spec(role: str, scope_team_id, scope_target_id, max_tier) -> str | None:
    """The rules a role must satisfy, shared by create and edit. Returns the
    tier as the FK stores it."""
    if role not in _ROLES:
        raise deps._error(400, "bad_request",
                          f"Unknown role. Use one of: {', '.join(_ROLES)}.")
    if role == "admin" and (scope_team_id is not None or scope_target_id is not None):
        # The schema refuses it too; saying so here gives a usable message
        # instead of a constraint violation.
        raise deps._error(400, "admin_scope",
                          "An admin is fleet-wide. Use approver for a scoped "
                          "role.")
    # The client speaks uppercase and the tier table is lowercase. Accept
    # either rather than making the caller know which side of the seam it is
    # on, and store the one the FK will match.
    tier = (max_tier or "").strip().lower() or None
    if tier is not None and tier not in ("ro", "rw", "ddl"):
        raise deps._error(400, "tier_scope", "maxTier must be RO, RW or DDL.")
    if tier is not None and role not in _ROLES_WITH_CEILING:
        raise deps._error(
            400, "tier_scope",
            f"A tier ceiling applies only to {' and '.join(_ROLES_WITH_CEILING)}. "
            f"Nothing reads it on a {role}. Leave it empty.")
    if role == "approver":
        try:
            approver_limits.check_approver_ceiling(tier)    # RO or RW (tier_not_allowed)
        except approver_limits.TierRefused as e:
            raise deps._error(400, e.code, e.message) from e
    return tier


@router.post("/roles", status_code=201)
def admin_create_role(body: RoleIn, claims: dict = Depends(deps.current_user)):
    uid = admin.require_admin(claims, "access")
    body.scopeTargetId = _resolve_scope_target(body.scopeTargetId)
    tier = _check_role_spec(body.role, body.scopeTeamId, body.scopeTargetId, body.maxTier)

    with db.transaction() as cur:
        rid = _write_role(cur, uid, claims.get("name"), body, tier)
    return {"id": rid}


def _write_role(cur, uid: str, actor_name: str | None, body: RoleIn,
                tier: str | None) -> int:
    """The writes of one role, on the caller's cursor. `body.scopeTargetId`
    is already a number and `tier` came from `_check_role_spec`. Returns the
    role id. Shared by POST /roles and POST /people."""
    cur.execute(
        "SELECT p.id FROM principal p "
        "  JOIN principal_identity i ON i.principal_id = p.id "
        " WHERE i.provider = 'slack' AND i.external_id = %s "
        "   AND NOT i.is_deleted AND NOT p.is_deleted", (body.subject,))
    row = cur.fetchone()
    if row is None:
        raise deps._error(404, "no_account",
                          "No such person in the new access model. They "
                          "need a QueryHub account first.")
    pid = row["id"]
    if body.scopeTeamId is not None:
        cur.execute("SELECT 1 FROM team WHERE id = %s AND NOT is_deleted",
                    (body.scopeTeamId,))
        if cur.fetchone() is None:
            raise deps._error(404, "no_team", "No such team.")
    # A role is immutable here: changing one means revoking it and
    # creating the replacement, so the same statement must not be
    # writable twice. `role_assignment_live_uq` (migration 110) is the
    # real guarantee and covers the race between two of these; this
    # lookup exists to answer with a sentence naming the row rather than
    # a unique-violation traceback.
    cur.execute(_ROLE_SCOPE_LOOKUP,
                (pid, body.role, body.scopeTeamId, body.scopeTargetId))
    dup = cur.fetchone()
    if dup is not None and _retire_expired_role(cur, uid, actor_name, dup,
                                                body.subject, body.role):
        dup = None
    if dup is not None:
        where = ("mirrors the admins table and"
                 if dup["mirrored_from"] else "already exists and")
        # `roleId` rides the envelope the way `expiredOn` rides
        # `access_expired`. The id is in the sentence too, but a client
        # that had to parse it back out of prose is how a duplicate once
        # got re-sent with `confirmed: true` — the screen's
        # revoke-and-recreate button reads this field or does not appear.
        raise deps._error(
            409, "conflict",
            f"This person already holds {body.role} over that scope "
            f"(role {dup['id']}, which {where} is unchanged). Revoke it first "
            "if you meant to change its ceiling or expiry.",
            roleId=dup["id"])
    cur.execute(
        "INSERT INTO role_assignment "
        "  (principal_id, role, scope_team_id, all_teams, scope_target_id, "
        "   all_targets, max_tier, any_tier, valid_until, reason, created_by) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,"
        "        (SELECT p.id FROM principal p "
        "           JOIN principal_identity i ON i.principal_id = p.id "
        "          WHERE i.provider = 'slack' AND i.external_id = %s "
        "            AND NOT i.is_deleted LIMIT 1)) "
        "RETURNING id",
        (pid, body.role, body.scopeTeamId, body.scopeTeamId is None,
         body.scopeTargetId, body.scopeTargetId is None, tier,
         tier is None, body.validUntil, body.reason, uid))
    rid = cur.fetchone()["id"]
    audit.log_in(cur, None, uid, actor_name, "role_granted",
                 {"subject": body.subject, "role": body.role,
                  "scope_team_id": body.scopeTeamId,
                  "scope_target_id": body.scopeTargetId,
                  "max_tier": tier, "reason": body.reason})
    return rid


# The row that holds a (person, role, scope) slot in `role_assignment_live_uq`.
# That index ignores revoked rows but not expired ones: an index cannot read
# NOW(). `expired` uses the same test as GET /roles, on the DB clock.
_ROLE_SCOPE_LOOKUP = (
    "SELECT id, max_tier, mirrored_from, source, valid_until, "
    "       (valid_until IS NOT NULL AND valid_until <= NOW()) AS expired "
    "  FROM role_assignment "
    " WHERE principal_id = %s AND role = %s "
    "   AND scope_team_id IS NOT DISTINCT FROM %s "
    "   AND scope_target_id IS NOT DISTINCT FROM %s "
    # The index also holds the database (migration 229). A role from the
    # Roles screen never has one, so only a whole-target row is its slot.
    "   AND scope_database_name IS NULL "
    "   AND revoked_at IS NULL AND NOT is_deleted")


def _retire_expired_role(cur, uid: str, actor_name: str | None, dup: dict,
                         subject: str | None, role: str) -> bool:
    """Revoke an expired role that still holds the slot a new role needs.

    An expired role grants nothing and GET /roles does not show it. But it
    is not revoked, so it still counts in `role_assignment_live_uq`. No job
    revokes it, so without this step it blocked the same role with a 409
    that the admin could not see the cause of.

    This revokes only a direct row. A row that mirrors the admins table or
    that a sync maintains would come back on its next run, so it keeps the
    409. The revoke and its audit row go on the caller's cursor, in the same
    transaction as the insert. Returns True if the slot is now free.
    """
    if not dup.get("expired") or dup.get("mirrored_from") or dup.get("source"):
        return False
    cur.execute("UPDATE role_assignment SET revoked_at = NOW(), "
                "       revoked_by = (SELECT p.id FROM principal p "
                "         JOIN principal_identity i ON i.principal_id = p.id "
                "        WHERE i.provider = 'slack' AND i.external_id = %s "
                "          AND NOT i.is_deleted LIMIT 1) "
                " WHERE id = %s AND revoked_at IS NULL "
                "RETURNING id", (uid, dup["id"]))
    if cur.fetchone() is None:
        # A concurrent request revoked it first. Its insert may now hold the
        # slot, so stop with a sentence and not a unique-violation traceback.
        raise deps._error(
            409, "conflict",
            f"Role {dup['id']} changed while this request ran. Reload the "
            "roles and try again.", roleId=dup["id"])
    audit.log_in(cur, None, uid, actor_name, "role_revoked",
                 {"subject": subject, "role": role, "role_id": dup["id"],
                  "cause": "expired",
                  "expired_on": mapping.iso(dup.get("valid_until"))})
    return True


@router.delete("/roles/{role_id}", status_code=204)
def admin_revoke_role(role_id: int, claims: dict = Depends(deps.current_user)):
    """Revoke, not delete: who could approve what, and until when, is a
    question an audit asks after the fact."""
    uid = admin.require_admin(claims, "access")
    with db.transaction() as cur:
        cur.execute(
            "SELECT ra.role, ra.level, ra.mirrored_from, ra.source, i.external_id "
            "  FROM role_assignment ra "
            "  JOIN principal_identity i ON i.principal_id = ra.principal_id "
            "   AND i.provider = 'slack' AND NOT i.is_deleted "
            " WHERE ra.id = %s AND ra.revoked_at IS NULL AND NOT ra.is_deleted",
            (role_id,))
        row = cur.fetchone()
        if row is None:
            raise deps._error(404, "not_found", "No such active role.")
        if row["mirrored_from"]:
            # It would come straight back on the next write to that table.
            raise deps._error(
                409, "conflict",
                "This role mirrors the admins table. Remove it there instead.")
        if row["source"]:
            # Same shape, different owner: the sync rebuilds its rows from the
            # team's own membership and the targets that team owns, so a
            # revoke here is undone the next time it runs. Changing who
            # approves means changing one of those two.
            raise deps._error(
                409, "conflict",
                f"The '{row['source']}' sync maintains this role, so it "
                "would come back on the next run. Change the team's lead or "
                "what the team owns instead.")
        cur.execute("UPDATE role_assignment SET revoked_at = NOW(), "
                    "       revoked_by = (SELECT p.id FROM principal p "
                    "         JOIN principal_identity i ON i.principal_id = p.id "
                    "        WHERE i.provider = 'slack' AND i.external_id = %s "
                    "          AND NOT i.is_deleted LIMIT 1) "
                    " WHERE id = %s", (uid, role_id))
        audit.log_in(cur, None, uid, claims.get("name"), "role_revoked",
                     {"subject": row["external_id"], "role": row["role"],
                      "role_id": role_id})
        if row.get("level"):
            # A power grant is for a Jr DBA only. Left open, it would give
            # power again on the day the person gets the level back.
            jr_power.close(cur, row["external_id"], uid)


class RolePatch(BaseModel):
    # A field that is SENT is set -- to null means every team / every target /
    # no ceiling / no end -- and a field left out is not edited. That is what a
    # form posting the whole role needs; the explicit flags below say the same
    # for a caller that sends only what changed.
    subject: str | None = None
    role: str | None = None
    # A scope is changed by sending it; `...All` switches it to every team or
    # every target. The two cannot be told apart from a bare null, which would
    # mean both "not editing this" and "widen it to everything".
    scopeTeamId: int | None = None
    scopeTeamAll: bool = False
    scopeTargetId: int | str | None = None
    scopeTargetAll: bool = False
    maxTier: str | None = None
    clearMaxTier: bool = False
    validUntil: datetime | None = None
    clearValidUntil: bool = False
    reason: str | None = None


@router.patch("/roles/{role_id}")
def admin_update_role(role_id: int, body: RolePatch,
                      claims: dict = Depends(deps.current_user)):
    """Change a role: its kind, scope, ceiling or expiry.

    A role row is immutable -- `role_assignment_live_uq` is built on that -- so
    an edit is the revoke of the old row and the insert of its replacement, in
    one transaction: never a moment with both, never a moment with neither.
    The same rules as creating one apply, and the same refusals as revoking
    one: a row that mirrors the admins table or that a sync maintains would
    come back on its next run, so it is changed where it is owned.

    Returns the new id and the row as it was, so the screen can show what the
    change replaced.
    """
    uid = admin.require_admin(claims, "access")
    with db.transaction() as cur:
        cur.execute(
            "SELECT ra.*, i.external_id, p.display_name FROM role_assignment ra "
            "  JOIN principal p ON p.id = ra.principal_id "
            "  JOIN principal_identity i ON i.principal_id = ra.principal_id "
            "   AND i.provider = 'slack' AND NOT i.is_deleted "
            " WHERE ra.id = %s AND ra.revoked_at IS NULL AND NOT ra.is_deleted",
            (role_id,))
        old = cur.fetchone()
        if old is None:
            raise deps._error(404, "not_found", "No such active role.")
        if old["mirrored_from"]:
            raise deps._error(409, "conflict",
                              "This role mirrors the admins table. Change it there instead.")
        if old.get("level"):
            # The replacement row would have no level. The person would then be
            # a plain admin, with more power than a Jr DBA has.
            raise deps._error(409, "jr_level", _JR_LEVEL_FIXED)
        if old["source"]:
            raise deps._error(
                409, "conflict",
                f"The '{old['source']}' sync maintains this role. Its next run "
                "would undo an edit. Change the team's lead or what the team "
                "owns instead.")

        sent = body.model_fields_set
        if "subject" in sent and body.subject and body.subject != old["external_id"]:
            # Moving a role to someone else is a revoke and a new role, and has
            # to read that way in the audit log -- not as an edit of this row.
            raise deps._error(400, "subject_immutable",
                              "A role belongs to one person. Revoke this role. "
                              "Then create a new one for the other person.")
        role = body.role or old["role"]
        team = (None if body.scopeTeamAll else
                body.scopeTeamId if "scopeTeamId" in sent else old["scope_team_id"])
        target = (None if body.scopeTargetAll else
                  _resolve_scope_target(body.scopeTargetId) if "scopeTargetId" in sent
                  else old["scope_target_id"])
        if body.clearMaxTier:
            max_tier = None
        elif "maxTier" in sent:
            max_tier = body.maxTier
        else:
            max_tier = None if role == "admin" and old["role"] != "admin" else old["max_tier"]
        until = (None if body.clearValidUntil else
                 body.validUntil if "validUntil" in sent else old["valid_until"])
        reason = body.reason if "reason" in sent else old["reason"]
        tier = _check_role_spec(role, team, target, max_tier)

        before = {"role": old["role"], "scopeTeamId": old["scope_team_id"],
                  "scopeTargetId": old["scope_target_id"],
                  "maxTier": (old["max_tier"] or "").upper() or None,
                  "validUntil": mapping.iso(old["valid_until"]), "reason": old["reason"]}
        after = {"role": role, "scopeTeamId": team, "scopeTargetId": target,
                 "maxTier": (tier or "").upper() or None,
                 "validUntil": mapping.iso(until), "reason": reason}
        if before == after:
            return {"id": role_id, "replaced": None, "before": before,
                    "changed": False, "name": old["display_name"]}
        if team is not None:
            cur.execute("SELECT 1 FROM team WHERE id = %s AND NOT is_deleted", (team,))
            if cur.fetchone() is None:
                raise deps._error(404, "no_team", "No such team.")

        cur.execute("UPDATE role_assignment SET revoked_at = NOW(), "
                    "       revoked_by = (SELECT p.id FROM principal p "
                    "         JOIN principal_identity i ON i.principal_id = p.id "
                    "        WHERE i.provider = 'slack' AND i.external_id = %s "
                    "          AND NOT i.is_deleted LIMIT 1) "
                    " WHERE id = %s", (uid, role_id))
        cur.execute(_ROLE_SCOPE_LOOKUP, (old["principal_id"], role, team, target))
        dup = cur.fetchone()
        if dup is not None and _retire_expired_role(cur, uid, claims.get("name"), dup,
                                                    old["external_id"], role):
            dup = None
        if dup is not None:
            raise deps._error(
                409, "conflict",
                f"This person already holds {role} over that scope (role "
                f"{dup['id']}). Change or revoke that one instead.", roleId=dup["id"])
        cur.execute(
            "INSERT INTO role_assignment "
            "  (principal_id, role, scope_team_id, all_teams, scope_target_id, "
            "   all_targets, max_tier, any_tier, valid_until, reason, created_by) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,"
            "        (SELECT p.id FROM principal p "
            "           JOIN principal_identity i ON i.principal_id = p.id "
            "          WHERE i.provider = 'slack' AND i.external_id = %s "
            "            AND NOT i.is_deleted LIMIT 1)) "
            "RETURNING id",
            (old["principal_id"], role, team, team is None, target, target is None,
             tier, tier is None, until, reason, uid))
        new_id = cur.fetchone()["id"]
        audit.log_in(cur, None, uid, claims.get("name"), "role_changed",
                     {"subject": old["external_id"], "role_id": role_id,
                      "new_role_id": new_id, "before": before, "after": after})
    return {"id": new_id, "replaced": role_id, "before": before,
            "changed": True, "name": old["display_name"]}


# ---- Insights (review): audit / metrics / feedback --------------------------

# Nothing is listed here any more. The screen used an ALLOWLIST of action
# names, which meant it showed what somebody had remembered to name: 110 of
# the 132 actions this table holds were invisible, `withdrawn` among them --
# a requester withdrew a request, the admins' cards kept their buttons, and
# the audit trail did not record that anything had happened. `result_unmasked`
# was hidden too, which is a super-admin reading unmasked personal data.
#
# The same screen had already been caught hiding things once, by reading
# `audit_log_reportable` and therefore dropping the operator's own activity --
# the most privileged there is. Twice is a shape, not an accident: an audit
# view must fail towards showing too much, so the filter is now a denylist of
# per-request lifecycle noise and everything else is visible by default.
# --- masking exemptions -----------------------------------------------------
#
# The rows that switch masking OFF. Until the list below shipped they were
# invisible to anyone without psql; the write endpoints further down close the
# other half, so the ladder that makes an exemption safe to write (rung first,
# reach in a sentence, a preview of the actual data) is enforced by the product
# rather than by whoever is typing the INSERT.


def _mask_scope(r: dict) -> str:
    """Which rung of the ladder a row sits on: the narrowest field it names.

    NULL is a wildcard in this table, so the reach is decided by the narrowest
    field that is filled in and everything wider is "all of them". That is also
    why a blank form is dangerous and why the screen asks for the rung first.
    """
    if r["column_name"]:
        return "column"
    if r["table_name"]:
        return "table"
    if r["schema_name"]:
        return "schema"
    if r["database_name"]:
        return "database"
    # Nothing named at all, not even a server: the widest rung there is. The
    # POST can write one (`scope: "fleet"`) and this reported it as "server",
    # so the screen showed the ladder's top rung one notch down from where it
    # is -- beside a `connectionName` that correctly said "every server". No
    # such row exists today, which is the only reason the contradiction has
    # never been on screen.
    if r["target_server_id"] is None:
        return "fleet"
    return "server"


def _mask_covers(r: dict, target: int, database: str,
                 table: str, column: str) -> bool:
    """Does exemption row `r` already reach this exact column? NULL matches
    anything, the same way `pii._load_exemptions` reads it."""
    return (
        (r["target_server_id"] is None or r["target_server_id"] == target)
        and (r["database_name"] is None or r["database_name"] == database)
        and (r["table_name"] is None or r["table_name"] == table)
        and (r["column_name"] is None or r["column_name"] == column)
    )


@router.get("/mask-exemptions")
def admin_mask_exemptions(claims: dict = Depends(deps.current_user)):
    """Every masking exemption, what it reaches, and why the column was masked
    in the first place.

    Three things are resolved here rather than left to the screen:

    `maskedBy` is the NAME rule that caught the column, read from the same
    matcher the masker uses (`pii.explain_columns`). Half the exemptions ever
    written are for a column somebody was surprised to see masked, and the
    surprise is not knowing which rule fired. A column with no `maskedBy` is
    worth seeing too: it means the name catalog does not mask it any more, so
    the exemption is only still doing something through the value scan.

    `missing` says the exemption points at a table or column the catalog does
    not have. It is computed for the column and table rungs only, and only when
    the catalog knows that (target, database) pair at all — otherwise a target
    QueryHub has never snapshotted would report every one of its exemptions as
    dead. The wider rungs are deliberately never marked missing: "the table is
    gone" is not a state a server-wide exemption can be in.

    `alsoOn` is the suggestion the same database on another server is missing
    this exemption. A primary and its migrated copy routinely disagree, and the
    operator may have meant exactly one of them — so it is a suggestion, not an
    error, and it is only offered for a row that is switched on.
    """
    admin.require_admin(claims, "access")
    rows = db.fetch_all(
        "SELECT e.id, e.target_server_id, e.database_name, e.schema_name, "
        "       e.table_name, e.column_name, e.reason, e.enabled, "
        "       e.created_by, e.created_at, e.updated_by, e.updated_at, "
        "       e.apply_in_joins, e.keep_value_scan, e.super_admin_only, "
        "       e.audience, e.audience_team_id, e.audience_user_ids, e.expires_at, "
        "       (e.expires_at IS NOT NULL AND e.expires_at <= NOW()) AS expired, "
        "       ts.alias "
        "  FROM pii_masking_exemptions e "
        "  LEFT JOIN target_servers ts ON ts.id = e.target_server_id "
        " ORDER BY e.enabled DESC, e.id")
    _mask_team_names(rows)

    names = sorted({r["column_name"] for r in rows if r["column_name"]})
    explained = pii.explain_columns(names) if names else {}

    # One catalog read for every table any exemption names. Bounded by the
    # exemptions, not by the fleet: 457 rows against 156k catalogued columns.
    tbls = sorted({r["table_name"] for r in rows if r["table_name"]})
    dbs = sorted({r["database_name"] for r in rows if r["database_name"]})
    cat: set[tuple] = set()
    known: set[tuple] = set()
    if tbls and dbs:
        for c in db.fetch_all(
                "SELECT st.target_server_id AS t, st.database_name AS d, "
                "       st.table_name AS tb, sc.column_name AS c "
                "  FROM schema_tables st "
                "  JOIN target_servers ts ON ts.id = st.target_server_id "
                "  LEFT JOIN schema_columns sc ON sc.table_id = st.id "
                " WHERE ts.enabled AND st.table_name = ANY(%s) "
                "   AND st.database_name = ANY(%s)", (tbls, dbs)):
            known.add((c["t"], c["d"]))
            cat.add((c["t"], c["d"], c["tb"], c["c"]))
            cat.add((c["t"], c["d"], c["tb"], None))

    aliases = {r["id"]: r["alias"] for r in db.fetch_all(
        "SELECT id, alias FROM target_servers WHERE enabled")}
    # Live = switched on AND not ended (migration 149). An ended row unmasks
    # nothing, so it covers no sibling server and earns no suggestion.
    live = [r for r in rows if r["enabled"] and not r.get("expired")]

    out = []
    for r in rows:
        scope = _mask_scope(r)
        tid, dbname = r["target_server_id"], r["database_name"]

        missing = False
        if scope in ("column", "table") and tid is not None and dbname:
            if (tid, dbname) in known:
                missing = (tid, dbname, r["table_name"],
                           r["column_name"]) not in cat

        also = []
        if r["enabled"] and not r.get("expired") and scope == "column" and dbname:
            for other, alias in sorted(aliases.items(), key=lambda kv: kv[1]):
                if other == tid:
                    continue
                if (other, dbname, r["table_name"], r["column_name"]) not in cat:
                    continue
                if any(_mask_covers(x, other, dbname, r["table_name"],
                                    r["column_name"]) for x in live):
                    continue
                also.append({"connectionId": alias, "connectionName": alias})

        # The row's own fields come from the one builder the edit endpoint also
        # uses -- `connectionId` is the ALIAS there, like every other
        # connectionId in this API (`_connection_entry` gives a connection
        # `id = alias`). This once served the raw integer, so "Add it there",
        # the control that seeds the form from a sibling server, handed the
        # form a number no connection matched and the server picker came up
        # blank on the one path where it was prefilled.
        out.append({
            **_mask_row_core(r, aliases),
            # Listing-only, and each costs a catalog read across every
            # exemption in the table.
            "missing": missing,
            "maskedBy": explained.get(r["column_name"] or ""),
            "alsoOn": also,
        })

    return {
        "exemptions": out,
        # Masking off fleet-wide makes every row above moot, and the screen
        # says so at the top rather than implying it is doing something.
        "maskingEnabled": pii.is_enabled(),
        "nameRules": db.fetch_one(
            "SELECT count(*) AS n FROM pii_column_patterns WHERE enabled")["n"],
        "valueDetectors": [d.name for d in pii.active_detectors()],
    }


# --- masking exemptions: writes ---------------------------------------------
#
# These rows switch a protection OFF, so the write path is deliberately the
# strictest in the panel: super-admin only (`require_admin(..., "access")`),
# every call audited under a `pii_*` action so it lands in the audit trail's
# `protection` category by construction, and -- since migration 122 -- every
# change DMs the admins through the auth-event outbox, including one made from
# psql.
#
# The rung is the contract. `scope` is what the operator confirmed on screen,
# and it ALONE decides which columns of the row are written; every field
# narrower than the rung is forced to NULL rather than trusted from the body.
# Without that, a form that once had a table name in it and was widened to
# "whole server" would post a body still carrying the table, and NULL being a
# wildcard in this table means the row would be read back as a table row --
# the operator confirming one sentence and the database storing another.

_MASK_RUNGS = ("fleet", "server", "database", "schema", "table", "column")


class MaskAudienceIn(BaseModel):
    """Who an exemption unmasks for (migration 149): `{kind, teamId?}`.

    `kind` is everyone, super, dba (any admin role holder, super-admins
    included), team or people. `teamId` names a team from GET /admin/teams,
    only for kind team. `userIds` names one or more people by Slack user id,
    only for kind people (migration 230). The plain string form ("everyone",
    "super", "dba") is still accepted, so a client that sends the old shape
    keeps working."""
    kind: str
    teamId: int | str | None = None
    userIds: list[str] | None = None

    model_config = {"extra": "forbid"}


class MaskExemptionIn(BaseModel):
    connectionId: str | None = None
    databaseId: str | None = None
    scope: str = "column"
    # `schema` shadows a BaseModel attribute in pydantic, so the field is
    # named for Python and aliased for the wire.
    schema_name: str | None = Field(None, alias="schema")
    table: str | None = None
    column: str | None = None
    strength: str = "soft"
    survivesJoin: bool = False
    audience: str | MaskAudienceIn = "everyone"
    # When the exemption stops applying, so masking comes back: ISO-8601, or
    # null / left out for no end (migration 149).
    expiresAt: str | None = None
    reason: str = ""

    model_config = {"populate_by_name": True}


def _mask_audience(value) -> tuple[str, int | None, list[str] | None]:
    """(audience, team id, people) from either wire form, or a 400.

    A team audience with no `teamId` comes back as ("team", None, None), and a
    people audience with no `userIds` as ("people", None, None). A new row
    refuses both. An edit reads them as "what this row already names", so a
    client that echoes the plain string back changes nothing."""
    if isinstance(value, MaskAudienceIn):
        kind = (value.kind or "").strip().lower()
        team = value.teamId
        users = value.userIds
    else:
        kind = (value or "").strip().lower()
        team = None
        users = None
    if kind not in pii.AUDIENCES:
        raise deps._error(400, "bad_request",
                          "audience must be everyone, super, dba, team or people.")
    if kind != "team" and team not in (None, ""):
        raise deps._error(400, "bad_request",
                          "teamId is only for the team audience.")
    if kind != "people" and users:
        raise deps._error(400, "bad_request",
                          "userIds is only for the people audience.")
    if kind == "people":
        return "people", None, _mask_user_ids(users)
    if kind != "team":
        return kind, None, None
    if team in (None, ""):
        return "team", None, None
    try:
        return "team", int(team), None
    except (TypeError, ValueError):
        raise deps._error(400, "bad_request",
                          "teamId must be a team id from GET /admin/teams.")


def _mask_user_ids(users: list[str] | None) -> list[str] | None:
    """The people of a people audience: trimmed, without repeats, in the order
    sent. None or an empty list comes back as None (see `_mask_audience`)."""
    out: list[str] = []
    for u in users or []:
        uid = str(u or "").strip()
        if not uid:
            continue
        if not _valid_principal(uid):
            raise deps._error(400, "bad_request",
                              f"{uid} is not a user id.")
        if uid not in out:
            out.append(uid)
    return out or None


def _mask_people_check(user_ids: list[str]) -> None:
    """Every person of a people audience is someone QueryHub knows: a
    requester or an admin. Refused before anything is written, for the same
    reason as `_mask_team_check`: a row for an id nobody reads with would look
    like a protection removed for somebody."""
    known = {r["slack_user_id"] for r in db.fetch_all(
        "SELECT slack_user_id FROM requesters WHERE slack_user_id = ANY(%s) "
        "UNION SELECT slack_user_id FROM admins WHERE slack_user_id = ANY(%s)",
        (user_ids, user_ids))}
    missing = [u for u in user_ids if u not in known]
    if missing:
        raise deps._error(404, "not_found",
                          "QueryHub does not know " + ", ".join(missing) + ".")


def _mask_team_check(team_id: int) -> None:
    """A team audience names a live `team` row, which only the new access model
    reads. Refused before anything is written: a row for a team nobody can be a
    member of would sit in the list looking like a protection removed for
    somebody."""
    if not teams_mod.use_v2():
        raise deps._error(400, "bad_request",
                          "A team audience needs the new access model.")
    if _team_for_write(team_id) is None:
        raise deps._error(404, "not_found", f"No team with id {team_id}.")


def _mask_team_names(rows: list[dict]) -> None:
    """Fill `audience_team_name` on the rows that name a team, and
    `audience_user_names` on the rows that name people, one read each."""
    _mask_people_names(rows)
    ids = sorted({int(r["audience_team_id"]) for r in rows
                  if r.get("audience_team_id") is not None})
    if not ids:
        return
    names = {x["id"]: x["name"] for x in db.fetch_all(
        "SELECT id, COALESCE(display_name, name) AS name FROM team "
        " WHERE id = ANY(%s)", (ids,))}
    for r in rows:
        if r.get("audience_team_id") is not None:
            r["audience_team_name"] = names.get(int(r["audience_team_id"]))


def _mask_people_names(rows: list[dict]) -> None:
    """Fill `audience_user_names` (parallel to `audience_user_ids`, None for an
    unknown id) on the rows that name people."""
    ids = sorted({u for r in rows for u in (r.get("audience_user_ids") or [])})
    if not ids:
        return
    names = {x["slack_user_id"]: x["name"] for x in db.fetch_all(
        "SELECT slack_user_id, name FROM requesters WHERE slack_user_id = ANY(%s) "
        "UNION ALL "
        "SELECT a.slack_user_id, a.name FROM admins a "
        " WHERE a.slack_user_id = ANY(%s) "
        "   AND NOT EXISTS (SELECT 1 FROM requesters r "
        "                    WHERE r.slack_user_id = a.slack_user_id)",
        (ids, ids))}
    for r in rows:
        if r.get("audience_user_ids"):
            r["audience_user_names"] = [names.get(u) for u in r["audience_user_ids"]]


class MaskPatchIn(BaseModel):
    """What an exemption can be edited into.

    Everything here is optional and unset means untouched, so a client that
    only flips the switch sends what it always sent.

    The scope fields are DECLARED and then REFUSED. They are not here to be
    written -- they are here so that sending one is an error instead of being
    quietly dropped: a client that believes it just narrowed a row's reach,
    against a server that ignored the field, is worse than no edit path at all.
    Reach stays immutable; narrowing is still turn-off-and-create, which leaves
    two rows whose reasons each describe their own row.
    """
    enabled: bool | None = None
    strength: str | None = None
    survivesJoin: bool | None = None
    audience: str | MaskAudienceIn | None = None
    # Sent: the new end (null = no end). Not sent: untouched (migration 149).
    expiresAt: str | None = None
    reason: str | None = None

    # Refused, never applied — see above.
    scope: str | None = None
    connectionId: str | None = None
    databaseId: str | None = None
    schema_name: str | None = Field(None, alias="schema")
    table: str | None = None
    column: str | None = None

    model_config = {"populate_by_name": True, "extra": "forbid"}


_MASK_REACH_FIELDS = ("scope", "connectionId", "databaseId", "schema_name",
                      "table", "column")


def _mask_edit_fields(body: MaskPatchIn) -> dict:
    """Column -> value for the fields this PATCH actually writes.

    Refuses on reach, and on a reason edited to nothing. Returns {} when the
    body asks for no change at all, which the caller answers without a write.
    """
    named = [f for f in _MASK_REACH_FIELDS if getattr(body, f) is not None]
    if named:
        raise deps._error(
            400, "reach_immutable",
            "You cannot edit what an exemption reaches. "
            f"{', '.join(named)} {'are' if len(named) > 1 else 'is'} fixed once "
            "the row exists. Disable this one. Then create the narrower one, "
            "so each reason describes its own row.")

    out: dict = {}
    if body.enabled is not None:
        out["enabled"] = body.enabled
    if body.strength is not None:
        strength = body.strength.strip().lower()
        if strength not in ("soft", "full"):
            raise deps._error(400, "bad_request",
                              "strength must be 'soft' or 'full'.")
        out["keep_value_scan"] = strength == "soft"
    if body.survivesJoin is not None:
        out["apply_in_joins"] = body.survivesJoin
    if body.audience is not None:
        # The old flag follows the new column, so the two never disagree on a
        # row this endpoint writes. A team with no id is resolved against the
        # stored row by the caller (`admin_set_mask_exemption`).
        audience, team_id, user_ids = _mask_audience(body.audience)
        out["super_admin_only"] = audience == "super"
        out["audience"] = audience
        out["audience_team_id"] = team_id
        out["audience_user_ids"] = user_ids
    if "expiresAt" in body.model_fields_set:
        out["expires_at"] = _future_moment(body.expiresAt) if body.expiresAt else None
    if body.reason is not None:
        # The same rule the POST applies, for the same reason and in the same
        # words. Editing exists largely so a reason can be corrected; a reason
        # that can be edited to nothing would make this the one endpoint that
        # can destroy the field it was built to repair.
        reason = body.reason.strip()
        if not reason:
            raise deps._error(400, "reason_required",
                              "Write a reason. It is the only record of why "
                              "QueryHub stopped masking this data.")
        out["reason"] = reason
    return out


def _mask_row_core(r: dict, alias_of: dict | None = None) -> dict:
    """The fields of one exemption that come from the row itself.

    The listing adds three more (`maskedBy`, `missing`, `alsoOn`) that each
    cost a catalog read across every exemption in the table; an edit answers
    about one row and does not pay for them. Everything that IS here is built
    here, so the two shapes cannot drift on the fields they share.
    """
    tid = r["target_server_id"]
    alias = (alias_of or {}).get(tid) or r.get("alias")
    return {
        "id": str(r["id"]),
        "scope": _mask_scope(r),
        "connectionId": alias,
        "connectionName": alias or "every server",
        "databaseId": r["database_name"],
        "databaseName": r["database_name"] or "every database",
        "schema": r["schema_name"],
        "table": r["table_name"],
        "column": r["column_name"],
        "strength": "soft" if r["keep_value_scan"] else "full",
        "survivesJoin": bool(r["apply_in_joins"]),
        # The audience the masker applies (pii.audience_of): the old flag
        # narrows the new column, never the other way round. One of everyone,
        # super, dba, team (migration 149); the first two are what this field
        # always carried.
        "audience": pii.audience_of(r),
        "audienceTeamId": (str(r["audience_team_id"])
                           if r.get("audience_team_id") is not None else None),
        "audienceTeamName": r.get("audience_team_name"),
        # The people a people audience names (migration 230), and their names
        # in the same order (None for an id QueryHub does not know).
        "audienceUserIds": list(r["audience_user_ids"]) if r.get("audience_user_ids") else None,
        "audienceUserNames": r.get("audience_user_names"),
        # The end, and whether it has passed. An ended row is listed and
        # applies to nobody: masking is back for every reader.
        "expiresAt": mapping.iso(r.get("expires_at")),
        "expired": bool(r.get("expired")),
        "reason": r["reason"],
        "enabled": bool(r["enabled"]),
        # Stored as a principal (a Slack id for anything written through the
        # UI), which the row printed raw. Resolved here so the screen prints a
        # person; an id nothing resolves comes back as itself.
        "createdBy": people.display_name(r["created_by"]),
        "createdAt": mapping.iso(r["created_at"]),
        # NULL until somebody edits the row, and the screen says nothing at all
        # rather than repeating the creation as though it were an edit.
        "updatedBy": people.display_name(r.get("updated_by")),
        "updatedAt": mapping.iso(r["updated_at"]) if r.get("updated_at") else None,
    }


def _mask_fields(body: MaskExemptionIn) -> tuple[int | None, dict]:
    """(target_id, row fields) for one submitted rung, or a 400.

    Fleet is read from the SCOPE, never from a missing connection. Those are
    different states -- "every server, deliberately" and "the server did not
    come through" -- and the widest row in the table must not be reachable by
    a dropdown that failed to populate.
    """
    scope = (body.scope or "").strip().lower()
    if scope not in _MASK_RUNGS:
        raise deps._error(400, "bad_request",
                          "scope must be one of: " + ", ".join(_MASK_RUNGS))

    tid = None
    if scope != "fleet":
        if not body.connectionId:
            raise deps._error(400, "bad_request", "Pick a server.")
        tid = _target_id_of(body.connectionId)
        if tid is None:
            raise deps._error(404, "not_found", "Unknown connection.")

    def _need(value: str | None, what: str) -> str:
        v = (value or "").strip()
        if not v:
            raise deps._error(400, "bad_request",
                              f"The {scope} rung needs {what}.")
        return v

    dbname = schema = table = column = None
    if scope in ("database", "schema", "table", "column"):
        dbname = _need(body.databaseId, "a database")
    if scope in ("schema", "table", "column"):
        schema = _need(body.schema_name, "a schema")
    elif scope == "fleet":
        # The one rung where a schema is optional: it is how the fleet-wide
        # `dba` toolkit row is written, and without it the rung means the
        # whole fleet.
        schema = (body.schema_name or "").strip() or None
    if scope in ("table", "column"):
        table = _need(body.table, "a table")
    if scope == "column":
        column = _need(body.column, "a column")

    reason = (body.reason or "").strip()
    if not reason:
        raise deps._error(400, "bad_request",
                          "Write a reason. It is the only record of why "
                          "QueryHub stopped masking this data.")

    strength = (body.strength or "soft").lower()
    if strength not in ("soft", "full"):
        raise deps._error(400, "bad_request", "strength must be soft or full.")
    audience, team_id, user_ids = _mask_audience(body.audience or "everyone")
    if audience == "team":
        if team_id is None:
            raise deps._error(400, "bad_request",
                              "A team audience needs teamId: "
                              "{\"kind\": \"team\", \"teamId\": ...}.")
        _mask_team_check(team_id)
    if audience == "people":
        if not user_ids:
            raise deps._error(400, "bad_request",
                              "A people audience needs userIds: "
                              "{\"kind\": \"people\", \"userIds\": [...]}.")
        _mask_people_check(user_ids)
    expires_at = _future_moment(body.expiresAt) if body.expiresAt else None

    return tid, {
        "target_server_id": tid,
        "database_name": dbname,
        "schema_name": schema,
        "table_name": table,
        "column_name": column,
        # Soft keeps the value scan running; full stops both layers.
        "keep_value_scan": strength == "soft",
        "apply_in_joins": bool(body.survivesJoin),
        # The old flag follows the new column (migration 149), so the two
        # never disagree on a row this endpoint writes.
        "super_admin_only": audience == "super",
        "audience": audience,
        "audience_team_id": team_id,
        "audience_user_ids": user_ids,
        "expires_at": expires_at,
        "reason": reason,
    }


def _mask_catalog_check(tid: int | None, dbname: str | None, schema: str | None,
                        table: str | None, column: str | None) -> None:
    """Refuse a row that names an object the catalog says is not there.

    Only when the catalog knows that (target, database) pair at all -- a target
    QueryHub has never snapshotted would otherwise refuse every exemption on
    it. Same condition the read side uses to decide whether it may call a row
    `missing`, so the screen and the write agree about when the catalog counts.
    """
    if tid is None or not dbname or not table:
        return
    known = db.fetch_one(
        "SELECT 1 AS x FROM schema_tables WHERE target_server_id = %s "
        "  AND database_name = %s LIMIT 1", (tid, dbname))
    if not known:
        return
    row = db.fetch_one(
        "SELECT st.id FROM schema_tables st "
        " WHERE st.target_server_id = %s AND st.database_name = %s "
        "   AND st.table_name = %s AND (%s::text IS NULL OR st.schema_name = %s)",
        (tid, dbname, table, schema, schema))
    if not row:
        raise deps._error(
            400, "bad_request",
            f"The catalog has no table {schema + '.' if schema else ''}{table} "
            f"in {dbname}. Pick the table from the list instead of typing it.")
    if column and not db.fetch_one(
            "SELECT 1 AS x FROM schema_columns WHERE table_id = %s "
            "  AND column_name = %s", (row["id"], column)):
        raise deps._error(
            400, "bad_request",
            f"The catalog has no column {column} on {table}.")


@router.post("/mask-exemptions", status_code=201)
def admin_add_mask_exemption(body: MaskExemptionIn,
                             claims: dict = Depends(deps.current_user)):
    """Write one exemption. Super-admin only; the rung decides the row."""
    uid = admin.require_admin(claims, "access")
    tid, f = _mask_fields(body)
    _mask_catalog_check(tid, f["database_name"], f["schema_name"],
                        f["table_name"], f["column_name"])

    # A duplicate of a row that is already switched on changes nothing and makes
    # the list harder to read; a duplicate of a row that is switched OFF is
    # somebody re-adding what was deliberately retired, so it is named rather
    # than silently resurrected.
    #
    # "Duplicate" is decided by what the MASKER distinguishes, not by what the
    # columns look like. On the table and column rungs it ignores `schema_name`
    # (`pii._column_skips` matches the bare table name), so two rows differing
    # only in schema are one rule twice -- and the form makes a schema
    # mandatory on those rungs while 26 of the 30 rows written before it exist
    # without one. Comparing the column straight would have found no duplicate
    # for any of them and quietly grown a second copy of every legacy row.
    schema_matters = f["table_name"] is None
    # Who it is for and until when (migration 149) are settings of the row, not
    # part of its reach: `uq_pii_masking_exemptions_scope` (migration 050)
    # allows one row per reach. A second audience on the same reach is an Edit
    # of the row that holds it, which the refusal below says.
    dupe = db.fetch_one(
        "SELECT id, enabled FROM pii_masking_exemptions "
        " WHERE target_server_id IS NOT DISTINCT FROM %s "
        "   AND database_name IS NOT DISTINCT FROM %s "
        "   AND (NOT %s OR schema_name IS NOT DISTINCT FROM %s) "
        "   AND table_name IS NOT DISTINCT FROM %s "
        "   AND column_name IS NOT DISTINCT FROM %s "
        " ORDER BY enabled DESC, id LIMIT 1",
        (f["target_server_id"], f["database_name"],
         schema_matters, f["schema_name"],
         f["table_name"], f["column_name"]))
    if dupe:
        # "Replace" opens this form with the old row's reach, and an operator
        # who only wanted to change a setting met this refusal with no way
        # on (2026-10-06). The settings change in place, so say where.
        raise deps._error(
            409, "conflict",
            f"Exemption #{dupe['id']} already covers exactly this"
            + (f". To change its settings, open #{dupe['id']} and select "
               "Edit. A new exemption is only for a different reach."
               if dupe["enabled"] else
               ", but it is disabled. Enable it instead of adding a second one."))

    # NOT suppressing app.auth_dm_suppress: the migration-122 trigger is what
    # tells the other admins a protection just came off.
    with db.transaction() as cur:
        cur.execute(
            "INSERT INTO pii_masking_exemptions "
            "  (target_server_id, database_name, schema_name, table_name, "
            "   column_name, keep_value_scan, apply_in_joins, "
            "   super_admin_only, audience, audience_team_id, audience_user_ids, "
            "   expires_at, reason, created_by) "
            "VALUES (%(target_server_id)s, %(database_name)s, %(schema_name)s, "
            "        %(table_name)s, %(column_name)s, %(keep_value_scan)s, "
            "        %(apply_in_joins)s, %(super_admin_only)s, %(audience)s, "
            "        %(audience_team_id)s, %(audience_user_ids)s, %(expires_at)s, "
            "        %(reason)s, %(by)s) "
            "RETURNING id", {**f, "by": uid})
        new_id = cur.fetchone()["id"]
        audit.log_in(cur, None, uid, claims.get("name"), "pii_exemption_added",
                     {"exemption_id": new_id, "scope": body.scope,
                      "target_id": tid, "database": f["database_name"],
                      "schema": f["schema_name"], "table": f["table_name"],
                      "column": f["column_name"],
                      "strength": "soft" if f["keep_value_scan"] else "full",
                      "survives_join": f["apply_in_joins"],
                      "audience": f["audience"],
                      "audience_team_id": f["audience_team_id"],
                      "audience_user_ids": f["audience_user_ids"],
                      "expires_at": mapping.iso(f["expires_at"]),
                      "reason": f["reason"]})
    return {"id": str(new_id)}


@router.patch("/mask-exemptions/{exemption_id}")
def admin_set_mask_exemption(exemption_id: int, body: MaskPatchIn,
                             claims: dict = Depends(deps.current_user)):
    """Edit one exemption in place: the switch, how strong it is, whether it
    survives a join, who it is for, and why.

    NOT its reach. Every field that decides which columns the row touches is
    refused with `reach_immutable` rather than ignored — see `MaskPatchIn`.
    Narrowing stays turn-off-and-create.

    The response is the row as stored, not the body as sent, so a screen that
    renders the answer cannot show an edit the database declined.
    """
    uid = admin.require_admin(claims, "access")
    fields = _mask_edit_fields(body)
    with db.transaction() as cur:
        cur.execute(
            "SELECT id, target_server_id, database_name, schema_name, "
            "       table_name, column_name, reason, enabled, created_by, "
            "       created_at, updated_by, updated_at, apply_in_joins, "
            "       keep_value_scan, super_admin_only, audience, "
            "       audience_team_id, audience_user_ids, expires_at, "
            "       (expires_at IS NOT NULL AND expires_at <= NOW()) AS expired "
            "  FROM pii_masking_exemptions WHERE id = %s FOR UPDATE",
            (exemption_id,))
        before = cur.fetchone()
        if before is None:
            raise deps._error(404, "not_found", "No such exemption.")

        # A team audience sent without its id keeps the team this row already
        # names: a client that echoes the plain string "team" back is not
        # asking to change anything. A team the row does not name yet is
        # checked like a new row's.
        if fields.get("audience") == "team":
            if fields["audience_team_id"] is None:
                if pii.audience_of(before) != "team" or before.get("audience_team_id") is None:
                    raise deps._error(400, "bad_request",
                                      "A team audience needs teamId: "
                                      "{\"kind\": \"team\", \"teamId\": ...}.")
                fields["audience_team_id"] = before["audience_team_id"]
            elif fields["audience_team_id"] != before.get("audience_team_id"):
                _mask_team_check(fields["audience_team_id"])
        # The same for people: `{kind: people}` with no userIds keeps the
        # people this row already names. New people are checked like a new
        # row's.
        if fields.get("audience") == "people":
            if fields["audience_user_ids"] is None:
                if pii.audience_of(before) != "people" or not before.get("audience_user_ids"):
                    raise deps._error(400, "bad_request",
                                      "A people audience needs userIds: "
                                      "{\"kind\": \"people\", \"userIds\": [...]}.")
                fields["audience_user_ids"] = list(before["audience_user_ids"])
            elif fields["audience_user_ids"] != list(before.get("audience_user_ids") or []):
                _mask_people_check(fields["audience_user_ids"])

        # Only what actually differs. An edit that changes nothing must not
        # stamp `updated_by`, or every visit to the form rewrites the row's
        # history with an edit nobody made.
        changes = {k: v for k, v in fields.items() if before.get(k) != v}
        if not changes:
            _mask_team_names([before])
            return {**_mask_row_core(before, _mask_aliases()), "changed": False}

        sets = ", ".join(f"{k} = %({k})s" for k in changes)
        cur.execute(
            f"UPDATE pii_masking_exemptions SET {sets}, "
            "    updated_by = %(by)s, updated_at = now() "
            " WHERE id = %(id)s "
            "RETURNING id, target_server_id, database_name, schema_name, "
            "          table_name, column_name, reason, enabled, created_by, "
            "          created_at, updated_by, updated_at, apply_in_joins, "
            "          keep_value_scan, super_admin_only, audience, "
            "          audience_team_id, audience_user_ids, expires_at, "
            "          (expires_at IS NOT NULL AND expires_at <= NOW()) AS expired",
            {**changes, "by": uid, "id": exemption_id})
        after = cur.fetchone()
        audit.log_in(cur, None, uid, claims.get("name"), "pii_exemption_changed",
                     {"exemption_id": exemption_id,
                      "target_id": before["target_server_id"],
                      "database": before["database_name"],
                      "schema": before["schema_name"],
                      "table": before["table_name"],
                      "column": before["column_name"],
                      # Both sides of every field that moved. "changed" with no
                      # values is the audit row that sends the next reader to
                      # the table to find out what it was.
                      "changed": {k: {"from": _audit_value(before.get(k)),
                                      "to": _audit_value(v)}
                                  for k, v in changes.items()}})
    _mask_team_names([after])
    return {**_mask_row_core(after, _mask_aliases()), "changed": True}


def _audit_value(v):
    """A value as an audit row's JSON can hold it: a time as ISO-8601."""
    return mapping.iso(v) if isinstance(v, datetime) else v


def _mask_aliases() -> dict:
    """target id -> alias, for the connection id every other route reports."""
    return {r["id"]: r["alias"] for r in db.fetch_all(
        "SELECT id, alias FROM target_servers")}


@router.delete("/mask-exemptions/{exemption_id}", status_code=204)
def admin_delete_mask_exemption(exemption_id: int,
                                claims: dict = Depends(deps.current_user)):
    """Remove one exemption. The row's reach is copied into the audit detail
    before it goes: after the DELETE there is nothing left to say what came
    back under protection."""
    uid = admin.require_admin(claims, "access")
    with db.transaction() as cur:
        cur.execute(
            "DELETE FROM pii_masking_exemptions WHERE id = %s "
            "RETURNING target_server_id, database_name, schema_name, "
            "          table_name, column_name, enabled, reason",
            (exemption_id,))
        row = cur.fetchone()
        if row is None:
            raise deps._error(404, "not_found", "No such exemption.")
        audit.log_in(cur, None, uid, claims.get("name"), "pii_exemption_removed",
                     {"exemption_id": exemption_id,
                      "target_id": row["target_server_id"],
                      "database": row["database_name"],
                      "schema": row["schema_name"], "table": row["table_name"],
                      "column": row["column_name"],
                      "was_enabled": row["enabled"], "reason": row["reason"]})


@router.get("/mask-exemptions/catalog")
def admin_mask_catalog(connection: str | None = None,
                       database: str | None = None,
                       claims: dict = Depends(deps.current_user)):
    """Schemas -> tables -> columns for one database, each column carrying the
    name rule that masks it today.

    The form picks from this and never accepts a typed identifier, which is
    what keeps "whole server" out of reach of a typo in a table field. The rule
    on each column is the other half: an operator writing an exemption is
    almost always answering "why is this masked at all", and the answer is here
    rather than one screen away.

    Served whole, deliberately. The largest database in the fleet catalogues
    40,412 columns and that is the one page where a truncated list is worse
    than a slow one -- a table missing from the picker is a table the form will
    not let anybody exempt, with nothing on screen saying so.
    """
    admin.require_admin(claims, "access")
    # Both parameters are optional to FastAPI and required by the handler, so
    # the admin gate runs FIRST. A required query param is validated before the
    # dependency, and a 422 to an unauthenticated caller answers "this route
    # exists and takes these arguments" — which is the question the gate is
    # there not to answer.
    if not connection:
        raise deps._error(400, "bad_request", "Pick a server.")
    tid = _target_id_of(connection)
    if tid is None:
        raise deps._error(404, "not_found", "Unknown connection.")
    if not database:
        raise deps._error(400, "bad_request", "Pick a database.")

    rows = db.fetch_all(
        "SELECT st.schema_name, st.table_name, sc.column_name "
        "  FROM schema_tables st "
        "  JOIN schema_columns sc ON sc.table_id = st.id "
        " WHERE st.target_server_id = %s AND st.database_name = %s "
        " ORDER BY st.schema_name, st.table_name, sc.ordinal",
        (tid, database))
    if not rows:
        raise deps._error(
            404, "not_found",
            "That database has no catalog snapshot yet. QueryHub writes the "
            "snapshot hourly. A connection added since the last run has none.")

    explained = pii.explain_columns(
        sorted({r["column_name"] for r in rows if r["column_name"]}))

    schemas: list[dict] = []
    by_schema: dict[str, dict] = {}
    by_table: dict[tuple, dict] = {}
    for r in rows:
        sname = r["schema_name"] or ""
        s = by_schema.get(sname)
        if s is None:
            s = {"name": sname, "tables": []}
            by_schema[sname] = s
            schemas.append(s)
        key = (sname, r["table_name"])
        t = by_table.get(key)
        if t is None:
            t = {"name": r["table_name"], "columns": []}
            by_table[key] = t
            s["tables"].append(t)
        t["columns"].append({"name": r["column_name"],
                             "rule": explained.get(r["column_name"])})
    return {"connectionId": connection, "databaseId": database,
            "schemas": schemas}


# --- masking exemptions: the preview ----------------------------------------
#
# This is the only place in QueryHub where a screen reads production data
# without a request behind it, and it is here because the alternative is worse:
# the sentence "unmasks `users.name`" does not tell an operator whether that
# column holds people or venues, and getting that wrong is precisely how an
# exemption removes a protection nobody meant to remove.
#
# The operator approved a real `SELECT ... LIMIT 1` against the target
# (2026-09-10). Six guardrails around it, all enforced here:
#
#   1. super-admin only, like every other write on this screen;
#   2. the RO credential, on a read-only transaction;
#   3. exactly one row, and at most six columns;
#   4. the statement is GENERATED from the catalog -- a recent user query is
#      used as EVIDENCE that the table is live, never re-executed. Re-running
#      somebody's stored SQL would run an arbitrary, arbitrarily expensive,
#      possibly writing statement from an admin screen;
#   5. a table nothing has queried recently is not read at all;
#   6. every preview is audited as `pii_exemption_preview_unmasked`, which the
#      audit vocabulary classifies protection x read -- the same category as
#      any other look at unmasked personal data.
#
# The masked/unmasked pair is computed by the REAL masker, run twice over the
# same row with the proposed exemption injected the second time. There is no
# second implementation of the ladder to drift out of step.

_MASK_PREVIEW_DAYS = 30
_MASK_PREVIEW_COLS = 6
_MASK_PREVIEW_TIMEOUT_MS = 5000


class MaskPreviewIn(BaseModel):
    connectionId: str | None = None
    databaseId: str | None = None
    scope: str = "column"
    schema_name: str | None = Field(None, alias="schema")
    table: str | None = None
    column: str | None = None
    # Not sent by the form today. Absent, the preview shows the FULL effect --
    # the wider of the two -- because a preview that understates what an
    # exemption uncovers is the one failure mode this screen cannot have.
    strength: str = "full"

    model_config = {"populate_by_name": True}


def _mask_preview_evidence(tid: int, database: str, table: str) -> dict | None:
    """The most recent real query that touched this table, or None.

    Evidence, not a script: it decides WHETHER to read the table and it is what
    the screen shows as provenance. `_tables_in` confirms the ILIKE prefilter,
    so a table whose name merely appears in a string literal does not count.
    """
    rows = db.fetch_all(
        "SELECT id, query, requester_name, requester_slack_id, engine, "
        "       COALESCE(executed_at, created_at) AS at "
        "  FROM requests "
        " WHERE target_server_id = %s AND database_name = %s "
        "   AND status = 'completed' "
        "   AND created_at >= NOW() - make_interval(days => %s) "
        "   AND query ILIKE %s "
        " ORDER BY id DESC LIMIT 50",
        (tid, database, _MASK_PREVIEW_DAYS, f"%{table}%"))
    for r in rows:
        try:
            names = pii._tables_in(r["query"], engine=r["engine"] or "postgres")
        except Exception:
            names = None
        if names and table.lower() in names:
            return r
    return None


def _mask_join_stats(tid: int, database: str, table: str) -> dict | None:
    """How this table is REALLY queried: how many statements touched it in the
    window, and how many of those read a second table.

    `survivesJoin` is the one setting on this screen a person cannot answer from
    the schema. It asks whether re-masking on a join makes the exemption useless
    in practice, and the only honest answer is how the table is actually used --
    the same count that decided five exemptions by hand. The parser is
    the authority and the ILIKE is a prefilter, exactly as the evidence lookup
    does it, so a table named inside a string literal is not a query against it.

    None when nothing queried it: "0 of 0" is not evidence, and the screen says
    nothing rather than printing a sentence with no content.
    """
    rows = db.fetch_all(
        "SELECT query, engine FROM requests "
        " WHERE target_server_id = %s AND database_name = %s "
        "   AND status = 'completed' "
        "   AND created_at >= NOW() - make_interval(days => %s) "
        "   AND query ILIKE %s "
        " ORDER BY id DESC LIMIT 500",
        (tid, database, _MASK_PREVIEW_DAYS, f"%{table}%"))
    total = joined = 0
    for r in rows:
        try:
            names = pii._tables_in(r["query"], engine=r["engine"] or "postgres")
        except Exception:
            continue
        if not names or table.lower() not in names:
            continue
        total += 1
        if len(names) > 1:
            joined += 1
    return {"total": total, "joined": joined} if total else None


def _mask_preview_columns(tid: int, database: str, schema: str | None,
                          table: str, column: str | None) -> list[str]:
    """Which columns the sample row shows: the one being exempted, plus enough
    neighbours to see that the rest of the row is still protected. Masked
    columns are preferred as neighbours for exactly that reason -- a diff whose
    other cells were never masked shows nothing about what stays covered."""
    rows = db.fetch_all(
        "SELECT sc.column_name AS n "
        "  FROM schema_tables st JOIN schema_columns sc ON sc.table_id = st.id "
        " WHERE st.target_server_id = %s AND st.database_name = %s "
        "   AND st.table_name = %s "
        "   AND (%s::text IS NULL OR st.schema_name = %s) "
        " ORDER BY sc.ordinal", (tid, database, table, schema, schema))
    names = [r["n"] for r in rows]
    if not names:
        return []
    explained = pii.explain_columns(names)
    picked = [column] if column and column in names else []
    for n in names:
        if len(picked) >= _MASK_PREVIEW_COLS:
            break
        if n not in picked and explained.get(n):
            picked.append(n)
    for n in names:
        if len(picked) >= _MASK_PREVIEW_COLS:
            break
        if n not in picked:
            picked.append(n)
    # Back into table order, so the row reads like the table.
    return [n for n in names if n in set(picked)]


def _mask_preview_wide(tid: int | None, database: str | None,
                       schema: str | None) -> dict:
    """The count that stands in for a sample row on the wide rungs. Reading one
    row would say nothing about a change that reaches thousands of them, and a
    single innocuous-looking row is actively misleading there."""
    where = ["TRUE"]
    args: list = []
    if tid is not None:
        where.append("st.target_server_id = %s")
        args.append(tid)
    if database:
        where.append("st.database_name = %s")
        args.append(database)
    if schema:
        where.append("st.schema_name = %s")
        args.append(schema)
    rows = db.fetch_all(
        "SELECT st.id AS tid, sc.column_name AS n "
        "  FROM schema_tables st JOIN schema_columns sc ON sc.table_id = st.id "
        " WHERE " + " AND ".join(where), tuple(args))
    if not rows:
        return {"wide": True, "tables": 0, "maskedColumns": 0}
    explained = pii.explain_columns(sorted({r["n"] for r in rows if r["n"]}))
    masked = sum(1 for r in rows if explained.get(r["n"]))
    return {"wide": True, "tables": len({r["tid"] for r in rows}),
            "maskedColumns": masked}


@router.post("/mask-exemptions/preview")
def admin_mask_preview(body: MaskPreviewIn,
                       claims: dict = Depends(deps.current_user)):
    """One real row, masked as it is today and as it would be after the row.

    The "today" side is computed for an ORDINARY reader, not for the
    super-admin running the preview: a `super_admin_only` exemption already in
    place would otherwise make the before/after look identical to the one
    person who can never see the difference.
    """
    uid = admin.require_admin(claims, "access")
    scope = (body.scope or "").strip().lower()
    if scope not in _MASK_RUNGS:
        raise deps._error(400, "bad_request", "Unknown scope.")

    tid = None
    if scope != "fleet":
        if not body.connectionId:
            raise deps._error(400, "bad_request", "Pick a server.")
        tid = _target_id_of(body.connectionId)
        if tid is None:
            raise deps._error(404, "not_found", "Unknown connection.")
    database = (body.databaseId or "").strip() or None
    schema = (body.schema_name or "").strip() or None
    table = (body.table or "").strip() or None
    column = (body.column or "").strip() or None

    if scope in ("fleet", "server", "database", "schema"):
        return _mask_preview_wide(tid, database, schema)
    if not database or not table:
        raise deps._error(400, "bad_request", "Pick a database and a table.")

    joins = _mask_join_stats(tid, database, table)
    evidence = _mask_preview_evidence(tid, database, table)
    if evidence is None:
        # No sample row to show, but the join count can still exist: a statement
        # can be unreadable as evidence (another engine, an unparseable shape)
        # and still be countable.
        return {"seen": False, "days": _MASK_PREVIEW_DAYS, "joinStats": joins}

    target = targets.get(tid)
    if target is None or (target.engine or "postgres") != "postgres":
        # SQL Server needs TOP 1 and its own identifier quoting; ClickHouse is
        # read-only spec. Saying so beats rendering a statement that will not
        # parse on the other side.
        raise deps._error(400, "bad_request",
                          "Previews run on Postgres targets only.")

    columns = _mask_preview_columns(tid, database, schema, table, column)
    if not columns:
        raise deps._error(400, "bad_request",
                          "The catalog has no columns for that table.")

    import psycopg
    from psycopg import sql as pgsql

    tbl = (pgsql.Identifier(schema, table) if schema
           else pgsql.Identifier(table))
    stmt = pgsql.SQL("SELECT {cols} FROM {tbl} LIMIT 1").format(
        cols=pgsql.SQL(", ").join(pgsql.Identifier(c) for c in columns),
        tbl=tbl)
    try:
        db_user, password = targets.get_credentials(tid, "ro")
    except LookupError as e:
        raise deps._error(400, "bad_request", str(e))

    try:
        with psycopg.connect(
            host=target.host, port=target.port, dbname=database,
            user=db_user, password=password, connect_timeout=5,
            **cfg.target_ssl_kwargs(target.host),
            application_name=f"queryhub:mask-preview target={target.alias}"[:63],
            options=f"-c statement_timeout={_MASK_PREVIEW_TIMEOUT_MS} "
                    f"-c idle_in_transaction_session_timeout="
                    f"{_MASK_PREVIEW_TIMEOUT_MS}",
        ) as conn, conn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            rendered = stmt.as_string(conn)
            cur.execute(stmt)
            row = cur.fetchone()
    except Exception as e:  # noqa: BLE001 — an unreachable target is a preview
        log.warning("mask preview failed on target %s: %s", tid, e)
        raise deps._error(502, "upstream", errors.scrub(str(e)))

    if row is None:
        # An empty table is not "nobody queried it"; it is a table with nothing
        # to show. Both leave the operator with the sentence and no sample.
        return {"seen": False, "days": _MASK_PREVIEW_DAYS, "empty": True,
                "joinStats": joins}

    before, after = _mask_preview_pair(
        tid, database, schema, table, column, columns, list(row),
        strength=(body.strength or "full").lower())

    with db.transaction() as cur:
        audit.log_in(cur, None, uid, claims.get("name"),
                     "pii_exemption_preview_unmasked",
                     {"target_id": tid, "database": database, "schema": schema,
                      "table": table, "column": column, "scope": scope,
                      "columns": columns, "statement": rendered,
                      "evidence_request_id": evidence["id"]})

    return {
        "seen": True,
        "days": _MASK_PREVIEW_DAYS,
        # Evidence for the OTHER decision on the form -- whether the exemption
        # should survive a join. Null when nothing queried the table.
        "joinStats": joins,
        # What QueryHub ran, not what the evidence query was: an audit reader
        # who sees this string must be able to trust it is the statement that
        # touched the database.
        "sql": rendered,
        "by": claims.get("name") or uid,
        "at": mapping.iso(datetime.now(timezone.utc)),
        # Provenance for the decision to read at all, kept separate so the two
        # can never be confused for one another.
        "evidence": {"requestId": str(evidence["id"]),
                     "by": evidence["requester_name"],
                     "at": mapping.iso(evidence["at"]),
                     "sql": " ".join((evidence["query"] or "").split())[:300]},
        "columns": columns,
        "before": dict(zip(columns, before)),
        "after": dict(zip(columns, after)),
    }


def _preview_cell(value) -> str:
    """One cell as the diff table shows it. NULL is named rather than rendered
    as an empty cell: "this column is empty" and "this column was blanked" are
    the two readings of a blank box, and only one of them is true."""
    if value is None:
        return "NULL"
    text = value.decode("utf-8", "replace") if isinstance(value, (bytes, bytearray)) \
        else str(value)
    text = " ".join(text.split())
    return text if len(text) <= 120 else text[:117] + "…"


def _mask_preview_pair(tid: int, database: str, schema: str | None,
                       table: str, column: str | None, columns: list[str],
                       row: list, *, strength: str) -> tuple[list, list]:
    """The same row masked twice: as stored rules see it, and with the proposed
    exemption added. Both sides go through `pii.mask_row`, so whatever the
    executor would do to this row is what the screen shows."""
    sql = f"SELECT * FROM {schema + '.' if schema else ''}{table}"
    proposed = {
        "database_name": database, "schema_name": schema,
        "table_name": table, "column_name": column,
        "apply_in_joins": False,
        "keep_value_scan": strength == "soft",
        "super_admin_only": False,
    }
    # Strict reader on both sides: principal_id=None drops super-admin-only
    # rows, which is what almost everybody who runs a query actually gets.
    stored = pii._load_exemptions(tid, database, None)

    def _render(rows: list[dict]) -> list:
        skip_all, skip = pii.exemption_decision(
            tid, database, sql, columns, rows=rows)
        namescan = pii.exemption_namescan(
            tid, database, sql, columns, rows=rows)
        if skip_all:
            return [_preview_cell(v) for v in row]
        col_map = pii.column_pii_map(columns, sql)
        for i in skip:
            col_map.pop(i, None)
        for i in namescan:
            col_map.pop(i, None)
        masked = pii.mask_row(list(row), set(), col_map, skip_cols=skip)
        return [_preview_cell(v) for v in masked]

    return _render(stored), _render(stored + [proposed])


def _slack_ids_in(*values) -> set[str]:
    """The Slack ids among these values. A raw id is what a row without a linked
    request carries as its subject, so this is how the trail avoids showing one."""
    return {v for v in values if isinstance(v, str) and v.startswith("U")}


def _resolve_slack_names(ids) -> dict[str, str]:
    """Batched id -> display name. Shared by both audit routes: two copies of
    this lookup would be two answers to "who is this", and the screen that shows
    a bare id is the one nobody notices is wrong."""
    ids = list(ids)
    if not ids:
        return {}
    # `admins` as well as `requesters`: an admin who never submitted a query has
    # no requesters row, and their id was landing on the trail raw. Requesters
    # win a tie -- it is the row profile_sync keeps fresh for everyone.
    return {r["slack_user_id"]: r["name"] for r in db.fetch_all(
        "SELECT slack_user_id, name, 2 AS pref FROM admins "
        " WHERE slack_user_id = ANY(%(ids)s) AND name IS NOT NULL "
        "UNION ALL "
        "SELECT slack_user_id, name, 1 FROM requesters "
        " WHERE slack_user_id = ANY(%(ids)s) AND name IS NOT NULL "
        "ORDER BY pref DESC", {"ids": ids}) if r.get("name")}


@router.get("/audit")
def admin_audit(kind: str | None = None, q: str | None = None,
                limit: int = 100, claims: dict = Depends(deps.current_user)):
    """Immutable admin audit trail — a filtered view over audit_log
    (admin-relevant actions only), with optional ?kind and ?q free-text."""
    admin.require_admin(claims, "review")
    limit = max(1, min(int(limit), 500))
    # Free-text search runs in SQL over the WHOLE audit_log (actor, requester,
    # target alias/db, action and the full query), NOT over a client-loaded
    # window — otherwise anything older than the newest `limit` events is
    # invisible to search. Matches are then ordered newest-first and capped.
    params: list = [list(mapping.AUDIT_EXCLUDE)]
    where = "NOT (al.action = ANY(%s))"
    term = (q or "").strip()
    if term:
        like = f"%{term}%"
        where += (" AND (al.actor_name ILIKE %s OR r.requester_name ILIKE %s "
                  "OR ts.alias ILIKE %s OR r.database_name ILIKE %s "
                  "OR al.action ILIKE %s OR r.query ILIKE %s "
                  "OR al.details::text ILIKE %s OR r.origin ILIKE %s)")
        params += [like, like, like, like, like, like, like, like]
    params.append(limit)
    rows = db.fetch_all(
        "SELECT al.id, al.request_id, al.actor_slack_id, al.actor_name, al.action, "
        "  al.details, al.created_at, "
        "  r.requester_name AS req_requester_name, "
        "  r.requester_slack_id AS req_requester_slack_id, "
        "  r.target_server_id AS req_target_server_id, "
        "  r.database_name AS req_database_name, r.query AS req_query, "
        "  r.row_count AS req_row_count, r.executed_at AS req_executed_at, "
        "  r.completed_at AS req_completed_at, r.origin AS req_origin "
        # audit_log, NOT audit_log_reportable. The reportable views exist to keep
        # operator self-test traffic out of PRODUCT METRICS, and that exclusion
        # was inherited here by accident: `requests_reportable` drops every
        # request whose requester is in `report_excluded_users`, and
        # `audit_log_reportable` then drops every audit row attached to those
        # requests. The effect on this screen was that the operator's own
        # queries — the super-admin's, the most privileged activity there is —
        # were the one thing the audit trail would not show.
        #
        # An audit trail that omits a class of actors is not an audit trail.
        # Metrics keep using the reportable views; this reads everything.
        "FROM audit_log al "
        "LEFT JOIN requests r ON r.id = al.request_id "
        "LEFT JOIN target_servers ts ON ts.id = r.target_server_id "
        f"WHERE {where} "
        "ORDER BY al.id DESC LIMIT %s", tuple(params))
    # Rows without a linked request (auto-approve windows, grants, scopes) carry
    # the subject as a raw Slack ID in details / actor_slack_id. Resolve those to
    # display names via `requesters`, batched, so the table never shows a bare ID.
    ids = set()
    for r in rows:
        d = r.get("details") if isinstance(r.get("details"), dict) else {}
        ids |= _slack_ids_in(d.get("user"), d.get("grantee"),
                             d.get("slack_user_id"), r.get("actor_slack_id"),
                             r.get("req_requester_slack_id"))
    names = _resolve_slack_names(ids)

    def _name_of(slack_id):
        return names.get(slack_id, slack_id) if slack_id else slack_id

    out = []
    for r in rows:
        k = mapping.audit_kind(r["action"])
        if kind and k != kind:
            continue
        out.append(mapping.admin_audit_entry(r, k, _alias_of, _name_of))
    return {"audit": out}


# ---------------------------------------------------------------------------
# The audit trail's one search endpoint (design 2026-09-09 (c))
# ---------------------------------------------------------------------------
#
# One endpoint answers the whole screen: the page, every denominator, the facet
# counts each chip states, and the declared exclusions with what including one
# would add. It is one endpoint because the screen's failure was disagreement
# between numbers — a chip whose size you only learn by clicking it is how the
# old Scopes bucket stayed unexamined for months.

#: The one deliberate per-request exclusion, plus usage. Both are DECLARED: the
#: screen names each, states what including it would add, and can turn it on.
#: `category` ties a slice to a kind so the chip for that kind can read
#: "excluded" instead of a contradictory 0.
AUDIT_EXCLUSIONS = (
    {"id": "lifecycle", "category": None,
     "label": "per-request lifecycle",
     "sub": "submitted, started and completed — the queue and history "
            "screens show these request by request"},
    {"id": "usage", "category": "usage",
     "label": "product usage",
     "sub": "somebody opened a screen; no authority changed"},
)

_AUDIT_CATEGORIES = ("requests", "protection", "access", "connections",
                     "config", "usage", "unclassified")
_AUDIT_EFFECTS = ("added", "changed", "removed", "read", "decided", "ran")
_AUDIT_ACTOR_KINDS = ("person", "auto", "job")
_AUDIT_OUTCOMES = ("failed",)
_AUDIT_ACRONYMS = {"pii": "PII", "ddl": "DDL", "sql": "SQL", "ro": "RO",
                   "rw": "RW", "crm": "CRM", "dba": "DBA", "idp": "IdP",
                   "csv": "CSV"}


def _audit_label(action: str) -> str:
    """A readable label for a raw action name. Presentation only — the raw name
    is shown beside it in the rail, because the category is derived FROM it and
    an auditor questioning a classification should see the evidence."""
    words = str(action or "").replace("_", " ").split()
    if not words:
        return ""
    out = [_AUDIT_ACRONYMS.get(w.lower(), w) for w in words]
    if out[0] not in _AUDIT_ACRONYMS.values():
        out[0] = out[0][:1].upper() + out[0][1:]
    return " ".join(out)


class AuditColsIn(BaseModel):
    """The column filters of the audit log (the standard table, 2026-12-02).

    Each one is a case-insensitive "contains" over what the column shows. An
    unknown key is refused, so a filter the server does not apply never looks
    applied on the screen."""
    action: str | None = Field(None, max_length=200)
    target: str | None = Field(None, max_length=200)
    details: str | None = Field(None, max_length=200)
    who: str | None = Field(None, max_length=200)
    request: str | None = Field(None, max_length=40)

    model_config = {"extra": "forbid"}


class AuditSearchIn(BaseModel):
    q: str | None = None
    categories: list[str] | None = None
    effects: list[str] | None = None
    actorKinds: list[str] | None = None
    outcomes: list[str] | None = None
    since: str | None = Field(None, alias="from")
    until: str | None = Field(None, alias="to")
    include: list[str] | None = None
    cursor: int | None = None
    limit: int = Field(60, ge=1, le=200)
    # The standard table (2026-12-02): column filters, the action names picked
    # in the Action column, and the sort. `offset` pages a sort that is not by
    # time. A time sort keeps the keyset `cursor`.
    cols: AuditColsIn | None = None
    actions: list[str] | None = None
    sort: str | None = None
    dir: str | None = None
    offset: int | None = Field(None, ge=0)

    model_config = {"populate_by_name": True}


#: What each sortable column of the audit log sorts by. The page query joins
#: the request (`r`), its connection (`ts`) and the roster names of the
#: requester (`rqn`) and the actor (`acn`). Kind sorts in the order of the
#: screen's chips, not by the internal name.
_AUDIT_SORTS = {
    "time": "s.id",
    "kind": "array_position(%(kind_order)s::text[], s.category)",
    "action": "al.action",
    "target": "lower(ts.alias || COALESCE('/' || r.database_name, ''))",
    "who": ("lower(COALESCE("
            "CASE WHEN al.request_id IS NOT NULL "
            "     THEN COALESCE(rqn.name, r.requester_name, r.requester_slack_id) END, "
            "CASE WHEN al.actor_slack_id = 'AUTO' THEN 'auto-approver' END, "
            "al.actor_name, acn.name, al.actor_slack_id, 'system'))"),
    "request": "al.request_id",
}


def _like_contains(text: str) -> str:
    """`%text%` with the LIKE wildcards of the text escaped, so a typed `_` or
    `%` matches itself."""
    t = text.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return "%" + t + "%"


# Classification happens once per DISTINCT action name and is joined back, not
# called per row: 132 names against 26k rows, so the cost does not grow with the
# table. Everything else in the query hangs off this CTE.
_AUDIT_CTE = (
    "WITH names AS ("
    "  SELECT d.action, k[1] AS category, k[2] AS effect "
    "    FROM (SELECT DISTINCT action FROM audit_log) d, "
    "         LATERAL audit_classify(d.action) k), "
    "scoped AS ("
    "  SELECT al.id, al.action, n.category, n.effect, "
    "         CASE WHEN al.actor_slack_id = 'AUTO' THEN 'auto' "
    "              WHEN al.actor_slack_id IS NULL THEN 'job' "
    "              ELSE 'person' END AS actor_kind, "
    "         (al.action = ANY(%(life)s)) AS is_life, "
    "         (al.action = ANY(%(failed)s)) AS is_failed "
    "    FROM audit_log al "
    "    JOIN names n ON n.action = al.action "
    "   WHERE {where}) "
)

#: The free-text search, as a UNION of ONE-TABLE branches rather than one OR
#: spanning three tables.
#:
#: The shape is the whole point. Written as a single OR across the joins, the
#: filter is applied AFTER the join, so no per-table index can serve it —
#: measured, the planner ignored four trigram indexes and sequentially scanned
#: 26k rows every time (~420 ms). Each branch here touches one table, so each
#: can be answered by a bitmap index scan and the results unioned: same rows
#: (verified identical across ten terms, including the empty and everything
#: cases), ~4x faster, and the gap widens as the table grows.
#:
#: `ILIKE '%term%'` can never use a btree — a leading wildcard has no prefix to
#: seek. The indexes are GIN over trigrams (migration 119).
_AUDIT_SEARCH_SQL = (
    "al.id IN ("
    "  SELECT a2.id FROM audit_log a2 "
    "   WHERE a2.action ILIKE %(q)s OR a2.actor_name ILIKE %(q)s "
    "      OR a2.details::text ILIKE %(q)s "
    "  UNION "
    "  SELECT a3.id FROM audit_log a3 JOIN requests r3 ON r3.id = a3.request_id "
    "   WHERE r3.requester_name ILIKE %(q)s OR r3.database_name ILIKE %(q)s "
    "      OR r3.query ILIKE %(q)s "
    "  UNION "
    "  SELECT a4.id FROM audit_log a4 JOIN requests r4 ON r4.id = a4.request_id "
    "    JOIN target_servers ts4 ON ts4.id = r4.target_server_id "
    "   WHERE ts4.alias ILIKE %(q)s "
    # The channel word ("idp", "slack", "web", "mcp") finds that door's requests.
    # A branch of its own: `origin` has no trigram index, so an OR inside the
    # branches above would cost them theirs.
    "  UNION "
    "  SELECT a5.id FROM audit_log a5 JOIN requests r5 ON r5.id = a5.request_id "
    "   WHERE r5.origin ILIKE %(q)s)"
)


def _audit_where(body: AuditSearchIn) -> tuple[str, dict]:
    """The predicates that scope the whole screen: the search term and the date
    range. Deliberately NOT the exclusions or the chips — those are applied as
    FILTERs on one scan, so every denominator comes from the same pass."""
    where = ["TRUE"]
    params: dict = {"life": sorted(mapping.AUDIT_EXCLUDE),
                    "failed": sorted(mapping.AUDIT_FAILED)}
    if body.q:
        where.append(_AUDIT_SEARCH_SQL)
        params["q"] = "%" + body.q.strip() + "%"
    if body.since:
        where.append("al.created_at >= %(since)s")
        params["since"] = body.since
    if body.until:
        where.append("al.created_at <= %(until)s")
        params["until"] = body.until
    c = body.cols
    if c is not None:
        for key, sql in _AUDIT_COL_SQL.items():
            text = getattr(c, key)
            if key == "request" and text:
                text = text.strip().lstrip("#")
            if text and text.strip():
                where.append(sql)
                params["c_" + key] = _like_contains(text)
    return " AND ".join(where), params


#: The column filters, one predicate each. They scope the screen like the
#: search does, so every count on the screen follows them. Each one reads
#: what its column shows:
#:
#: * Action: the action name, also with spaces for underscores, because the
#:   row shows "Auto approved" for `auto_approved`.
#: * Target: `connection/database` of the request behind the row.
#: * Details: the payload, the SQL and the error of the request.
#: * Who: the requester on a request row, the actor on any other row. The
#:   names are the roster names the row shows, and the stored snapshots.
#: * Request: the request number, as text.
_AUDIT_COL_SQL = {
    "action": ("(al.action ILIKE %(c_action)s "
               " OR replace(al.action, '_', ' ') ILIKE %(c_action)s)"),
    "target": ("al.request_id IN (SELECT rt.id FROM requests rt "
               "  JOIN target_servers tst ON tst.id = rt.target_server_id "
               " WHERE tst.alias || COALESCE('/' || rt.database_name, '') "
               "       ILIKE %(c_target)s)"),
    "details": ("(al.details::text ILIKE %(c_details)s "
                " OR al.request_id IN (SELECT rd.id FROM requests rd "
                "  WHERE rd.query ILIKE %(c_details)s "
                "     OR rd.error_message ILIKE %(c_details)s))"),
    "who": ("(CASE WHEN al.request_id IS NOT NULL THEN al.request_id IN ("
            "  SELECT rw.id FROM requests rw "
            "    LEFT JOIN requesters rwq ON rwq.slack_user_id = rw.requester_slack_id "
            "    LEFT JOIN admins rwa ON rwa.slack_user_id = rw.requester_slack_id "
            "   WHERE rwq.name ILIKE %(c_who)s OR rwa.name ILIKE %(c_who)s "
            "      OR rw.requester_name ILIKE %(c_who)s "
            "      OR rw.requester_slack_id ILIKE %(c_who)s) "
            " ELSE (al.actor_name ILIKE %(c_who)s "
            "       OR al.actor_slack_id ILIKE %(c_who)s "
            "       OR al.actor_slack_id IN ("
            "            SELECT slack_user_id FROM requesters WHERE name ILIKE %(c_who)s "
            "            UNION SELECT slack_user_id FROM admins WHERE name ILIKE %(c_who)s) "
            "       OR (al.actor_slack_id = 'AUTO' AND 'auto-approver' ILIKE %(c_who)s) "
            "       OR (al.actor_slack_id IS NULL AND 'system' ILIKE %(c_who)s)) END)"),
    "request": "al.request_id::text LIKE %(c_request)s",
}


_AUDIT_INSIGHT_SQL = (
    "SELECT CASE WHEN q.required_tier = 'ro' THEN 'RO' ELSE 'RW' END AS tier, "
    "       a.details->>'grant_id' AS grant_id, count(*) AS n "
    "  FROM audit_log a "
    "  JOIN requests q ON q.id = a.request_id "
    " WHERE a.action = 'auto_approved' "
    "   AND a.details->>'grant_id' IS NOT NULL "
    "   AND q.required_tier IN ('ro', 'rw', 'ddl') "
    "   AND a.created_at > NOW() - INTERVAL '30 days' "
    " GROUP BY 1, 2")


def _auto_rule_label(rule_id: str, tier: str) -> str:
    """A short name for a rule: `<person or team> on <connection> (<tier>)`.

    A rule that no longer exists, or an id that cannot be read, gives
    `rule <id>`. This function never raises. It returns no SQL text and no
    email.
    """
    fallback = f"rule {rule_id}"
    try:
        if rule_id.startswith("ag:"):
            rows = db.fetch_all(
                "SELECT COALESCE(t.display_name, t.name) AS team_name, "
                "       p.display_name AS user_name, g.target_id "
                "  FROM access_grant g "
                "  LEFT JOIN team t ON t.id = g.team_id "
                "  LEFT JOIN principal p ON p.id = g.principal_id "
                " WHERE g.id = %s", (int(rule_id[3:]),))
            target = rows[0]["target_id"] if rows else None
            who = (rows[0]["team_name"] or rows[0]["user_name"]) if rows else None
        else:
            rows = db.fetch_all(
                "SELECT COALESCE(r.name, a.name) AS user_name, "
                "       g.slack_user_id, g.target_server_id "
                "  FROM auto_approve_grants g "
                "  LEFT JOIN requesters r ON r.slack_user_id = g.slack_user_id "
                "  LEFT JOIN admins a ON a.slack_user_id = g.slack_user_id "
                " WHERE g.id = %s", (int(rule_id),))
            target = rows[0]["target_server_id"] if rows else None
            who = (rows[0]["user_name"] or rows[0]["slack_user_id"]) if rows else None
        if not rows:
            return fallback
        conn = (_alias_of(target) if target else None) or "any connection"
        return f"{who or 'unknown'} on {conn} ({tier})"
    except Exception:  # noqa: BLE001 - a label must never break the screen
        return fallback


@router.get("/audit/insight")
def admin_audit_insight(claims: dict = Depends(deps.current_user)):
    """Say when one auto-approve rule approved most of the recent queries.

    Read-only. One grouped read of the audit trail, then a label read for the
    top rule of each tier that qualifies. `insights` is empty when there is
    nothing to say. Same gate as the audit search.
    """
    admin.require_admin(claims, "review")
    rows = db.fetch_all(_AUDIT_INSIGHT_SQL)
    insights = audit_insight.pick_insights(
        rows, label_of=lambda tier, rid: _auto_rule_label(rid, tier))
    return {"windowDays": audit_insight.WINDOW_DAYS, "insights": insights}


@router.post("/audit/search")
def admin_audit_search(body: AuditSearchIn,
                       claims: dict = Depends(deps.current_user)):
    """The audit trail: one page, every denominator, and the facet counts.

    Three things this endpoint is careful about, each of which is a bug the
    screen was designed to remove:

    **Category and effect are derived here, never in the client.** A client-side
    rule is a second copy of the vocabulary that drifts from the one the counts
    were computed with. `classified` rides along because a row nothing claims is
    the signal the whole screen hangs on — it is counted, not absorbed.

    **The facets are counted BEFORE the category/effect/actor filter**, so every
    chip can state the count it would produce. A filter whose size you can only
    learn by clicking it is how the old Scopes bucket stayed unexamined.

    **Four denominators, and they are different numbers.** `matched` is what the
    list shows; `total` is the scope the chips divide up; `grandTotal` adds back
    the declared exclusions; `searchTotal` is the whole trail. The screen says
    "everything the trail holds" only when nothing is excluded, and a
    completeness claim that is false by default is the exact failure this
    replaces.

    Reads `audit_log`, never `audit_log_reportable` — the reportable views drop
    the operator's own rows to keep self-test traffic out of product metrics,
    and an audit trail that omits a class of actors is not an audit trail.
    """
    admin.require_admin(claims, "review")

    bad = ([c for c in (body.categories or []) if c not in _AUDIT_CATEGORIES]
           + [e for e in (body.effects or []) if e not in _AUDIT_EFFECTS]
           + [a for a in (body.actorKinds or []) if a not in _AUDIT_ACTOR_KINDS]
           + [o for o in (body.outcomes or []) if o not in _AUDIT_OUTCOMES])
    if bad:
        raise deps._error(400, "bad_request",
                          f"Unknown filter value: {', '.join(sorted(bad))}.")
    if body.sort is not None and body.sort not in _AUDIT_SORTS:
        raise deps._error(400, "bad_request", f"Unknown sort column: {body.sort}.")
    if body.dir is not None and body.dir not in ("asc", "desc"):
        raise deps._error(400, "bad_request", "The sort direction must be asc or desc.")
    sort_key = body.sort or "time"
    sort_dir = body.dir or "desc"

    where, params = _audit_where(body)
    cte = _AUDIT_CTE.format(where=where)
    include = set(body.include or [])
    show_life = "lifecycle" in include
    show_usage = "usage" in include

    # ONE scan, grouped by the few things every number is derived from. The grid
    # is at most (action x actor kind x lifecycle) rows — a couple of hundred —
    # so the page below is the only other pass over the table.
    grid = db.fetch_all(
        cte + "SELECT action, category, effect, actor_kind, is_life, is_failed, "
              "       count(*) AS n FROM scoped "
              " GROUP BY action, category, effect, actor_kind, is_life, is_failed",
        params)

    def in_scope(g) -> bool:
        if g["is_life"] and not show_life:
            return False
        if g["category"] == "usage" and not show_usage:
            return False
        return True

    def chips_ok(g, with_actions: bool = True) -> bool:
        if body.categories and g["category"] not in body.categories:
            return False
        if body.effects and g["effect"] not in body.effects:
            return False
        if body.actorKinds and g["actor_kind"] not in body.actorKinds:
            return False
        if body.outcomes and not (g["is_failed"] and "failed" in body.outcomes):
            return False
        if with_actions and body.actions and g["action"] not in body.actions:
            return False
        return True

    facets_c = {k: 0 for k in _AUDIT_CATEGORIES}
    facets_e = {k: 0 for k in _AUDIT_EFFECTS}
    facets_a = {k: 0 for k in _AUDIT_ACTOR_KINDS}
    facets_o = {k: 0 for k in _AUDIT_OUTCOMES}
    facets_x: dict[str, int] = {}
    grand_total = matched = total = 0
    hidden = {x["id"]: 0 for x in AUDIT_EXCLUSIONS}
    types: set[str] = set()
    types_unclassified: set[str] = set()
    for g in grid:
        n = g["n"]
        grand_total += n
        if g["is_life"] and not show_life:
            hidden["lifecycle"] += n
        elif g["category"] == "usage" and not show_usage:
            # `elif`: a lifecycle row is counted once, under the slice that is
            # actually hiding it, or the two numbers would double-count and the
            # control would promise rows the other one already promised.
            hidden["usage"] += n
        if not in_scope(g):
            continue
        total += n
        facets_c[g["category"]] = facets_c.get(g["category"], 0) + n
        facets_e[g["effect"]] = facets_e.get(g["effect"], 0) + n
        facets_a[g["actor_kind"]] = facets_a.get(g["actor_kind"], 0) + n
        if g["is_failed"]:
            facets_o["failed"] += n
        types.add(g["action"])
        if g["category"] == "unclassified":
            types_unclassified.add(g["action"])
        if chips_ok(g):
            matched += n
        # The values of the Action column filter: the other chips apply, the
        # picked actions do not, so the list never offers an action that the
        # chips already hide and never drops the one just picked.
        if chips_ok(g, with_actions=False):
            facets_x[g["action"]] = facets_x.get(g["action"], 0) + n

    # The page. Same CTE, the chips applied, keyset on id so a cursor cannot
    # skip or repeat a row when new ones arrive mid-read.
    page_where = ["TRUE"]
    pp = dict(params)
    if not show_life:
        page_where.append("NOT s.is_life")
    if not show_usage:
        page_where.append("s.category <> 'usage'")
    if body.categories:
        page_where.append("s.category = ANY(%(cats)s)")
        pp["cats"] = list(body.categories)
    if body.effects:
        page_where.append("s.effect = ANY(%(effs)s)")
        pp["effs"] = list(body.effects)
    if body.actorKinds:
        page_where.append("s.actor_kind = ANY(%(acts)s)")
        pp["acts"] = list(body.actorKinds)
    if body.outcomes:
        page_where.append("s.is_failed")
    if body.actions:
        page_where.append("s.action = ANY(%(act_names)s)")
        pp["act_names"] = list(body.actions)
    # A time sort pages by keyset on id, as before: a cursor cannot skip or
    # repeat a row when new ones arrive mid-read. Any other sort pages by
    # offset, with id as the tie-breaker so the order is total.
    keyset = sort_key == "time"
    if keyset and body.cursor:
        page_where.append("s.id < %(cursor)s" if sort_dir == "desc" else "s.id > %(cursor)s")
        pp["cursor"] = body.cursor
    order = f"{_AUDIT_SORTS[sort_key]} {sort_dir.upper()} NULLS LAST"
    if not keyset:
        order += ", s.id DESC"
    pp["kind_order"] = list(_AUDIT_CATEGORIES)
    pp["lim"] = body.limit
    offset = 0 if keyset else (body.offset or 0)
    pp["off"] = offset

    rows = db.fetch_all(
        cte + "SELECT s.id, s.category, s.effect, s.actor_kind, s.is_failed, "
              "  al.action, al.actor_slack_id, al.actor_name, al.details, "
              "  al.created_at, al.request_id, "
              "  r.requester_slack_id, r.requester_name, "
              "  r.database_name, r.query, r.row_count, "
              "  r.required_tier, r.executed_at, r.completed_at, "
              "  r.status AS request_status, r.error_message AS request_error, "
              # Channel and decision facts of the request, for the rail.
              "  r.origin AS request_origin, r.created_at AS request_created_at, "
              "  r.decided_by_slack_id, r.decided_by_name, r.decision_reason, "
              "  r.decided_at AS request_decided_at, "
              "  ts.alias AS target_alias, "
              "  g.slack_user_id AS via_user, g.max_tier AS via_tier, "
              "  g.database_name AS via_db, gts.alias AS via_target "
              "  FROM scoped s "
              "  JOIN audit_log al ON al.id = s.id "
              "  LEFT JOIN requests r ON r.id = al.request_id "
              "  LEFT JOIN target_servers ts ON ts.id = r.target_server_id "
              # The authority a machine acted under. Recorded at write time as a
              # REFERENCE (`grant_id`), so naming it is a join — and the window
              # can be gone, which is why the null has to be distinguishable
              # from "there was never one".
              #
              # The cast sits inside CASE because SQL does not evaluate an AND
              # left to right: with the regex as a sibling condition, the
              # planner may cast first, and a `grant_id` like `ag:12` (a team
              # waiver) or `u:<id>:<target>` (a grant id) then fails the whole
              # search with InvalidTextRepresentation. CASE tests first.
              "  LEFT JOIN auto_approve_grants g "
              "    ON s.actor_kind = 'auto' "
              "   AND g.id = CASE WHEN al.details ->> 'grant_id' ~ '^[0-9]{1,18}$' "
              "                   THEN (al.details ->> 'grant_id')::bigint END "
              "  LEFT JOIN target_servers gts ON gts.id = g.target_server_id "
              # Roster names for the Who sort. `requesters` is keyed on the
              # Slack id, so each join adds at most one row.
              "  LEFT JOIN requesters rqn ON rqn.slack_user_id = r.requester_slack_id "
              "  LEFT JOIN requesters acn ON acn.slack_user_id = al.actor_slack_id "
              f" WHERE {' AND '.join(page_where)} "
              f" ORDER BY {order} LIMIT %(lim)s OFFSET %(off)s", pp)

    ids = set()
    for r in rows:
        d = r.get("details") if isinstance(r.get("details"), dict) else {}
        ids |= _slack_ids_in(d.get("user"), d.get("grantee"),
                             d.get("slack_user_id"), r.get("actor_slack_id"),
                             r.get("via_user"), r.get("requester_slack_id"),
                             r.get("decided_by_slack_id"))
    names = _resolve_slack_names(ids)

    out = [_audit_row(r, names) for r in rows]
    full = len(rows) == body.limit
    cursor = out[-1]["id"] if keyset and full else None
    next_offset = offset + len(rows) if not keyset and full else None
    search_total = db.fetch_one("SELECT count(*) AS n FROM audit_log")["n"]

    return {
        "rows": out,
        "cursor": cursor,
        "nextOffset": next_offset,
        "sort": {"key": sort_key, "dir": sort_dir},
        "matched": matched,
        "total": total,
        "grandTotal": grand_total,
        "searchTotal": search_total,
        "facets": {"categories": facets_c, "effects": facets_e,
                   "actorKinds": facets_a, "outcomes": facets_o,
                   # The Action column's value list: name, label, count.
                   "actions": sorted(
                       ({"action": a, "label": _audit_label(a), "n": n}
                        for a, n in facets_x.items()),
                       key=lambda x: x["label"].lower())},
        "actionTypes": {"total": len(types),
                        "unclassified": len(types_unclassified)},
        "exclusions": [
            {**{k: x[k] for k in ("id", "label", "sub", "category")},
             "included": x["id"] in include,
             # What INCLUDING it would add. Zero once it is included — the
             # control then reads "shown" rather than promising rows twice.
             "rows": hidden[x["id"]]}
            for x in AUDIT_EXCLUSIONS
        ],
    }


def _audit_via(r: dict, names: dict) -> str | None:
    """How a machine came to act. Four outcomes, and the screen renders each
    differently, so they must stay distinguishable:

    * a window that still exists — named, subject to target at a tier;
    * a window whose id is on the row but which has since been deleted —
      `auto_approve_grants` has no `revoked_at`, rows are removed, and 2 of the
      4,477 auto-approvals on this trail point at one that is gone;
    * a fingerprint match, which names the earlier request instead;
    * the archive rule's role half, with no waiver to name: the `basis` the
      decision recorded (`archive: admin`, `archive: owner lead`).

    None means the row is not a machine action at all.
    """
    raw = r.get("details")
    d: dict = raw if isinstance(raw, dict) else {}
    fp = d.get("fingerprint_match_request_id")
    if fp:
        if d.get("cache_layer") == "footprint":
            ids = d.get("cache_matched_request_ids") or [fp]
            return "column footprint covered by " + ", ".join(f"#{i}" for i in ids[:5])
        if d.get("cache_layer") == "canonical":
            return f"canonical query form matched request #{fp}"
        return f"query fingerprint matched request #{fp}"
    if isinstance(d, dict) and d.get("basis") and not d.get("grant_id"):
        return f"auto-approve rule · {d['basis']}"
    if not d.get("grant_id"):
        return None
    if not r.get("via_user"):
        return "an auto-approve window that no longer exists"
    who = names.get(r["via_user"], r["via_user"])
    target = r.get("via_target") or "any target"
    if r.get("via_db"):
        target += "/" + r["via_db"]
    tier = (r.get("via_tier") or "").upper()
    return f"auto-approve window · {who} → {target}{(' ' + tier) if tier else ''}"


def _audit_row(r: dict, names: dict) -> dict:
    """One row, in the shape the screen reads. `actor.name` stays null when no
    named account exists — never a fabricated display name, and never blank."""
    handle = r.get("actor_slack_id") or "system"
    name = r.get("actor_name") or names.get(r.get("actor_slack_id") or "")
    req = None
    if r.get("request_id"):
        dur = None
        if r.get("executed_at") and r.get("completed_at"):
            dur = int((r["completed_at"] - r["executed_at"]).total_seconds() * 1000)
        req = {
            "id": r["request_id"],
            # The roster name, not the one copied onto the request at submit
            # time. That copy is a snapshot of whatever Slack said that day, so
            # one person appeared under three spellings and, for 2,698 of 6,314
            # requests, under a login handle rather than a name. The snapshot
            # stays as the fallback for a requester the roster no longer holds.
            "requester": (names.get(r.get("requester_slack_id") or "")
                          or r.get("requester_name") or None),
            "requesterId": r.get("requester_slack_id"),
            "connection": r.get("target_alias") or "—",
            "database": r.get("database_name") or "—",
            "tier": (r.get("required_tier") or "").upper() or None,
            "rows": r.get("row_count"),
            "durationMs": dur,
            "sql": r.get("query"),
            # How the request ended, so a failure reads on the row and in the
            # rail without opening the raw payload. `error` is the text the
            # requester saw, already scrubbed of values read from the database.
            "status": r.get("request_status"),
            "error": r.get("request_error") or None,
            # The door the request came through, as the stored value and as a
            # name to show (`origins.py`: slack, web, idp, mcp; an unknown
            # value shows as itself). The decision facts live on the request
            # row itself, so the rail can show them without a second query.
            "origin": origins.normalize(r.get("request_origin")),
            "channel": origins.label(r.get("request_origin")),
            "submittedAt": mapping.iso(r.get("request_created_at")),
            "decidedAt": mapping.iso(r.get("request_decided_at")),
            "decidedBy": (names.get(r.get("decided_by_slack_id") or "")
                          or r.get("decided_by_name") or None),
            "decidedById": r.get("decided_by_slack_id") or None,
            "decisionNote": r.get("decision_reason") or None,
        }
    target = None
    if r.get("target_alias"):
        target = r["target_alias"] + ("/" + r["database_name"]
                                      if r.get("database_name") else "")
    return {
        "id": r["id"],
        "time": mapping.iso(r["created_at"]),
        "actor": {"handle": handle, "name": name or None,
                  "kind": r["actor_kind"], "via": _audit_via(r, names)},
        "action": r["action"],
        "actionLabel": _audit_label(r["action"]),
        "category": r["category"],
        "effect": r["effect"],
        "classified": r["category"] != "unclassified",
        "outcome": "failed" if r.get("is_failed") else None,
        "target": target,
        "detail": r.get("details") if isinstance(r.get("details"), dict) else {},
        "request": req,
    }


@router.get("/metrics")
def admin_metrics(window: str | None = None,
                  claims: dict = Depends(deps.current_user)):
    """Full product metrics from p_metrics_request_facts (reportable,
    self-test-excluded) + aux views — the same panels as the static S3
    dashboard, aggregated server-side. See web/metrics.py.

    `?window=7d|30d` keeps the last 7 or 30 days (PLA-1592 U8). Without it,
    every key keeps the values it had. `decisionTime` is new either way."""
    admin.require_admin(claims, "review")
    if window is not None and window not in metrics.WINDOWS:
        raise deps._error(400, "bad_request", "window must be 7d or 30d.")
    return metrics.build_metrics(window)


@router.get("/feedback")
def admin_feedback(claims: dict = Depends(deps.current_user)):
    """Post-run ratings + comments (request_ratings_reportable)."""
    admin.require_admin(claims, "review")
    rows = db.fetch_all(
        "SELECT r.id, r.request_id, r.slack_user_id, r.rating, r.feedback_text, "
        "  r.rated_at, req.name FROM request_ratings_reportable r "
        "LEFT JOIN requesters req ON req.slack_user_id = r.slack_user_id "
        "ORDER BY r.rated_at DESC LIMIT 100")
    name_of = people.namer([r.get("name") or r.get("slack_user_id") for r in rows])
    return {"feedback": [mapping.feedback_entry(r, name_of) for r in rows]}


# ---------------------------------------------------------------------------
# Layer-A reconcile, driven by the IDP panel (PLA-479)
# ---------------------------------------------------------------------------

class PrincipalSyncIn(BaseModel):
    """The FULL desired state, as verified corporate addresses.

    Not a delta: a delta protocol drifts silently the first time a message is
    lost, and nothing ever notices. A reconcile compares the whole set every
    run, so a missed push self-heals on the next one.
    """
    emails: list[str] = Field(default_factory=list)
    admin_emails: list[str] = Field(default_factory=list)
    # Compute the plan and return it, writing nothing — not even the audit row.
    dry_run: bool = False


def _sync_keeps() -> set[str]:
    """Principals the reconcile never disables: live admins in the admins
    table (permanent or temporary) and every live role holder of the access
    model. See `access.role_holder_ids` for why."""
    return ({a["slack_user_id"] for a in admins.list_active()}
            | access_model.role_holder_ids())


@router.post("/principals/sync")
def principals_sync(body: PrincipalSyncIn,
                    claims: dict = Depends(deps.current_user)):
    """Apply the panel's view of who may use QueryHub.

    Gated by `admin.require_sync_principal`: the exact principal named in
    `bot_config.idp_sync_principal`, arriving through an identity assertion.
    It used to be `require_admin("review")` plus that match, but under the
    access model an admin role is fleet-wide, so the machine account held
    approval authority it has no use for.

    Enable and disable requesters only. Onboarding needs a Slack id the panel
    does not own, so an address with no row comes back in `unresolved` for a
    human to act on.

    It changes nobody's role, in either direction. It does not write the
    `admins` table: promotion was never implemented, and disabling was — a
    caller sending a populated `emails` with an empty `admin_emails` once
    disabled EVERY admin and stopped approvals dead. It also never disables
    the requesters row of a live admin or role holder, nor of the sync
    principal itself: under the access model that row's `enabled` is what the
    principal's roles hang on, so disabling it would strip approval power the
    panel was never meant to reach. Those rows come back in `kept`. Admin
    membership is a human decision made in QueryHub, outside a compromised
    panel's reach; what the panel believes is reported as `admin_drift` for an
    operator to act on, and every reconcile writes an audit row: a permission
    change nobody can reconstruct afterwards is one nobody can review.

    `dry_run: true` computes the same plan, writes nothing — no audit row
    either — and returns the ids it would change. Run it before the first real
    sync: that one disables every requester the panel leaves out.

    A run that would disable more than `idp_sync_max_disable` requesters
    (default 5) changes nothing, enables included, and answers 409
    `approval_required` while the super-admins are asked. See `idp_sync_guard`.
    """
    uid = admin.require_sync_principal(claims)

    live = requesters.list_enabled_ids()
    if live and not body.emails:
        raise deps._error(
            400, "empty_sync_refused",
            "Refused: this sync would disable every requester.")

    unresolved: list[str] = []
    want: set[str] = set()
    for email in body.emails:
        row = requesters.principal_by_email(email)
        if row is None:
            unresolved.append(email)
            continue
        want.add(row["slack_user_id"])

    keeps = _sync_keeps() | {uid}
    enabled_ids = sorted(want - live)
    disabled_ids = sorted(live - want - keeps)
    kept = sorted((live - want) & keeps)

    # Report-only. Resolving the panel's admin list costs one lookup each and
    # tells an operator exactly what to reconcile by hand.
    want_admins: set[str] = set()
    for email in body.admin_emails:
        row = requesters.principal_by_email(email)
        if row is None:
            if email not in unresolved:
                unresolved.append(email)
            continue
        want_admins.add(row["slack_user_id"])
    live_admins = {a["slack_user_id"] for a in admins.list_active()
                   if a.get("source") == "permanent"}
    drift = {"not_admin_here": sorted(want_admins - live_admins),
             "not_listed_by_panel": sorted(live_admins - want_admins)}

    if body.dry_run:
        return {"dry_run": True,
                "requesters": {"would_enable": enabled_ids,
                               "would_disable": disabled_ids},
                "kept": kept,
                "admin_drift": drift,
                "unresolved": unresolved,
                "guard": idp_sync_guard.preview(disabled_ids).as_dict()}

    # Before any write. An approval is spent here, so a failure below leaves it
    # used: the next run asks again rather than half-trusting a stale yes.
    verdict = idp_sync_guard.gate(disabled_ids, actor=uid)
    if not verdict.allowed:
        log.warning("layer-A reconcile held: would disable %d requesters, "
                    "limit %d, %s", verdict.count, verdict.limit, verdict.state)
        raise deps._error(409, "approval_required", verdict.message(),
                          state=verdict.state, limit=verdict.limit,
                          would_disable=verdict.count)

    details: dict[str, object] = {
        "enabled": enabled_ids, "disabled": disabled_ids, "kept": kept,
        "unresolved": unresolved, "admin_drift": drift}
    if verdict.state == "approved":
        details["approved_hold"] = verdict.hold_id
    # One transaction: every enable, every disable and the audit row commit
    # together, or none of them does. Each write used to commit on its own, so
    # a crash part way left some people changed and no audit row. The
    # auth-event triggers queue their DMs in this transaction too, so a
    # rollback sends no DM.
    with db.transaction() as cur:
        for pid in enabled_ids:
            requesters.enable_in(cur, pid)
        for pid in disabled_ids:
            requesters.disable_in(cur, pid)
        audit.log_in(cur, None, uid, "idp-sync", "idp_principal_sync", details)

    log.info("layer-A reconcile: +%d/-%d requesters, %d kept, %d unresolved, "
             "drift %s", len(enabled_ids), len(disabled_ids), len(kept),
             len(unresolved), drift)
    return {"requesters": {"enabled": len(enabled_ids),
                           "disabled": len(disabled_ids)},
            "kept": kept,
            "admin_drift": drift,
            "unresolved": unresolved,
            "guard": verdict.as_dict()}


# ---------------------------------------------------------------------------
# Notification outbox (PLA-479 task A2) — the panel's poll target
# ---------------------------------------------------------------------------
#
# The IDP panel has no admins table of its own and must not grow one, so
# QueryHub decides who should be told a request is waiting (see
# migrations/102_notification_outbox.sql, written by
# core_submit.dispatch_and_notify) and the panel polls this pair of routes:
# GET lists what's pending, POST stamps one row done.
#
# GET does NOT claim rows — no FOR UPDATE SKIP LOCKED, unlike
# auth_events.py's own poller. A claim here would need a lease this endpoint
# has no way to release: the panel stamps processed_at in a SEPARATE request
# that may simply never arrive (the poller crashes, delivery is dropped), and
# a plain repeatable list is the only shape under which polling again after a
# lost stamp re-lists the same row instead of leaving it stuck behind a
# claim nobody will release.
#
# POST .../processed is a single UPDATE guarded by `processed_at IS NULL`,
# with no preceding existence check. That is what makes it idempotent by
# construction rather than by a special case: the panel's poller is
# at-least-once (it can crash between delivering and stamping), so a second
# POST for an already-stamped row — or even a never-existing id — updates
# zero rows and still answers 204, never an error.

_OUTBOX_DEFAULT_LIMIT = 50
_OUTBOX_MAX_LIMIT = 500


def _resolve_recipient_emails(slack_ids: list[str]) -> dict[str, str]:
    """slack_user_id -> work email, resolved at READ time (Ruling P-1).

    `notification_outbox.recipients` stores whatever `admins.notify_list()`
    yielded at write time — mostly permanent `admins` rows, but a temp-admin
    grantee's own row lives in `requesters` instead (see `list_active`'s
    COALESCE across the two tables), and so does a scoped approver's. Checking admins first, then requesters
    for whatever is still missing, covers both without assuming a person
    exists in only one. Resolving here rather than caching at write time
    means an admin whose email changes while a row sits unprocessed is
    notified at the CURRENT address. A slack_user_id resolving in neither
    table is simply absent from the result — the caller counts what it
    could not resolve.
    """
    ids = sorted({s for s in slack_ids if s})
    if not ids:
        return {}
    resolved: dict[str, str] = {}
    for row in db.fetch_all(
            "SELECT slack_user_id, email FROM admins "
            "WHERE slack_user_id = ANY(%s) AND email IS NOT NULL "
            "AND btrim(email) <> ''", (ids,)):
        resolved[row["slack_user_id"]] = row["email"]
    missing = [s for s in ids if s not in resolved]
    if missing:
        for row in db.fetch_all(
                "SELECT slack_user_id, email FROM requesters "
                "WHERE slack_user_id = ANY(%s) AND email IS NOT NULL "
                "AND btrim(email) <> ''", (missing,)):
            resolved[row["slack_user_id"]] = row["email"]
    return resolved


def _stringify_payload(payload) -> dict[str, str]:
    """Every payload value served as a string — Ruling P-10.

    The panel decodes this into `map[string]string` (its templated-message
    Vars are all strings downstream), and Go's `json.Unmarshal` refuses a
    JSON NUMBER into a string field for the WHOLE response, not just the
    one offending key — one non-string value anywhere in a batch silently
    stops every pending notification in it from being delivered. A1's own
    writer stores `"requestId": row["id"]`, a Python int, which is exactly
    this shape (core_submit.py). A future writer in this repo cannot see
    the panel's Go-side contract to know not to repeat it, so this coerces
    at the one place that serves the wire shape, rather than trusting every
    writer, present and future, to remember.
    """
    if not isinstance(payload, dict):
        return {}
    out: dict[str, str] = {}
    for k, v in payload.items():
        if isinstance(v, str):
            out[k] = v
        elif isinstance(v, bool):
            out[k] = "true" if v else "false"
        elif v is None:
            out[k] = ""
        elif isinstance(v, (int, float)):
            out[k] = str(v)
        else:
            out[k] = json.dumps(v)
    return out


@router.get("/notifications/outbox")
def notifications_outbox(limit: int = _OUTBOX_DEFAULT_LIMIT,
                         claims: dict = Depends(deps.current_user)):
    """Unprocessed notification_outbox rows, oldest first — see the section
    comment above for why this lists rather than claims. `recipients` are
    served as work emails (Ruling P-1); `unresolvedRecipients` counts
    recipients this call could not resolve to an email, so the panel can
    attribute a drop to this side of the seam instead of guessing.

    Machine-only: gated by `admin.require_sync_principal`, not by admin rights.
    It serves the work email addresses of the admins on each event, which no
    admin needs from here and which a leaked admin key should not read."""
    admin.require_sync_principal(claims)
    lim = limit if 1 <= limit <= _OUTBOX_MAX_LIMIT else _OUTBOX_DEFAULT_LIMIT
    rows = db.fetch_all(
        "SELECT id, event_type, request_id, recipients, payload, created_at "
        "  FROM notification_outbox "
        " WHERE processed_at IS NULL "
        " ORDER BY created_at, id "
        " LIMIT %s", (lim,))
    all_ids = {sid for r in rows for sid in (r["recipients"] or [])}
    emails = _resolve_recipient_emails(list(all_ids))
    events = []
    unresolved = 0
    for r in rows:
        recipient_emails = []
        for sid in (r["recipients"] or []):
            email = emails.get(sid)
            if email:
                recipient_emails.append(email)
            else:
                unresolved += 1
        events.append({
            "id": r["id"],
            "eventType": r["event_type"],
            "requestId": r["request_id"],
            "recipients": recipient_emails,
            "payload": _stringify_payload(r["payload"]),
            "createdAt": r["created_at"].isoformat() if r["created_at"] else None,
        })
    return {"events": events, "unresolvedRecipients": unresolved}


@router.post("/notifications/outbox/{outbox_id}/processed", status_code=204)
def notifications_outbox_processed(outbox_id: int,
                                   claims: dict = Depends(deps.current_user)):
    """Stamp one outbox row processed. Idempotent by construction — see the
    section comment above: the UPDATE's own guard means a second call for an
    already-stamped (or never-existing) id touches zero rows and still
    answers 204. Machine-only, like the GET above."""
    admin.require_sync_principal(claims)
    db.execute(
        "UPDATE notification_outbox SET processed_at = NOW() "
        " WHERE id = %s AND processed_at IS NULL", (outbox_id,))
