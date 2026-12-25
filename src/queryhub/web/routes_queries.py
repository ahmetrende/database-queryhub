"""The heart of the web API: submit → (Slack approval) → status → result.

POST /queries runs the SAME core_submit pipeline as the Slack modal —
validation, grants, pre-flight, auto-approve, INSERT + audit, admin
fan-out, dispatch. The web adds: session auth, the live users.info
check before RW/DDL (AUTH.md §5), and contract-shaped JSON. Results
are served from the executor's stored file, which is masked already —
raw PII never reaches the browser.
"""
from __future__ import annotations

import asyncio
import contextlib
import csv
import io
import functools
import json
import logging
import os
import re
import shutil
import tempfile
import zipfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from collections.abc import Callable
from typing import Any, Literal, cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import (APIRouter, Depends, HTTPException, Query, Request, WebSocket,
                     WebSocketDisconnect)
from fastapi.responses import FileResponse, StreamingResponse
from starlette.background import BackgroundTask
from pydantic import BaseModel, Field

from .. import people
from .. import admins, audit as audit_mod
from .. import (ai, cancellation, core_submit, db, engines, local_users, origins,
               pending_expiry, pii,
               pre_flight, profile_sync, query_safety, requesters, result_export,
               sql_audit_comment)
from .. import config as cfg
from . import deps, mapping, sessions
from .routes_data import _alias_of, _conn_state_resolver, _target_by_alias
from .. import slack_client

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api", dependencies=[Depends(deps.block_pw_gate)])

_slack_client = None


def _bot_client():
    """The web process's own Slack client — used for admin fan-out and
    executor delivery, exactly like the bot process."""
    global _slack_client
    if not cfg.ENV.slack_enabled:
        return None  # vanilla profile: no Slack client; delivery/DMs no-op
    if _slack_client is None:
        _slack_client = slack_client.make(token=cfg.ENV.slack_bot_token)
    return _slack_client


# ---- POST /queries -----------------------------------------------------------

class ScheduleIn(BaseModel):
    runAt: str


class QueryIn(BaseModel):
    connectionId: str
    databaseId: str | None = None
    sql: str = Field(min_length=1, max_length=200_000)
    name: str | None = None
    justification: str | None = None
    schedule: ScheduleIn | None = None
    # The id this tab reserved when it opened (POST /queries/draft). Optional:
    # an older client, or a draft that has since been reaped, simply gets a
    # fresh id — see core_submit._claim_draft.
    draftId: int | None = None
    # A random key that this editor tab keeps while it is open. A
    # super-admin's PostgreSQL runs of one tab share one connection by it, so
    # a temp table or a SET of one run is there for the next (tab_session.py).
    # Any other request ignores it.
    sessionKey: str | None = Field(default=None, max_length=64)
    # The operator answered the "this deletes / rewrites everything" prompt.
    # Only meaningful for a super-admin: for anyone else that statement is a
    # blocker, and a blocker is not something a flag can clear.
    confirmed: bool = False
    # Show this result with PII masking off. Refused outright for anyone who is
    # not a super-admin, and re-checked against their standing again at
    # execution — see core_submit.validate_submission and executor._run.
    unmasked: bool = False
    # Where this one query runs: `auto` is the automatic routing (replicas.py),
    # `primary` never uses a replica, `replica` runs on `replicaId` -- which may
    # be left out when the connection has exactly one. Super-admin only, and
    # like `unmasked`, re-checked at execution. `replicaId` is read only when
    # runOn is `replica`.
    runOn: Literal["auto", "primary", "replica"] = "auto"
    replicaId: str | None = None
    # The SQL came from the AI assistant of the editor. A mark for the
    # approver, kept only while the assistant is on. No rule reads it.
    aiAssisted: bool = False
    # Also send the result to the requester in Slack. Kept only when Slack is
    # on and the person has a Slack id. The default is the web channel only.
    resultToSlack: bool = False
    # PostgreSQL only. Unqualified names resolve to this schema first. It
    # changes search_path only, never the grant, the tier or the masking.
    defaultSchema: str | None = Field(default=None, max_length=63)


class BatchItemIn(BaseModel):
    connectionId: str
    databaseId: str | None = None
    sql: str = Field(min_length=1, max_length=200_000)
    name: str | None = None
    # The default schema of the item's tab, as on a single query. A fleet run
    # sends none: one text for many databases has no one schema.
    defaultSchema: str | None = Field(default=None, max_length=63)


class BatchIn(BaseModel):
    items: list[BatchItemIn] = Field(min_length=1)
    justification: str | None = None
    schedule: ScheduleIn | None = None
    # Design asked whether a bundle 409s the same way. It does now: one flag
    # for the whole bundle, because a bundle is approved as one round and a
    # per-item confirmation would be a dialog answered N times for a decision
    # taken once. The reasons come back naming the item, so the operator still
    # sees which statement asked.
    confirmed: bool = False
    # A fleet run: one SQL text for many (target, database) pairs, one
    # approval, no auto-approve. Admin only. `onFailure` is 'continue' or
    # 'stop'; left out, the tier decides (RO continues, RW/DDL stops).
    fleet: bool = False
    onFailure: str | None = None
    # Same choice as on a single query. Every item carries it.
    resultToSlack: bool = False


_FLEET_NAMED_MAX = 20


def _fleet_pair(it: "BatchItemIn", alias: str | None = None) -> str:
    return f"{alias or it.connectionId} / {it.databaseId or 'default'}"


def _fleet_refusal(failures: list[str]):
    shown = failures[:_FLEET_NAMED_MAX]
    more = len(failures) - len(shown)
    msg = "Refused: the fleet run has " + (
        "one problem. " if len(failures) == 1 else f"{len(failures)} problems. ")
    msg += "; ".join(shown)
    if more > 0:
        msg += f" and {more} more"
    return deps._error(409, "fleet_refused", msg)


def _employment_gate(uid: str, what: str) -> None:
    """Before a write, Slack must say the person still works here, now.

    Gone: every session is revoked. No answer: the write is refused and the
    sessions stay, since a Slack outage says nothing about the person. Reads
    still pass on a recent answer (`deps.employment_verdict`); a write does
    not accept one. The one exception is a Slack outage that the operator
    declared (`web_employment_outage_until`): until its end time a write with
    no answer passes, and an audit row records it."""
    state = deps.slack_employment(uid)
    if state == "gone":
        sessions.revoke_user(uid, f"users.info: gone before {what}")
        raise deps._error(401, "unauthenticated",
                          "Refused: Slack reports that your account is gone.")
    if state != "active" and deps.outage_pass_for_write(uid, what):
        return
    if state != "active":
        raise deps._error(503, "server_error",
                          "Slack could not confirm your account just now. "
                          "QueryHub did not send the write. Try again in a minute.")


def slack_result_available(claims: dict) -> bool:
    """Can a result reach this person in Slack? Slack must be on, and the
    principal must be a Slack user id. A local account has no Slack id."""
    if not cfg.ENV.slack_enabled:
        return False
    return not local_users.is_local_identity(str(claims.get("sub") or ""))


def _result_to_slack(claims: dict, asked: bool) -> bool:
    """Store the per-request Slack choice only when it can work."""
    return bool(asked) and slack_result_available(claims)


def _origin_for(claims: dict) -> str:
    """Which door this request came through, decided here rather than taken
    from the caller.

    Every surface below reaches the same `/api/*` endpoints, so an IdP-proxied
    request inherits `origin='web'` unless something says otherwise — exactly
    what `origins`' own docstring warns about. It is derived from the
    authenticated provider and never from the request body: the panel cannot
    assert its own origin, for the same reason it cannot assert its own
    authority.
    """
    if claims.get("provider") == origins.IDP:
        return origins.IDP
    return origins.CLI if claims.get("client") == "cli" else origins.WEB


def _schedule_parts(claims: dict, runat_iso: str) -> tuple[str, str]:
    """Contract sends UTC ISO; core expects wall-clock date+time in the
    user's profile timezone (it converts back to UTC internally)."""
    dt = datetime.fromisoformat(runat_iso.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    tz_name = profile_sync.lookup_tz(claims["sub"]) or "UTC"
    try:
        local = dt.astimezone(ZoneInfo(tz_name))
    except ZoneInfoNotFoundError:
        local = dt.astimezone(timezone.utc)
    return local.strftime("%Y-%m-%d"), local.strftime("%H:%M")


_REJECTION_HTTP = {
    # field/reason → (status, contract error code)
    "tier_exceeds": (403, "forbidden"),
    "duplicate": (409, "conflict"),
    "server": (403, "forbidden"),
    "database": (403, "forbidden"),
    "rate_limit": (409, "conflict"),
    "kill_switch": (503, "server_error"),
    # The statement is allowed but has to be acknowledged first. 409 rather
    # than 422: nothing about the request is invalid, the client just has to
    # ask the operator and re-send with confirmed=true.
    #
    # A DISTINCT code, not the `conflict` it shared with duplicate and
    # rate_limit until now. The client has to tell "answer this question" from
    # "you already sent this", and with one code it could only do so by
    # matching the message text — which is fragile in the dangerous direction:
    # a duplicate mistaken for the question gets re-sent with confirmed=true
    # and duplicated for real. Measured on this codebase 2026-08-14, the
    # duplicate wording ("You already have an active request…") did not match
    # the client's duplicate regex, so that misfire was live.
    "needs_confirmation": (409, "confirmation_required"),
    # Asked for an unmasked result without super-admin standing.
    "not_super_admin": (403, "forbidden"),
    # A Jr DBA asked for one in a session that the person did not open.
    "unmasked_own_session": (403, "unmasked_own_session"),
    # A Jr DBA's statement changes a login that QueryHub uses.
    "shared_login": (403, "forbidden"),
    # Chose where the query runs without super-admin standing, and the three
    # ways a chosen replica cannot be one: the statement writes, the replica is
    # not one of this connection's enabled replicas, or there are several and
    # none was named.
    "run_on_not_super_admin": (403, "forbidden"),
    "replica_read_only": (400, "bad_request"),
    "replica_unknown": (400, "bad_request"),
    "replica_required": (400, "bad_request"),
    # The access existed and ran out. Its own code, not the `forbidden` it
    # would otherwise share with "you were never allowed here": one is a
    # renewal, the other is a mistake, and they are different screens. The
    # date rides along in `expiredOn` so nothing has to parse the sentence.
    "access_expired": (403, "access_expired"),
}


def _record_refusal(claims: dict, mode: str, target_id: int | None,
                    database: str | None, sql: str | None,
                    rej: core_submit.Rejection) -> None:
    """Keep what the web refused in submission_failures, as the Slack modal
    already does. A web refusal used to leave nothing behind: asked why a
    ClickHouse script was refused (2026-09-26), the only trace was an empty
    draft row and a 422 in the access log. A confirmation prompt is not a
    refusal and is not kept. Best-effort: a logging failure never changes the
    answer the user gets."""
    if rej.reason == "needs_confirmation":
        return
    try:
        db.execute(
            "INSERT INTO submission_failures "
            "(slack_user_id, slack_user_name, mode, target_server_id, "
            " database_name, query, errors) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb)",
            (claims.get("sub"), claims.get("name"), mode, target_id, database,
             # Stored, so masked: a refused role script still carries its password.
             query_safety.mask_password_literals(sql) if sql else sql,
             json.dumps({"web": rej.message, "reasons": list(rej.reasons or ())})))
    except Exception:
        log.exception("failed to record a web submission refusal for %s",
                      claims.get("sub"))


def _reject(rej: core_submit.Rejection):
    status, code = _REJECTION_HTTP.get(
        rej.reason or rej.field, (422, "validation"))
    raise deps._error(status, code, rej.message.replace("*", ""),
                      reasons=[r.replace("*", "") for r in rej.reasons],
                      **(rej.detail or {}))


def _ran_unmasked(request_id: int) -> bool:
    """Did this request's result actually come back unmasked?

    `executor._run` writes a `result_unmasked` audit row before running, and
    only when the live super-admin check passed — so its presence is the
    executed verdict rather than the requester's intent.
    """
    row = db.fetch_one(
        "SELECT 1 AS x FROM audit_log "
        " WHERE request_id = %s AND action = 'result_unmasked' LIMIT 1",
        (request_id,))
    return row is not None


def _client_ctx(request: Request) -> tuple[str | None, str | None]:
    """Client IP + user-agent for the audit trail (web-origin submits only).

    IP comes from deps.client_ip, which trusts X-Forwarded-For only behind a
    configured reverse proxy (web_trusted_proxy) — otherwise the header is
    client-spoofable and would poison the audit trail. UA is
    length-capped so a hostile client can't bloat the audit JSON."""
    ip = deps.client_ip(request)
    ua = request.headers.get("user-agent")
    if ua and len(ua) > 400:
        ua = ua[:400]
    return ip, ua


@router.post("/queries/draft", status_code=201)
def reserve_query_id(claims: dict = Depends(deps.current_user)):
    """Reserve the id a new query tab will submit under.

    So the number on screen is the request id from the first keystroke rather
    than appearing after submit. The row is a draft: no target, no SQL, and
    invisible to every reporting view (migration 086).

    Same gates as submitting — this writes a row, so it is not open to a
    half-authorized session.
    """
    deps.require_whitelisted(claims)
    deps.block_if_password_change_required(claims)
    return {"id": core_submit.reserve_request_id(claims["sub"])}


@router.post("/queries", status_code=201)
def submit_query(body: QueryIn, request: Request,
                 claims: dict = Depends(deps.current_user)):
    deps.require_whitelisted(claims)
    deps.block_if_password_change_required(claims)
    uid = claims["sub"]

    t = _target_by_alias(body.connectionId)
    if t is None:
        raise deps._error(404, "not_found",
                          f"Unknown connection '{body.connectionId}'.")
    # Disabled targets are admin-only, mirroring the Slack picker. An
    # existing-but-ungranted target is reported as 404 too (identical to
    # unknown) so a whitelisted user can't enumerate real server aliases
    # by distinguishing 403 (exists, no grant) from 404 (doesn't exist).
    # The grant is still authoritatively enforced by core_submit.
    from .. import admins, teams
    ungranted = teams.effective_grant_for_user(uid, t.id) is None
    if (not t.enabled and not admins.is_admin(uid)) or ungranted:
        raise deps._error(404, "not_found",
                          f"Unknown connection '{body.connectionId}'.")

    sched_date = sched_time = None
    if body.schedule is not None:
        try:
            sched_date, sched_time = _schedule_parts(claims, body.schedule.runAt)
        except ValueError:
            raise deps._error(422, "validation", "Invalid schedule.runAt.")

    client_ip, user_agent = _client_ctx(request)
    prep = core_submit.validate_submission(
        uid,
        claims.get("name") or uid,
        target_server_id=t.id,
        database_name=body.databaseId,
        query=body.sql,
        justification=body.justification,
        wants_result=True,
        result_format="csv",
        schedule_date=sched_date,
        schedule_time=sched_time,
        origin=_origin_for(claims),
        client_ip=client_ip,
        user_agent=user_agent,
        confirmed=body.confirmed,
        unmasked=body.unmasked,
        run_on=body.runOn,
        replica_id=body.replicaId if body.runOn == "replica" else None,
        # Migration 217: a connection closed to the AI assistant never
        # records a request as AI-assisted.
        ai_assisted=(body.aiAssisted and bool(getattr(t, "ai_allowed", True))
                     and ai.is_enabled_for(uid)),
        result_to_slack=_result_to_slack(claims, body.resultToSlack),
        default_schema=body.defaultSchema,
        session_key=body.sessionKey,
        sso=deps.signed_in_with_sso(claims),
        own_session=deps.own_session(claims),
    )
    if isinstance(prep, core_submit.Rejection):
        _record_refusal(claims, "web", t.id, body.databaseId, body.sql, prep)
        _reject(prep)

    # AUTH.md §5 — live employment check at the dangerous moment.
    if prep.required_mode in ("rw", "ddl") and deps.employment_checked(claims):
        _employment_gate(uid, "RW/DDL submit")

    outcome = core_submit.create_request(prep, draft_id=body.draftId)
    if isinstance(outcome, core_submit.Rejection):
        # A concurrent submission raced the rate-limit / duplicate guard and
        # lost at INSERT time.
        _reject(outcome)
    # Requester feedback lives in the web UI — dm_requester=False keeps
    # admin fan-out + dispatch identical to Slack submits.
    core_submit.dispatch_and_notify(_bot_client(), prep, outcome,
                                    dm_requester=False)

    row = db.fetch_one(
        "SELECT id, status, created_at FROM requests WHERE id = %s",
        (outcome.row["id"],))
    resp = {
        "id": str(row["id"]),
        "status": mapping.status_to_web(row["status"]),
        "classification": mapping.classification_of(
            prep.query, engine=t.engine,
            tier=getattr(prep, "required_mode", None)),
        "pii": mapping.pii_preview(prep.query),
        "decision": "auto_approve" if outcome.auto_approved else "needs_approval",
        "createdAt": mapping.iso(row["created_at"]),
    }
    if not outcome.auto_approved:
        resp["approval"] = {"channel": "DBA admins (Slack)",
                            "slackMessageTs": None}
        # aa_warn only matters when the request actually fell back to
        # approval; a fingerprint auto-approve can set it while still
        # dispatching, and showing "needs admin approval" then is wrong.
        if outcome.aa_warn:
            resp["note"] = outcome.aa_warn.replace(":warning: ", "")
    return resp


# ---- POST /feedback (bug report / idea from the web) -------------------------

class FeedbackIn(BaseModel):
    type: str = "idea"                                    # "bug" | "idea"
    subject: str = Field(min_length=1, max_length=200)
    details: str = Field(min_length=1, max_length=5000)
    severity: str | None = None                           # low|med|high (bug only)
    view: str | None = None                               # "dev" | "admin" (context)


@router.post("/feedback", status_code=201)
def submit_feedback(body: FeedbackIn, request: Request,
                    claims: dict = Depends(deps.current_user)):
    """A developer's bug report / idea from the web. Recorded to the audit log
    and DM'd to the active admins so it actually reaches the team (the modal
    tells the user it was 'sent to the QueryHub team')."""
    deps.require_whitelisted(claims)
    uid = claims["sub"]
    name = claims.get("name") or uid
    kind = "bug" if body.type == "bug" else "idea"
    client_ip, user_agent = _client_ctx(request)
    details = {
        "type": kind,
        "subject": body.subject.strip()[:200],
        "details": body.details.strip()[:5000],
        "severity": (body.severity or None) if kind == "bug" else None,
        "view": body.view,
        "user_agent": user_agent,
        "client_ip": client_ip,
    }
    with db.transaction() as cur:
        audit_mod.log_in(cur, None, uid, name, "web_feedback", details)
    # Best-effort: DM the active admins so the report actually reaches someone.
    try:
        from ..slack_app import notifications
        sev = (" · severity *" + body.severity + "*") if (kind == "bug" and body.severity) else ""
        head = (f":lady_beetle: *Bug report* from <@{uid}>{sev}" if kind == "bug"
                else f":bulb: *Feedback* from <@{uid}>")
        text = (f"{head}\n*{body.subject.strip()}*\n{body.details.strip()[:1500]}\n"
                f"_via QueryHub Web ({body.view or 'dev'})_")
        for adm in admins.list_active():
            try:
                notifications.dm_requester(_bot_client(), adm["slack_user_id"], text)
            except Exception:
                log.exception("feedback DM to admin %s failed", adm.get("slack_user_id"))
    except Exception:
        log.exception("feedback admin notify failed")
    return {"ok": True}


# ---- Notifications (developer bell) ------------------------------------------
#
# The feed is DERIVED on read — approval decisions on the user's own requests,
# scheduled runs that completed, endpoint-request decisions, and fleet
# kill-switch flips. Nothing is stored per notification; only the READ state
# persists (web_notification_reads) so the unread badge follows the user
# across devices. Ids are deterministic (q<id>-dec, q<id>-sched, er<id>,
# kill<audit_id>) so read-marks survive re-derivation.

def _derive_notifications(uid: str) -> list[dict]:
    items: list[dict] = []
    rows = db.fetch_all(
        "SELECT r.id, r.status, r.decided_by_name, r.decided_by_slack_id, "
        "       r.decided_at, r.decision_reason, "
        "       r.row_count, r.database_name, r.scheduled_for, r.completed_at, "
        "       s.alias "
        "FROM requests r LEFT JOIN target_servers s ON s.id = r.target_server_id "
        "WHERE r.requester_slack_id = %s AND r.status <> 'draft' "
        "  AND r.created_at > now() - interval '30 days' "
        "ORDER BY r.id DESC LIMIT 120", (uid,))
    for r in rows:
        loc = "/".join(str(b) for b in [r["alias"], r["database_name"]] if b) or "a target"
        if (r["status"] in ("rejected", "changes_requested")) and r["decided_at"]:
            title = "Changes requested" if r["status"] == "changes_requested" else "Query rejected"
            why = (" — “" + str(r["decision_reason"])[:160] + "”") if r["decision_reason"] else ""
            items.append({"id": f"q{r['id']}-dec", "kind": "rejected", "title": title,
                          "body": f"{r['decided_by_name'] or 'An admin'} declined your query on {loc}{why}.",
                          "createdAt": mapping.iso(r["decided_at"])})
        elif (r["decided_by_name"] and r["decided_at"]
              and r["decided_by_slack_id"] != uid):
            # "Ahmet approved your query" is not news to Ahmet. A super-admin
            # approves their own submissions by definition, so every self-test
            # produced a notification about a decision the reader had just
            # made, on a screen they were already looking at. The scheduled-run
            # item below still fires: that one is about a result arriving while
            # nobody is watching, which is the case the bell exists for.
            auto = str(r["decided_by_name"]).lower().startswith(("auto", "AUTO".lower()))
            if auto:
                body = f"Your query on {loc} ran under an auto-approve grant"
                title = "Query auto-approved"
            else:
                body = f"{r['decided_by_name']} approved your query on {loc}"
                title = "Query approved"
            if r["status"] == "completed" and r["row_count"] is not None:
                body += f" — {int(r['row_count']):,} rows"
            items.append({"id": f"q{r['id']}-dec", "kind": "approved", "title": title,
                          "body": body + ".", "createdAt": mapping.iso(r["decided_at"])})
        if r["scheduled_for"] and r["completed_at"]:
            items.append({"id": f"q{r['id']}-sched", "kind": "scheduled", "title": "Scheduled query ran",
                          "body": f"Your scheduled query on {loc} finished — {int(r['row_count'] or 0):,} rows.",
                          "createdAt": mapping.iso(r["completed_at"])})
    # An admin's decisions only. A withdrawn request has a `decided_at` too
    # (the time of the withdrawal), and the line below would call it
    # "declined" to the person who withdrew it.
    for r in db.fetch_all(
            "SELECT e.id, e.status, e.decided_at, e.database_name, s.alias "
            "FROM access_requests e LEFT JOIN target_servers s ON s.id = e.target_server_id "
            "WHERE e.requester_slack_id = %s AND e.decided_at IS NOT NULL "
            "  AND e.status IN ('approved', 'rejected') "
            "  AND e.decided_at > now() - interval '30 days' "
            "ORDER BY e.id DESC LIMIT 20", (uid,)):
        loc = "/".join(str(b) for b in [r["alias"], r["database_name"]] if b) or "a target"
        granted = r["status"] == "approved"
        items.append({"id": f"er{r['id']}", "kind": "endpoint",
                      "title": "Endpoint provisioned" if granted else "Access request declined",
                      "body": (f"An admin granted your access request for {loc}." if granted
                               else f"An admin declined your access request for {loc}."),
                      "createdAt": mapping.iso(r["decided_at"])})
    for r in db.fetch_all(
            "SELECT id, actor_name, details, created_at FROM audit_log "
            "WHERE action = 'kill_switch_set' "
            "  AND created_at > now() - interval '30 days' "
            "ORDER BY id DESC LIMIT 6"):
        d = r["details"] if isinstance(r["details"], dict) else {}
        on = bool(d.get("enabled"))
        who = r["actor_name"] or "An admin"
        items.append({"id": f"kill{r['id']}", "kind": "kill",
                      "title": "Execution paused" if on else "Execution resumed",
                      "body": (f"{who} engaged the fleet-wide kill switch." if on
                               else f"{who} lifted the fleet-wide kill switch."),
                      "createdAt": mapping.iso(r["created_at"])})
    items.sort(key=lambda x: x["createdAt"] or "", reverse=True)
    return items[:50]


@router.get("/notifications")
def notifications_feed(claims: dict = Depends(deps.current_user)):
    """Developer notification feed, newest first, with per-item read state."""
    deps.require_whitelisted(claims)
    uid = claims["sub"]
    items = _derive_notifications(uid)
    if items:
        read = {r["notif_id"] for r in db.fetch_all(
            "SELECT notif_id FROM web_notification_reads "
            "WHERE slack_user_id = %s AND notif_id = ANY(%s)",
            (uid, [i["id"] for i in items]))}
        for i in items:
            i["read"] = i["id"] in read
    return {"notifications": items}


class NotifReadIn(BaseModel):
    ids: list[str] | None = None
    all: bool = False


@router.post("/notifications/read")
def notifications_read(body: NotifReadIn, claims: dict = Depends(deps.current_user)):
    """Mark notifications read ({ids:[...]} or {all:true}). Idempotent."""
    deps.require_whitelisted(claims)
    uid = claims["sub"]
    ids = [str(i)[:64] for i in (body.ids or [])][:200]
    if body.all:
        ids = [i["id"] for i in _derive_notifications(uid)]
    if ids:
        with db.transaction() as cur:
            cur.executemany(
                "INSERT INTO web_notification_reads (slack_user_id, notif_id) "
                "VALUES (%s, %s) ON CONFLICT DO NOTHING",
                [(uid, nid) for nid in ids])
    return {"ok": True, "read": len(ids)}


# ---- POST /queries/batch (one bundle = one approval round) -------------------
#
# Submit several queries as ONE bundle: a single Slack approval round for the
# whole set (mirrors `/sql batch`). Each item still validates, auto-approves,
# and executes on its own. Reuses the exact same core_submit validation +
# bundles + auto_approve + executor machinery as the bot — no parallel path.

@router.post("/queries/batch", status_code=201)
def submit_batch(body: BatchIn, request: Request,
                 claims: dict = Depends(deps.current_user)):
    deps.require_whitelisted(claims)
    deps.block_if_password_change_required(claims)
    from .. import auto_approve, bundles, executor, jr_dba, teams
    uid = claims["sub"]
    name = claims.get("name") or uid
    client_ip, user_agent = _client_ctx(request)
    fleet = body.fleet
    if fleet:
        # Admin only. An approver-only person and a requester are refused.
        if not admins.is_admin(uid):
            raise deps._error(403, "fleet_not_allowed",
                              "Refused: only an admin can start a fleet run.")
        if body.onFailure not in (None, "continue", "stop"):
            raise deps._error(422, "validation",
                              "onFailure must be continue or stop.")
        if len({it.sql.strip() for it in body.items}) > 1:
            raise deps._error(422, "validation",
                              "A fleet run uses one SQL text for every item.")
        pairs = [(it.connectionId, it.databaseId) for it in body.items]
        if len(set(pairs)) != len(pairs):
            raise deps._error(422, "validation",
                              "A fleet run lists each connection and database once.")
    if not bundles.is_enabled():
        raise deps._error(409, "conflict",
                          "Refused: batch submission is disabled. "
                          "Submit each query on its own.")
    cap = bundles.fleet_max_targets() if fleet else bundles.max_items()
    if len(body.items) > cap:
        raise deps._error(422, "validation",
                          f"A fleet run can hold at most {cap} items." if fleet
                          else f"A batch can hold at most {bundles.max_items()} items.")

    sched_date = sched_time = None
    if body.schedule is not None:
        try:
            sched_date, sched_time = _schedule_parts(claims, body.schedule.runAt)
        except ValueError:
            raise deps._error(422, "validation", "Invalid schedule.runAt.")

    # Validate every item up front (all-or-nothing) with the SAME pipeline as a
    # single submit; the 404-for-everything enumeration guard mirrors POST /queries.
    preps: list[core_submit.Prepared] = []
    fleet_failures: list[str] = []
    for idx, it in enumerate(body.items, start=1):
        t = _target_by_alias(it.connectionId)
        grant = teams.effective_grant_for_user(uid, t.id) if t is not None else None
        if t is None or grant is None or (not t.enabled and not admins.is_admin(uid)):
            if fleet:
                # Name every missing pair, not only the first.
                fleet_failures.append(
                    f"{_fleet_pair(it)}: unknown connection or no grant")
                continue
            raise deps._error(404, "not_found",
                              f"Unknown connection '{it.connectionId}' (item {idx}).")
        prep = core_submit.validate_submission(
            uid, name, target_server_id=t.id, database_name=it.databaseId,
            query=it.sql, justification=body.justification, wants_result=True,
            result_format="csv", schedule_date=sched_date, schedule_time=sched_time,
            origin=_origin_for(claims), client_ip=client_ip, user_agent=user_agent,
            confirmed=body.confirmed,
            default_schema=None if fleet else it.defaultSchema)
        if isinstance(prep, core_submit.Rejection):
            _record_refusal(claims, "web-batch", t.id, it.databaseId, it.sql, prep)
            if fleet:
                fleet_failures.append(
                    f"{_fleet_pair(it, t.alias)}: " + prep.message.replace("*", ""))
                continue
            status, code = _REJECTION_HTTP.get(prep.reason or prep.field, (422, "validation"))
            # Same envelope the single-query path returns, so the client's one
            # 409 decision (`qhConfirmReasons`) covers both. Each reason names
            # its item — the modal renders them in the order received and does
            # not renumber, so the numbering has to come from here.
            raise deps._error(
                status, code, f"Item {idx}: " + prep.message.replace("*", ""),
                reasons=[f"Item {idx}: " + r.replace("*", "")
                         for r in prep.reasons])
        preps.append(prep)
    if fleet_failures:
        raise _fleet_refusal(fleet_failures)

    # AUTH.md §5 — live employment check if any item is RW/DDL.
    if (any(p.required_mode in ("rw", "ddl") for p in preps)
            and deps.employment_checked(claims)):
        _employment_gate(uid, "RW/DDL batch")

    sched_for = preps[0].sched_for
    # Phase-23 policy: a super-admin's own submissions auto-approve (all tiers).
    # A fleet run never auto-approves, RO included: one approval for the run.
    super_auto = False if fleet else admins.is_super_admin(uid)
    # Per-item auto-approve — cover NOW and (if scheduled) at run time, asked
    # as create_request asks it (auto_approve.decision): on an Athena archive,
    # a read by an admin, the owning team's lead or a waiver holder.
    aa_grants: list[dict | None] = []
    for p in preps:
        if fleet:
            aa_grants.append(None)
            continue
        g = auto_approve.decision(uid, p.required_mode, p.target, p.database)
        if g is not None and sched_for is not None and auto_approve.decision(
                uid, p.required_mode, p.target, p.database, at_time=sched_for) is None:
            g = None
        aa_grants.append(g)

    on_failure = None
    if fleet:
        on_failure = body.onFailure or (
            "continue" if all(p.required_mode == "ro" for p in preps) else "stop")

    items = [bundles.BundleItem(
        target_server_id=p.target.id, target_alias=p.target.alias,
        database_name=p.database, query=p.query, wants_result=p.wants_result,
        result_format=p.result_format, explain_plan=p.explain_plan,
        risk_summary=p.risk_summary, default_schema=p.default_schema,
        engine=p.target.engine, required_tier=p.required_mode) for p in preps]

    with db.transaction() as cur:
        # One quota check for the whole batch, under the per-user advisory lock
        # the single submit takes. Each item above saw the same open count, so
        # only this check counts the items together.
        quota_error = bundles.check_open_quota(cur, uid, len(items))
        if quota_error is not None:
            raise deps._error(409, "conflict", quota_error)
        # The origin is stamped on the bundle so its items carry it — the executor's
        # result-routing gate then honors "answer on the channel it came
        # from" for batch results too, instead of leaking the CSV
        # to Slack under the slack-origin default.
        result = bundles.insert_bundle_with_items(
            cur, requester_slack_id=uid, requester_name=name,
            justification=body.justification, scheduled_for=sched_for,
            items=items, origin=_origin_for(claims),
            result_to_slack=_result_to_slack(claims, body.resultToSlack),
            kind="fleet" if fleet else "batch", on_failure=on_failure)
        for p, row, grant in zip(preps, result["item_rows"], aa_grants):
            auto = grant is not None or super_auto
            details = {
                "bundle_id": result["bundle_id"], "position": row.get("position"),
                "target_alias": p.target.alias, "database": p.database,
                "wants_result": p.wants_result, "auto_approved": auto,
                "origin": "web"}
            if client_ip:
                details["client_ip"] = client_ip
            if user_agent:
                details["user_agent"] = user_agent
            audit_mod.log_in(cur, row["id"], uid, name, "submitted", details)
            if not auto:
                continue
            new_status = "scheduled" if sched_for is not None else "approved"
            if grant is not None:
                decided_by = auto_approve.AUTO_DECIDED_BY
                decided_name = auto_approve.decided_by_name_for(grant)
                approve_action, approve_actor = "auto_approved", None
                approve_details = auto_approve.audit_details(grant)
            else:   # super-admin full access: QueryHub approves under their authority
                decided_by = auto_approve.AUTO_DECIDED_BY
                decided_name = auto_approve.decided_by_name_for_super(name, uid)
                approve_action, approve_actor = "auto_approved_super", None
                approve_details = {"reason": "super-admin full access", "authority": uid,
                                   "tier": p.required_mode}
            cur.execute(
                "UPDATE requests SET status = %s, decided_by_slack_id = %s, "
                " decided_by_name = %s, decision_reason = %s, decided_at = NOW(), "
                " jr_basis = %s "
                "WHERE id = %s "
                "RETURNING id, requester_slack_id, requester_name, target_server_id, "
                "          database_name, query, wants_result, justification, status, "
                "          scheduled_for, decided_by_slack_id, decided_by_name, "
                "          bundle_id, position, jr_basis",
                (new_status, decided_by, decided_name, decided_name,
                 jr_dba.stored_basis(grant), row["id"]))
            fresh = cur.fetchone()
            if fresh is not None:
                for k, v in fresh.items():
                    row[k] = v
            audit_mod.log_in(cur, row["id"], decided_by, approve_actor,
                             approve_action, approve_details)

    bundle_id = result["bundle_id"]
    client = _bot_client()
    auto_rows = [row for row, g in zip(result["item_rows"], aa_grants) if (g is not None or super_auto)]
    pending = [row for row, g in zip(result["item_rows"], aa_grants) if (g is None and not super_auto)]
    # Auto-approved, non-scheduled items run now; scheduled ones are picked up
    # by the existing scheduler thread. Best-effort per item.
    if sched_for is None:
        for row in auto_rows:
            try:
                executor.submit(row, client)
            except Exception:
                log.exception("batch executor.submit failed for request %s", row["id"])
    # Pending (non-auto) items get ONE bundle DM to the admins.
    if pending and admins.list_active():
        try:
            from ..slack_app import notifications
            notifications.notify_admins_bundle(client, bundle_id)
        except Exception:
            log.exception("notify_admins_bundle failed for bundle %s", bundle_id)

    resp: dict[str, object] = {
        "bundleId": str(bundle_id),
        "items": [{"queryId": str(r["id"]),
                   "status": mapping.status_to_web(r["status"])}
                  for r in result["item_rows"]],
    }
    if fleet:
        resp["fleet"] = True
        resp["onFailure"] = on_failure
    return resp


# ---- POST /explain (read-only plan preview) ---------------------------------
#
# A NON-executing EXPLAIN (FORMAT JSON) for a single read-only statement,
# reusing the exact pre_flight machinery the Slack submit path uses (RO
# creds, SET TRANSACTION READ ONLY, pinned search_path, 2s statement
# timeout). No request row is created and nothing runs. Write/DDL are
# refused — their impact is shown as an estimate at submit time instead.

class ExplainIn(BaseModel):
    connectionId: str
    databaseId: str | None = None
    sql: str = Field(min_length=1, max_length=200_000)
    # Read only by POST /explain/with-schema. POST /explain ignores it, as it
    # always did, so an old client keeps its old plan.
    defaultSchema: str | None = Field(default=None, max_length=63)


class ClassifyIn(BaseModel):
    connectionId: str
    databaseId: str | None = None
    sql: str = Field(min_length=1, max_length=200_000)
    # The tab asks for unmasked data. For a Jr DBA and for an admin with a DDL
    # ceiling that can wait for a super-admin, also on a read.
    unmasked: bool = False


@router.post("/classify")
def classify_query(body: ClassifyIn, claims: dict = Depends(deps.current_user)):
    """Authoritative tier verdict for the editor.

    The browser has its own keyword classifier so the tier chip isn't blank
    while you type, but it is a hint and it drifts: it does not know this
    target's engine, the user's grant, or the auto-approve windows. Rendering
    that hint as fact meant the UI could show a green "Run" for a statement the
    server classifies DDL, and — worse — could *block* submission of a legal
    read whose string literal contained a semicolon.

    So the client asks here after typing settles, and renders THIS answer:
    the same query_safety.analyze() the submit path uses, the same grant
    resolution, and the same auto-approve lookup. Read-only: nothing is
    written, nothing is submitted.
    """
    deps.require_whitelisted(claims)
    uid = claims["sub"]

    from .. import teams
    t = _target_by_alias(body.connectionId)
    grant = teams.effective_grant_for_user(uid, t.id) if t is not None else None
    # Same 404-for-everything enumeration guard as POST /queries and /explain.
    if t is None or grant is None or (not t.enabled and not admins.is_admin(uid)):
        raise deps._error(404, "not_found",
                          f"Unknown connection '{body.connectionId}'.")

    database = body.databaseId or t.default_database
    allowed = grant["allowed_databases"]
    if allowed is not None and database not in allowed:
        raise deps._error(404, "not_found",
                          f"Unknown database '{database}'.")

    sql = body.sql.strip()
    # Same `unrestricted` the submit path and the executor compute, from the
    # same source. Without it this endpoint answered a different question than
    # the one submit would answer: a super-admin's procedural block came back
    # `blocked`, and because willAutoApprove below requires `not blocked`, the
    # button also flipped from "Run" to "Submit for approval" for a statement
    # submit would have run outright.
    unrestricted = admins.is_super_admin(uid)
    # The editor sends every run of a super-admin with the key of its tab, so
    # the answer here is the one for a run in that session (tab_session.py).
    from .. import emergency, jr_dba
    jr = not unrestricted and jr_dba.is_jr(uid)
    if jr:
        safety, _ = jr_dba.analyze(sql, engine=t.engine, free=jr_dba.is_free(t))
        if not safety.blocked and jr_dba.touches_login(sql, jr_dba.login_names(t.id)):
            safety.blockers.append(jr_dba.LOGIN_MESSAGE)    # as submit does
    else:
        safety = query_safety.analyze(sql, engine=t.engine,
                                      unrestricted=unrestricted,
                                      session=unrestricted)
    required = safety.main_tier or "ro"

    # Does the user's grant on THIS database reach the required tier? This is
    # the check that made the client's guess dangerous in both directions.
    current_mode = teams.effective_mode_for_database(uid, t.id, database)
    rank = {"ro": 1, "rw": 2, "ddl": 3}
    exceeds = rank.get(required, 3) > rank.get(current_mode or "", 0)

    will_auto = False
    note = None
    if not safety.blocked and not exceeds:
        if unrestricted:
            will_auto = True
        else:
            # The question create_request decides with (auto_approve.decision):
            # on an Athena archive, a read by an admin, the owning team's lead
            # or a waiver holder.
            from .. import auto_approve
            will_auto = auto_approve.decision(uid, required, t, database) is not None
            if jr and not will_auto:
                will_auto, note = emergency.preview(
                    uid, sql, tier=required, sso=deps.signed_in_with_sso(claims),
                    origin=_origin_for(claims), target=t, database=database)
            if will_auto and body.unmasked:
                from .. import capped_admin
                will_auto = not core_submit.unmask_waits(
                    uid, t, jr=jr, capped=not jr and capped_admin.is_capped(uid))

    return {
        "tier": required.upper(),
        "database": database,
        "statements": len(safety.statements or []),
        "blocked": bool(safety.blocked),
        "blockers": list(safety.blockers or []),
        "warnings": list(safety.warnings or []),
        "destructive": bool(safety.is_destructive),
        # Except super-admins, nobody is shown more than RO on an Athena
        # archive (engines.shown_tier); `tierExceedsGrant` above is decided on
        # the real tier, and a write there is blocked for everyone anyway.
        "grantedTier": (engines.shown_tier(t.engine, current_mode, unrestricted)
                        or "").upper() or None,
        "tierExceedsGrant": exceeds,
        "willAutoApprove": will_auto,
        # Why an open emergency session does not cover this text, or null.
        "note": note,
        # A server where a Jr DBA needs no approval.
        "freeServer": bool(jr and jr_dba.is_free(t)),
        # Whether the submit path will demand a justification, answered exactly
        # as core_submit answers it — this endpoint exists so the editor never
        # has to guess, and it was guessing wrong in two directions: it said
        # DDL-only when the server requires one for RW as well, and it ignored
        # `will_auto` two lines above even though an auto-approved request has no
        # approver to read the text. A field built against the old value would
        # have appeared for the wrong statements and demanded prose nobody reads.
        #
        # Two answers because scheduling changes it. A scheduled request is never
        # exempt: its grant may expire before the run time, in which case
        # core_submit falls back to normal approval and the reason is needed
        # after all. The client knows whether the user has picked a schedule and
        # this endpoint does not, so it reports both and the UI picks.
        "requiresJustification":
            core_submit.needs_justification(required, will_auto),
        # Named for the question it answers: will a human read this? Design read
        # the old key correctly — with auto-approval off, the answer coincides
        # with "an approver will see it" — but the NAME said `scheduled`, and a
        # bundle is the other case that always meets an approver. A field whose
        # name and meaning coincide only by accident is one rename away from a
        # silent bug, so the meaning gets the name.
        "requiresJustificationWhenReviewed":
            core_submit.needs_justification(required, False),
        # Deprecated alias, one release, so a client mid-round does not break.
        "requiresJustificationWhenScheduled":
            core_submit.needs_justification(required, False),
    }


# The Plan view gets at most this many plan nodes. A plan of a query over many
# partitions can have thousands of nodes. The cap keeps the response small.
EXPLAIN_MAX_NODES = 300


def _plan_num(value: Any) -> float | None:
    """A plan number as a float, or None when the plan has no usable value."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _plan_children(node: dict) -> list[dict]:
    plans = node.get("Plans")
    if not isinstance(plans, list):
        return []
    return [child for child in plans if isinstance(child, dict)]


def _explain_nodes(root: dict,
                   limit: int = EXPLAIN_MAX_NODES) -> tuple[list[dict], bool]:
    """Flatten an EXPLAIN plan tree into the node list of the web Plan view.

    The list is in pre-order. Each node keeps the list fields {d, op, detail,
    warn} and adds the fields of the graphic plan: id, parent, startupCost,
    totalCost, planRows, planWidth, relation, index, joinType and costPct.
    costPct is the node's own cost as a percent of the root total cost. The
    own cost is the total cost minus the total cost of the children, never
    below 0. Returns the nodes and True when the limit cut the list."""
    seq_threshold = cfg.get_int("risk_seq_scan_rows", 100000)
    root_total = _plan_num(root.get("Total Cost")) or 0.0
    out: list[dict] = []
    # A stack, not recursion: a deep plan cannot hit the recursion limit.
    stack: list[tuple[dict, int, int | None]] = [(root, 0, None)]
    while stack and len(out) < limit:
        node, depth, parent = stack.pop()
        op = node.get("Node Type", "?")
        rows = int(node.get("Plan Rows") or 0)
        rel, idx = node.get("Relation Name"), node.get("Index Name")
        bits: list[str] = []
        if idx:
            bits.append(f"using {idx}")
        if rel:
            bits.append(f"on {rel}")
        bits.append(f"rows={rows:,}")
        total = _plan_num(node.get("Total Cost"))
        if total is not None:
            bits.append(f"cost={total:.0f}")
        children = _plan_children(node)
        own = max(0.0, (total or 0.0)
                  - sum(_plan_num(c.get("Total Cost")) or 0.0 for c in children))
        pct = min(100.0, own * 100.0 / root_total) if root_total > 0 else 0.0
        startup = _plan_num(node.get("Startup Cost"))
        width = _plan_num(node.get("Plan Width"))
        node_id = len(out)
        out.append({
            "d": depth, "op": op, "detail": " · ".join(bits),
            "warn": op == "Seq Scan" and rows >= seq_threshold,
            "id": node_id,
            "parent": parent,
            "startupCost": round(startup, 2) if startup is not None else None,
            "totalCost": round(total, 2) if total is not None else None,
            "planRows": rows,
            "planWidth": int(width) if width is not None else None,
            "relation": rel or None,
            "index": idx or None,
            "joinType": node.get("Join Type") or None,
            "costPct": round(pct, 1),
        })
        for child in reversed(children):
            stack.append((child, depth + 1, node_id))
    return out, bool(stack)


def _explain_hints(query: str, analysis: dict) -> list[dict]:
    """Risk hints for the Plan view: plan-derived (seq scan / high cost)
    plus a few static SQL smells, in the design's {level, text} shape."""
    hints: list[dict] = []
    flags = analysis.get("flags", [])
    if "seq_scan_large" in flags and analysis.get("seq_scans"):
        rel, rows = max(analysis["seq_scans"], key=lambda x: x[1])
        hints.append({"level": "high",
                      "text": f"Seq scan on {rel} (~{pre_flight._fmt_int(rows)} rows). "
                              "The planner found no usable index."})
    if "high_cost" in flags:
        hints.append({"level": "med",
                      "text": f"The planner cost is high (size {analysis.get('cost_band', '?')})."})
    t = " ".join((query or "").lower().split())
    if "select *" in t:
        hints.append({"level": "med",
                      "text": "SELECT * returns all columns. The result may include PII."})
    if "select" in t and "limit" not in t:
        hints.append({"level": "med",
                      "text": "The query has no LIMIT. The result set may be large."})
    if "like '%" in t:
        hints.append({"level": "low",
                      "text": "A LIKE with a leading wildcard cannot use an index."})
    if not hints:
        hints.append({"level": "low", "text": "QueryHub found no obvious risks."})
    return hints


def _explain_view(plan: list | None, query: str) -> dict | None:
    """Map EXPLAIN (FORMAT JSON) to the web Plan view contract:
    {plan: {planningMs, rows, scan, nodes}, hints}. None if unparseable."""
    if not plan or not isinstance(plan, list) or not isinstance(plan[0], dict):
        return None
    root = plan[0].get("Plan")
    if not isinstance(root, dict):
        return None
    planning = plan[0].get("Planning Time")
    analysis = pre_flight.analyze_plan(plan) or {}
    nodes, truncated = _explain_nodes(root)
    root_total = _plan_num(root.get("Total Cost"))
    return {
        "plan": {
            "planningMs": round(float(planning), 2) if planning is not None else 0,
            "rows": int(root.get("Plan Rows") or 0),
            "scan": root.get("Node Type") or "Plan",
            "nodes": nodes,
            "totalCost": round(root_total, 2) if root_total is not None else None,
            # True when the plan has more than EXPLAIN_MAX_NODES nodes.
            "truncated": truncated,
        },
        "hints": _explain_hints(query, analysis),
    }


@router.post("/explain")
def explain_query(body: ExplainIn, claims: dict = Depends(deps.current_user)):
    return _explain(body, claims, None)


@router.post("/explain/with-schema")
def explain_query_with_schema(body: ExplainIn,
                              claims: dict = Depends(deps.current_user)):
    """The plan with the tab's default schema first on the search path.

    A separate route, so that a client knows the server uses the schema: an
    older server answers 404 here instead of a plan without the schema."""
    schema = core_submit.normalize_default_schema(body.defaultSchema)
    if schema is None:
        raise deps._error(422, "validation", "Enter a default schema.")
    return _explain(body, claims, schema)


def _explain(body: ExplainIn, claims: dict, default_schema: str | None):
    deps.require_whitelisted(claims)
    uid = claims["sub"]

    from .. import teams
    t = _target_by_alias(body.connectionId)
    grant = teams.effective_grant_for_user(uid, t.id) if t is not None else None
    # Same 404-for-everything enumeration guard as POST /queries: an
    # unknown, disabled-to-non-admins, or ungranted connection all look
    # identical, so a user can't probe which aliases exist.
    if t is None or grant is None or (not t.enabled and not admins.is_admin(uid)):
        raise deps._error(404, "not_found",
                          f"Unknown connection '{body.connectionId}'.")

    if default_schema is not None:
        bad = core_submit.default_schema_error(t, default_schema)
        if bad is not None:
            raise deps._error(422, "validation", bad.message)

    sql = body.sql.strip()
    safety = query_safety.analyze(sql, engine=t.engine,
                                  unrestricted=admins.is_super_admin(uid))
    if safety.blocked:
        raise deps._error(422, "validation", " ".join(safety.blockers)[:3000])

    import sqlglot
    try:
        stmts = [s for s in sqlglot.parse(sql, read="postgres") if s is not None]
    except Exception:
        stmts = [sql]
    if len(stmts) > 1:
        raise deps._error(422, "validation", "Preview one statement at a time.")
    explain_mode = query_safety.required_mode(sql, engine=t.engine)
    if explain_mode not in ("ro", "rw") or not pre_flight.is_explainable(sql):
        raise deps._error(422, "validation",
                          "Plan preview works only for one read-only or read-write "
                          "statement. It does not work for DDL.")
    database = body.databaseId or t.default_database
    allowed = grant["allowed_databases"]
    if allowed is not None and database not in allowed:
        raise deps._error(404, "not_found",
                          f"Unknown connection '{body.connectionId}'.")

    # An RW plan preview runs EXPLAIN with the RW credential (ANALYZE OFF, so
    # nothing executes) — allow it only for users whose grant covers RW ON THIS
    # DATABASE (not the target-wide max tier; see the cross-product note in teams.py): you can plan what
    # you could run.
    if explain_mode == "rw":
        db_mode = teams.effective_mode_for_database(uid, t.id, database)
        if db_mode not in ("rw", "ddl"):
            raise deps._error(403, "forbidden",
                              "Refused: a read-write plan preview needs a read-write grant.")

    ok, err, plan = pre_flight.explain(
        t.id, database, explain_mode, sql, summary=True, allow_write=True,
        tag=sql_audit_comment.prefix(origin=_origin_for(claims), principal=uid),
        default_schema=default_schema)
    if not ok:
        raise deps._error(422, "validation",
                          err or "QueryHub could not plan the query.")
    view = _explain_view(plan, sql)
    if view is None:
        raise deps._error(503, "server_error",
                          "QueryHub got no plan. The target is unreachable. Try again.")
    return view


# ---- GET /queries/:id ---------------------------------------------------------

def _usable_target(row: dict, uid: str) -> tuple[str | None, str | None]:
    """The connection and the database of a request, for a tab that opens it.

    Only a connection that the person can use now. For a target that is
    retired, gone or outside the person's grants, both are None. The tab then
    opens with no connection, as Welcome opens such a history row, and the
    editor says why and runs nothing."""
    tid = row.get("target_server_id")
    if tid is None or _conn_state_resolver(uid)(tid) != "ok":
        return None, None
    return _alias_of(tid), row.get("database_name")


def _own_request(request_id: int, uid: str) -> dict:
    row = db.fetch_one(
        "SELECT * FROM requests WHERE id = %s AND requester_slack_id = %s",
        (request_id, uid))
    if row is None:
        raise deps._error(404, "not_found", "No such query.")
    return row


def _retire_admin_cards(row: dict, claims: dict) -> None:
    """Take a withdrawn request off the admins' queue.

    The route above has always described this step -- "close the row, leave the
    audit line, and (for a pending one) take it off the admins' queue" -- and
    only did the first two. `cancellation.withdraw` is a database function with
    no Slack client, correctly, so the caller owes the messages, and this
    caller did not pay.

    What an admin saw: a card with live Approve / Reject buttons for a request
    the requester had withdrawn. Pressing one answered "already decided", which
    reads as a bug in the button rather than a request that is gone, so it gets
    pressed again -- four times, on the one that prompted this. The Slack
    withdraw path has always updated the cards; this is the same action on the
    other surface, behaving differently.

    Failures are swallowed and logged. The withdrawal is committed and
    answered; a Slack API problem must not turn a successful withdrawal into an
    error the requester has to interpret.
    """
    client = _bot_client()
    if client is None:          # vanilla profile: no Slack, nothing to retire
        return
    from ..slack_app import notifications
    who = claims.get("name") or claims.get("sub") or "The requester"
    try:
        if row.get("bundle_id"):
            notifications.update_bundle_admin_dms(client, row["bundle_id"])
        else:
            notifications.update_all_admin_messages(
                client, row,
                f":wastebasket: {who} withdrew this request. You do not need to act.")
            notifications.update_requester_card(
                client, row, status_emoji=":wastebasket:",
                status_text="Withdrawn before it ran")
    except Exception:
        log.exception("could not retire admin cards for withdrawn request %s",
                      row.get("id"))


@router.post("/queries/{request_id}/cancel")
def query_cancel(request_id: int, claims: dict = Depends(deps.current_user)):
    """Stop a query that is currently running.

    Allowed for the requester (it is their query) or any admin (it is their
    database). Anyone else gets the same 404 an unknown id would give, so this
    is not an existence oracle for other people's requests.

    The response distinguishes what actually happened, because "cancelled" and
    "we had to kill the connection" are different facts and the second one is
    worth seeing: a backend blocked writing results to a slow client ignores
    pg_cancel_backend entirely, so the escalation is not hypothetical.
    """
    deps.require_whitelisted(claims)
    uid = claims["sub"]
    row = db.fetch_one("SELECT * FROM requests WHERE id = %s", (request_id,))
    if row is None:
        raise deps._error(404, "not_found", "No such query.")
    if row["requester_slack_id"] != uid and not admins.is_admin(uid):
        raise deps._error(404, "not_found", "No such query.")
    # Two different jobs behind one button. Before execution there is no
    # backend to signal, so this is a withdrawal: close the row, leave the audit
    # line, and (for a pending one) take it off the admins' queue. Once it is
    # executing, stopping it means reaching the actual database connection.
    if row["status"] in cancellation.WITHDRAWABLE:
        if cancellation.withdraw(request_id, uid, claims.get("name")):
            _retire_admin_cards(row, claims)
            return {"id": str(request_id), "stopped": True,
                    "outcome": "withdrawn",
                    "message": "You withdrew the request before it ran."}
        # Lost the race: it started executing (or somebody else closed it)
        # between the read above and the UPDATE. Re-read and fall through.
        row = db.fetch_one("SELECT * FROM requests WHERE id = %s", (request_id,))
        if row is None or row["status"] != "executing":
            raise deps._error(409, "conflict",
                              "That request is no longer waiting. Reload the "
                              "page to see its current status.")

    elif row["status"] != "executing":
        raise deps._error(409, "conflict",
                          "That query is not running any more.")

    outcome = cancellation.cancel(request_id, uid, claims.get("name"))
    stopped = outcome in (cancellation.CancelOutcome.CANCELLED,
                          cancellation.CancelOutcome.TERMINATED)
    return {
        "id": str(request_id),
        "stopped": stopped,
        "outcome": outcome,
        "message": {
            cancellation.CancelOutcome.CANCELLED:
                "Query cancelled.",
            cancellation.CancelOutcome.TERMINATED:
                "The query did not respond to the cancel, so QueryHub closed "
                "its database connection. The query is stopped.",
            cancellation.CancelOutcome.NOT_RUNNING:
                "The query finished before the cancel reached it.",
            cancellation.CancelOutcome.SIGNALLED:
                "Stop was sent. The query stops within a few seconds, and "
                "its changes are rolled back. Reload to see the status.",
            cancellation.CancelOutcome.FAILED:
                "QueryHub could not reach the database to stop the query. "
                "Ask a DBA.",
        }[outcome],
    }


#: A script can store many statements. The Messages line names the masked
#: columns of the first few, which keeps the read of the headers small.
_MASKED_NAMES_STATEMENTS = 20


def _status_masked_columns(row: dict) -> list[str] | None:
    """NAMES of the columns that the stored result masked, for the success line
    of the Messages tab. None when they cannot be told: the request has no
    stored result (a write, or the file expired), or the run was unmasked, or
    anything fails. The success line then keeps its plain wording.

    Only the header line of each statement's table is read, never a row, so a
    masked value cannot reach the line. It asks `_masked_pii_cols`, the same
    function that gives the result its masked-column dots, so the line and the
    dots always agree."""
    if row.get("status") != "completed" or not row.get("csv_file_path"):
        return None
    try:
        if _ran_unmasked(row["id"]):
            return None
        p = Path(row["csv_file_path"])
        if not p.is_file():
            return None
        names: list[str] = []
        members = _statement_members(p)
        for i in range(1, min(len(members), _MASKED_NAMES_STATEMENTS) + 1):
            with _open_statement(p, i) as fh:
                raw_cols = next(csv.reader(fh), [])
            for n in _masked_pii_cols(row, raw_cols, _dedup_cols(raw_cols)):
                if n not in names:
                    names.append(n)
        return names
    except Exception:
        log.warning("request %s: could not read the masked columns for the "
                    "Messages line", row.get("id"), exc_info=True)
        return None


def _status_replica_name(row: dict, uid: str) -> str | None:
    """The name of the replica that an AUTOMATIC route used, for a reader who
    may see replica names. Only a super-admin is shown them anywhere
    (GET /connections), so everybody else keeps the unnamed line.

    The run record says so itself: the executor writes `run_notes.replica`
    for an automatic route and never for a chosen one (the client words a
    chosen replica from `ranOn`). A request with no such note costs no read."""
    if row.get("status") != "completed" or not row.get("executed_target_id"):
        return None
    notes = row.get("run_notes")
    if isinstance(notes, str):
        try:
            notes = json.loads(notes)
        except Exception:
            return None
    if not isinstance(notes, dict) or not isinstance(notes.get("replica"), dict):
        return None
    try:
        if not admins.is_super_admin(uid):
            return None
        return _alias_of(row["executed_target_id"]) or None
    except Exception:
        log.warning("request %s: could not name the replica", row.get("id"),
                    exc_info=True)
        return None


@router.get("/queries/{request_id}")
def query_status(request_id: int, claims: dict = Depends(deps.current_user)):
    deps.require_whitelisted(claims)
    row = _own_request(request_id, claims["sub"])
    # `details` rides along for `ranOn`, which reads where the run was sent from
    # the execution_started and execution_run_on_forced rows -- one read, not two.
    audit_rows = db.fetch_all(
        "SELECT actor_slack_id, actor_name, action, created_at, details "
        "FROM audit_log WHERE request_id = %s ORDER BY id",
        (request_id,))
    connection_id, database_id = _usable_target(row, claims["sub"])
    return {
        "id": str(row["id"]),
        # What the request was, so a link to it (?request=<id>) can open it as a
        # tab. The text is the stored one, with a password literal masked. The
        # person asking owns the request (`_own_request`).
        "sql": row["query"],
        "connectionId": connection_id,
        "databaseId": database_id,
        # Where the request came from. A link to a request from Claude names its tab.
        "origin": row.get("origin") or "slack",
        # The SQL came from the AI assistant of the editor. A mark only.
        "aiAssisted": bool(row.get("ai_assisted")),
        # The schema that unqualified names resolved to first, or null.
        "defaultSchema": row.get("default_schema") or None,
        # When it was sent. A tab that a link or a reload opened has no local
        # submit time, and the waiting card counts from this one.
        "submittedAt": mapping.iso(row.get("created_at")),
        # When the requester first read it after it ended (POST .../seen). The
        # portal keeps a request from Claude in Current session until then.
        "seenAt": mapping.iso(row.get("requester_seen_at")),
        "status": mapping.status_to_web(row["status"]),
        "awaitingDba": mapping.awaiting_dba(row["status"]),
        "classification": mapping.classification_of(
            row["query"], engine=row.get("engine") or "postgres",
            tier=row.get("required_tier")),
        "approver": mapping.approver_label(row.get("decided_by_slack_id"),
                                           row.get("decided_by_name"),
                                           people.display_name, claims["sub"]),
        "approvedAt": mapping.iso(row.get("decided_at")),
        "scheduledFor": mapping.iso(row.get("scheduled_for")),
        "runMs": mapping.run_ms(row),
        "rowCount": row.get("row_count"),
        "audit": mapping.audit_entries(audit_rows, claims["sub"]),
        "messages": mapping.status_messages(
            row, audit_rows,
            masked_columns=_status_masked_columns(row),
            replica_name=_status_replica_name(row, claims["sub"])),
        # Where it ran: {kind, name, forced, lagSeconds}, null until it has.
        "ranOn": mapping.ran_on(row, audit_rows, _alias_of),
        # When the expiry job may close it: null unless it is pending and
        # pending_expiry_enabled is on (pending_expiry.py).
        "expiresAt": mapping.iso(
            pending_expiry.expires_at(row, pending_expiry.window())),
        # withdrawn | expired | denied | changes_requested | null, from the
        # audit rows above: no second read.
        "outcome": mapping.request_outcome(
            row.get("status"), {a.get("action") for a in audit_rows}),
        # The steps that happened: sent, decided, started, finished.
        "timeline": mapping.timeline(row, audit_rows, people.display_name,
                                     claims["sub"], is_dba=admins.is_admin),
        # The database error as the driver gave it, for an admin only. It
        # can hold a row value (a unique violation's DETAIL) or a host name,
        # so everybody else keeps the scrubbed text in `messages`.
        "dbError": (row.get("db_error") or None)
        if row.get("status") == "failed" and admins.is_admin(claims["sub"])
        else None,
    }


@router.get("/bundles/{bundle_id}")
def bundle_status(bundle_id: int, claims: dict = Depends(deps.current_user)):
    """One bundle and the state of each item, for the fleet run page.

    Only the person who submitted the bundle can read it, as with GET
    /queries/{id}. Any other id gives 404, so a response never shows that a
    bundle exists. The page polls this one URL, not one URL per item: three
    reads cover the bundle, its items and their audit actions."""
    deps.require_whitelisted(claims)
    uid = claims["sub"]
    b = db.fetch_one(
        "SELECT id, kind, on_failure, justification, created_at, scheduled_for "
        "FROM request_bundles WHERE id = %s AND requester_slack_id = %s",
        (bundle_id, uid))
    if b is None:
        raise deps._error(404, "not_found", "No such bundle.")
    rows = db.fetch_all(
        "SELECT id, position, target_server_id, database_name, query, status, "
        "       row_count, executed_at, completed_at, error_message, decision_reason "
        "FROM requests WHERE bundle_id = %s AND requester_slack_id = %s "
        "ORDER BY position, id", (bundle_id, uid))
    ids = [r["id"] for r in rows]
    acts: dict[int, set[str]] = {}
    if ids:
        for a in db.fetch_all(
                "SELECT request_id, action FROM audit_log "
                "WHERE request_id = ANY(%s) AND action = ANY(%s)",
                (ids, list(mapping.OUTCOME_ACTIONS))):
            acts.setdefault(a["request_id"], set()).add(a["action"])
    aliases: dict[int, str | None] = {}
    items = []
    for r in rows:
        tid = r.get("target_server_id")
        if tid is not None and tid not in aliases:
            aliases[tid] = _alias_of(tid)
        outcome = mapping.request_outcome(r.get("status"), acts.get(r["id"], ()))
        state = mapping.bundle_item_state(r.get("status"))
        items.append({
            "queryId": str(r["id"]),
            "position": r.get("position"),
            "connectionId": aliases.get(tid) if tid is not None else None,
            "databaseId": r.get("database_name"),
            "state": state,
            "status": mapping.status_to_web(r.get("status") or ""),
            "awaitingDba": mapping.awaiting_dba(r.get("status")),
            "outcome": outcome,
            "rowCount": r.get("row_count") if state == "ok" else None,
            "runMs": mapping.run_ms(r),
            "detail": mapping.bundle_item_detail(r, outcome),
        })
    texts = {r.get("query") for r in rows}
    states = [mapping.bundle_item_state(r.get("status")) for r in rows]
    return {
        "bundleId": str(b["id"]),
        "kind": b.get("kind") or "batch",
        "onFailure": b.get("on_failure"),
        "submittedAt": mapping.iso(b.get("created_at")),
        "scheduledFor": mapping.iso(b.get("scheduled_for")),
        "justification": b.get("justification"),
        # A fleet run has one SQL text. A batch has one text per item.
        "sql": rows[0].get("query") if rows and len(texts) == 1 else None,
        "counts": mapping.bundle_counts(states),
        # No item waits or runs, so the page stops polling.
        "done": all(st in ("ok", "failed", "not_run") for st in states),
        "items": items,
    }


# ---- combined results of a bundle (2026-12-05) ------------------------------
#
# A run on several databases returns one table per database. The operator
# wants them as one table, as SSMS shows a multi-server query: the first
# columns name the server and the database. The same table downloads as one
# file in each export format, or as a ZIP with one file per database.
#
# Every byte comes from each item's stored, already PII-masked CSV, so these
# routes can never show more than the single-result downloads. Only the person
# who submitted the bundle can read it. Any other id gives 404, as with
# GET /bundles/{id}.

_BUNDLE_FORMATS = {
    # format: (file extension, media type)
    "csv": ("csv", "text/csv; charset=utf-8"),
    "csv-bom": ("csv", "text/csv; charset=utf-8"),
    "tsv": ("tsv", "text/tab-separated-values; charset=utf-8"),
    "xlsx": ("xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    "json": ("json", "application/json"),
    "md": ("md", "text/markdown; charset=utf-8"),
    "sql": ("sql", "application/sql"),
}
_FILE_PART_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _own_bundle(bundle_id: int, uid: str) -> dict:
    b = db.fetch_one(
        "SELECT id, kind FROM request_bundles "
        "WHERE id = %s AND requester_slack_id = %s", (bundle_id, uid))
    if b is None:
        raise deps._error(404, "not_found", "No such bundle.")
    return b


def _bundle_sources(bundle_id: int, claims: dict, statement: int) -> tuple[list[dict], list[dict]]:
    """The items of a bundle that have a stored table, in position order.

    Returns (sources, left_out). A source is one item with its server alias,
    database, stored file, header and row count. `left_out` names each item
    that ended well but has no table to show: a write, or a result that
    expired. A failed item is in neither list: the page lists failures."""
    rows = db.fetch_all(
        "SELECT id, position, target_server_id, database_name, status, "
        "       csv_file_path, row_count, unmasked "
        "FROM requests WHERE bundle_id = %s AND requester_slack_id = %s "
        "ORDER BY position, id", (bundle_id, claims["sub"]))
    for r in rows:
        _require_unmasked_session(r, claims)
    csv.field_size_limit(cfg.get_int("csv_size_mb_ceiling", 100) * 1024 * 1024)
    sources: list[dict] = []
    left_out: list[dict] = []
    aliases: dict[int, str | None] = {}
    for r in rows:
        if r.get("status") != "completed":
            continue
        tid = r.get("target_server_id")
        if tid is not None and tid not in aliases:
            aliases[tid] = _alias_of(tid)
        server = (aliases.get(tid) if tid is not None else None) or "-"
        database = r.get("database_name") or "-"
        base = {"queryId": str(r["id"]), "server": server, "database": database}
        path = r.get("csv_file_path")
        if not path:
            left_out.append({**base, "reason": "no_table"})
            continue
        p = Path(path)
        if not p.is_file():
            left_out.append({**base, "reason": "expired"})
            continue
        members = _statement_members(p)
        if statement > len(members):
            left_out.append({**base, "reason": "no_table"})
            continue
        with _open_statement(p, statement) as fh:
            reader = csv.reader(fh)
            header = next(reader, None)
            if header is None:
                left_out.append({**base, "reason": "no_table"})
                continue
            if len(members) == 1 and r.get("row_count") is not None:
                count = int(r["row_count"])
            else:
                count = sum(1 for _ in reader)
        sources.append({**base, "path": p, "header": _dedup_cols(header),
                        "rawHeader": header, "rows": count,
                        "single": p.suffix.lower() == ".csv"})
    return sources, left_out


def _bundle_columns(sources: list[dict]) -> tuple[list[str], list[str], int]:
    """(output header, union of result columns, databases with other columns)."""
    union = result_export.union_columns(s["header"] for s in sources)
    differ = sum(1 for s in sources if s["header"] != union)
    return _dedup_cols(["server", "database", *union]), union, differ


def _bundle_rows(sources: list[dict], union: list[str], statement: int,
                 nulls: result_export.RowNulls | None = None,
                 skip: int = 0, limit: int | None = None):
    """Yield the combined rows: server, database, then one cell per union
    column. A column that a database did not return gives None. With `nulls`,
    each row's NULL cells (None, or a real NULL from the item's sidecar) are
    put in the mask before the row is yielded."""
    width = len(union)
    out_no = 0
    for s in sources:
        if skip >= s["rows"]:
            skip -= s["rows"]
            continue
        pos = {name: i for i, name in enumerate(s["header"])}
        take = [pos.get(name) for name in union]
        mask = result_export.null_mask(s["path"]) if (s["single"] and statement == 1) else None
        with _open_statement(s["path"], statement) as fh:
            reader = csv.reader(fh)
            next(reader, None)
            for row_no, rec in enumerate(reader):
                if row_no < skip:
                    continue
                if limit is not None and out_no >= limit:
                    return
                row_nulls = mask.get(row_no, ()) if mask else ()
                cells: list[str | None] = [s["server"], s["database"]]
                null_at: set[int] = set()
                for j in range(width):
                    i = take[j]
                    if i is None or i >= len(rec) or i in row_nulls:
                        cells.append(None)
                        null_at.add(j + 2)
                    else:
                        cells.append(rec[i])
                if nulls is not None:
                    nulls.put(out_no, null_at)
                out_no += 1
                yield cells
        skip = 0


@router.get("/bundles/{bundle_id}/results")
def bundle_results(bundle_id: int, offset: int = 0, limit: int = 500, statement: int = 1,
                   claims: dict = Depends(deps.current_user)):
    """One page of the combined table of a bundle, for the "All results" view.

    `cols` starts with `server` and `database`. Each row is a dict, as in
    GET /queries/{id}/rows. A cell is null when the database did not return
    that column, or when the stored result knows it is a NULL."""
    deps.require_whitelisted(claims)
    uid = claims["sub"]
    b = _own_bundle(bundle_id, uid)
    statement = max(1, int(statement))
    offset = max(0, int(offset))
    limit = max(1, min(int(limit), 2000))
    sources, left_out = _bundle_sources(bundle_id, claims, statement)
    cols, union, differ = _bundle_columns(sources)
    rows = [dict(zip(cols, cells)) for cells in
            _bundle_rows(sources, union, statement, skip=offset, limit=limit)]
    total = sum(s["rows"] for s in sources)
    return {
        "bundleId": str(b["id"]),
        "statement": statement,
        "cols": cols,
        "rows": rows,
        "offset": offset,
        "limit": limit,
        "total": total,
        "differentColumns": differ,
        "items": [{"queryId": s["queryId"], "server": s["server"],
                   "database": s["database"], "rows": s["rows"]} for s in sources],
        "leftOut": left_out,
    }


def _bundle_file_name(server: str, database: str, ext: str, taken: set[str]) -> str:
    """`<server>__<database>.<ext>`, safe for every file system, unique in the ZIP."""
    stem = (_FILE_PART_RE.sub("_", server).strip("._") or "server") + "__" + \
        (_FILE_PART_RE.sub("_", database).strip("._") or "database")
    name, n = f"{stem}.{ext}", 2
    while name in taken:
        name, n = f"{stem}_{n}.{ext}", n + 1
    taken.add(name)
    return name


def _write_rows_xlsx(columns: list[str], rows, out_path: str) -> None:
    from openpyxl import Workbook
    from ..executor import _xlsx_cell
    wb = Workbook(write_only=True)
    ws = wb.create_sheet("Result")
    ws.append([_xlsx_cell(c) for c in columns])
    for cells in rows:
        ws.append([None if c is None else _xlsx_cell(c) for c in cells])
    wb.save(out_path)


def _bundle_stream(fmt: str, columns: list[str], rows,
                   nulls: result_export.RowNulls | _ShiftNulls):
    """The bytes of one combined or per-database file in a text format."""
    if fmt in ("csv", "csv-bom"):
        return result_export.stream_delimited(columns, rows, bom=fmt == "csv-bom")
    if fmt == "tsv":
        return result_export.stream_tsv(columns, rows)
    if fmt == "json":
        return result_export.stream_json(columns, rows, nulls=cast("Any", nulls))
    if fmt == "sql":
        return result_export.stream_sql_insert(columns, rows, nulls=cast("Any", nulls))
    return result_export.stream_markdown(
        columns, (["" if c is None else c for c in cells] for cells in rows))


def _check_bundle_cap(total: int) -> None:
    cap = max(1, cfg.get_int("result_export_max_rows", 100000))
    if total > cap:
        raise deps._error(
            413, "too_large",
            f"These results have {total:,} rows together. The limit is {cap:,}. "
            "Download one file per database as CSV instead.")


def _bundle_audit(sources: list[dict], claims: dict, bundle_id: int, fmt: str,
                  shape: str) -> None:
    for s in sources:
        audit_mod.log(int(s["queryId"]), claims["sub"], claims.get("name"),
                      "web_result_downloaded",
                      {"format": fmt, "file": s["path"].name, "bundle": bundle_id,
                       "shape": shape})


@router.get("/bundles/{bundle_id}/results.{ext}")
def bundle_results_file(bundle_id: int, ext: str,
                        fmt_q: str = Query("csv", alias="format"),
                        statement: int = 1,
                        claims: dict = Depends(deps.current_user)):
    """The combined table as one file, or one file per database in a ZIP.

    `results.<format>` gives one file: csv, tsv, xlsx, json, md or sql, and
    `results.csv?format=csv-bom` gives a CSV for Excel. `results.zip?format=`
    gives a ZIP with one file per database, named `<server>__<database>.<ext>`.
    `result_export_max_rows` caps the rows of all databases together. A ZIP of
    plain CSV files has no cap, as a single CSV download has none."""
    deps.require_whitelisted(claims)
    uid = claims["sub"]
    _own_bundle(bundle_id, uid)
    statement = max(1, int(statement))
    if ext == "zip":
        fmt = fmt_q
        shape = "zip"
    else:
        fmt = "csv-bom" if (ext == "csv" and fmt_q == "csv-bom") else ext
        shape = "combined"
    if fmt not in _BUNDLE_FORMATS:
        raise deps._error(404, "not_found", "No such format.")
    sources, _left_out = _bundle_sources(bundle_id, claims, statement)
    if not sources:
        raise deps._error(409, "conflict", "No database of this run returned a table.")
    out_ext, media = _BUNDLE_FORMATS[fmt]

    if shape == "combined":
        _check_bundle_cap(sum(s["rows"] for s in sources))
        cols, union, _differ = _bundle_columns(sources)
        _bundle_audit(sources, claims, bundle_id, fmt, shape)
        name = f"queryhub_bundle_{bundle_id}.{out_ext}"
        if fmt == "xlsx":
            fd, tmp_path = tempfile.mkstemp(prefix=f"qhb_{bundle_id}_", suffix=".xlsx")
            os.close(fd)
            try:
                _write_rows_xlsx(cols, _bundle_rows(sources, union, statement), tmp_path)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.remove(tmp_path)
                raise
            return FileResponse(tmp_path, media_type=media, filename=name,
                                background=BackgroundTask(os.remove, tmp_path))
        nulls = result_export.RowNulls()
        body = _bundle_stream(fmt, cols, _bundle_rows(sources, union, statement, nulls), nulls)
        return StreamingResponse(
            body, media_type=media,
            headers={"Content-Disposition": f'attachment; filename="{name}"'})

    # One file per database. A ZIP of CSV files has no row cap, as a single
    # CSV download has none.
    if fmt not in ("csv", "csv-bom"):
        _check_bundle_cap(sum(s["rows"] for s in sources))
    _bundle_audit(sources, claims, bundle_id, fmt, shape)
    fd, zip_path = tempfile.mkstemp(prefix=f"qhb_{bundle_id}_", suffix=".zip")
    os.close(fd)
    taken: set[str] = set()
    try:
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for s in sources:
                member = _bundle_file_name(s["server"], s["database"], out_ext, taken)
                cols = s["header"]
                union = cols
                if fmt == "xlsx":
                    fd2, x_path = tempfile.mkstemp(prefix=f"qhb_{bundle_id}_", suffix=".xlsx")
                    os.close(fd2)
                    try:
                        _write_rows_xlsx(
                            s["rawHeader"],
                            (cells[2:] for cells in _bundle_rows([s], union, statement)),
                            x_path)
                        zf.write(x_path, member)
                    finally:
                        with contextlib.suppress(OSError):
                            os.remove(x_path)
                    continue
                nulls = result_export.RowNulls()
                body = _bundle_stream(
                    fmt, s["rawHeader"] if fmt in ("csv", "csv-bom", "tsv") else cols,
                    _shift_rows(_bundle_rows([s], union, statement, nulls)), _ShiftNulls(nulls))
                with zf.open(member, "w") as out:
                    for chunk in body:
                        out.write(chunk)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(zip_path)
        raise
    return FileResponse(zip_path, media_type="application/zip",
                        filename=f"queryhub_bundle_{bundle_id}_{fmt}.zip",
                        background=BackgroundTask(os.remove, zip_path))


def _shift_rows(rows):
    """Drop the server and database cells: a per-database file does not need them."""
    for cells in rows:
        yield cells[2:]


class _ShiftNulls:
    """The NULL mask of `_shift_rows`: the same rows, two columns to the left."""

    def __init__(self, inner: result_export.RowNulls) -> None:
        self._inner = inner

    def get(self, row_no: int, default=()):
        got = self._inner.get(row_no, None)
        if not got:
            return default
        return {c - 2 for c in got}


@router.post("/queries/{request_id}/seen")
def query_seen(request_id: int, claims: dict = Depends(deps.current_user)):
    """The requester has read this request after it ended.

    The portal sends this when a tab shows an ended request. It keeps a
    request from Claude in Current session until then. The first call records
    the time and every later call returns it, so a second tab or a reload
    changes nothing. A read by Claude through the MCP door never comes here.
    """
    deps.require_whitelisted(claims)
    row = _own_request(request_id, claims["sub"])
    if row.get("status") not in mapping.ENDED_STATUSES:
        raise deps._error(409, "not_ended", "The request has not ended yet.")
    seen = row.get("requester_seen_at")
    if seen is None:
        with db.transaction() as cur:
            cur.execute(
                "UPDATE requests SET requester_seen_at = COALESCE(requester_seen_at, NOW()) "
                "WHERE id = %s RETURNING requester_seen_at", (request_id,))
            got = cur.fetchone()
        seen = got["requester_seen_at"] if got else None
    return {"seenAt": mapping.iso(seen)}


# ---- results -------------------------------------------------------------------

def _require_unmasked_session(row: dict, claims: dict) -> None:
    """The rows of an unmasked result open only in a session that the person
    opened (`deps.own_session`): with SSO or Slack, or with a password in the
    browser. In the panel they open only when the person drives the request.
    A `qh` session with a password gets a 403 for them.
    A super-admin reads them in any browser session, as before.

    `requests.unmasked` is asked first: nothing runs unmasked without it."""
    if (not row.get("unmasked") or deps.own_session(claims)
            or not _ran_unmasked(row["id"])
            or (claims.get("client") != "cli" and admins.is_super_admin(claims["sub"]))):
        return
    raise deps._error(403, "unmasked_own_session",
                      "This result has unmasked data. Open it in QueryHub in the "
                      "browser.")


def _result_file(row: dict, claims: dict) -> Path:
    _require_unmasked_session(row, claims)
    path = row.get("csv_file_path")
    if not path:
        raise deps._error(404, "not_found", "This query has no stored result.")
    p = Path(path)
    if not p.is_file():
        raise deps._error(404, "not_found",
                          "The result file expired. QueryHub keeps results "
                          "for a limited time only.")
    return p


# `_q<n>_` names statement n's table. `_q<n>s<k>_` names result set k of
# statement n: a SQL Server statement can send more than one (see
# executor._more_mssql_results).
_STMT_NO_RE = re.compile(r"_q(\d+)(?:s(\d+))?_")


def _member_place(name: str) -> tuple[int, int] | None:
    """(statement, result set) for a stored member name, or None. A plain
    `_q<n>_` member is the statement's own table: set 0."""
    m = _STMT_NO_RE.search(name)
    if not m:
        return None
    return int(m.group(1)), int(m.group(2) or 0)


def _statement_members(p: Path) -> list[str]:
    """CSV members of a stored result, in statement order.

    A single-statement request stores one plain CSV; a multi-statement one
    stores a zip of per-statement CSVs named `req_<id>_q<n>_<ts>.csv`. Sorted
    on the parsed `q<n>` rather than the name, or q10 would land between q1
    and q2 and the grid would show the wrong statement.
    """
    if p.suffix.lower() != ".zip":
        return [p.name]
    with zipfile.ZipFile(p) as zf:
        names = [n for n in zf.namelist() if n.lower().endswith(".csv")]
    def key(n: str):
        place = _member_place(n)
        return (0, *place) if place else (1, 0, 0), n
    return sorted(names, key=key)


@contextmanager
def _xlsx_as_csv(p: Path):
    """CSV text stream of the first sheet of a stored `.xlsx` result.

    Read-only mode streams the sheet. The text goes to a temp file that spills
    to disk past 8 MB, so a large result is never held fully in memory.
    """
    from openpyxl import load_workbook
    wb = load_workbook(p, read_only=True, data_only=True)
    try:
        ws = wb.worksheets[0]
        with tempfile.SpooledTemporaryFile(
                max_size=8 * 1024 * 1024, mode="w+", newline="",
                encoding="utf-8") as buf:
            w = csv.writer(buf)
            for rec in ws.iter_rows(values_only=True):
                w.writerow(["" if v is None else v for v in rec])
            buf.seek(0)
            yield buf
    finally:
        wb.close()


@contextmanager
def _open_statement(p: Path, index: int):
    """Text stream over the 1-based statement `index` of a stored result.

    Multi-statement results used to be unreadable here: the endpoints refused
    anything that was not a plain `.csv`, so a request with two SELECTs
    answered 409 and the UI — having nothing to render — sat on the Messages
    tab while the row count in the header said the query had returned data.
    """
    members = _statement_members(p)
    if not members:
        raise deps._error(409, "conflict", "This result has no table to show.")
    if index < 1 or index > len(members):
        raise deps._error(404, "not_found",
                          f"Statement {index} does not exist. This result has "
                          f"{len(members)} statement(s).")
    if p.suffix.lower() == ".xlsx":
        # An Excel result (asked for in Slack) is not UTF-8 text. Read it as
        # CSV text so the grid, paging and exports all work on it.
        with _xlsx_as_csv(p) as fh:
            yield fh
        return
    if p.suffix.lower() != ".zip":
        with p.open(newline="", encoding="utf-8") as fh:
            yield fh
        return
    with zipfile.ZipFile(p) as zf, zf.open(members[index - 1]) as raw:
        yield io.TextIOWrapper(raw, encoding="utf-8", newline="")


# ---- byte-offset sidecar for deep pages -----------------------------------------
# A deep page used to parse every row before the offset. For a plain stored
# .csv we keep a sidecar `<name>.csv.rowidx` with the byte offset of every
# 1,000th data row. A page then seeks to the nearest offset and parses from
# there. The cleanup job deletes the sidecar with its CSV.

_ROW_INDEX_EVERY = 1000
_ROW_INDEX_MIN_OFFSET = 2000
ROW_INDEX_SUFFIX = ".rowidx"


def _row_index_path(p: Path) -> Path:
    return p.with_name(p.name + ROW_INDEX_SUFFIX)


def _build_row_offsets(p: Path) -> list[int] | None:
    """Byte offsets of data rows 0, N, 2N, ... of a CSV, or None if the file
    cannot be indexed safely (the caller then scans from the start).

    The csv reader pulls whole physical lines and a record always ends at a
    line end. So the bytes pulled so far are the exact start of the next
    record, even when a quoted field holds newlines."""
    pos = 0
    offsets: list[int] = []
    try:
        with p.open("rb") as fb:
            def lines():
                nonlocal pos
                for line in fb:
                    pos += len(line)
                    yield line.decode("utf-8")
            reader = csv.reader(lines())
            rec_no = 0              # 0 is the header, data row k is rec_no k+1
            while True:
                start = pos
                try:
                    next(reader)
                except StopIteration:
                    break
                data_idx = rec_no - 1
                if data_idx >= 0 and data_idx % _ROW_INDEX_EVERY == 0:
                    offsets.append(start)
                rec_no += 1
    except (csv.Error, UnicodeDecodeError, OSError):
        return None
    return offsets


def _load_row_offsets(p: Path) -> list[int] | None:
    """Offsets from the sidecar, building it first when it is missing or
    stale. The first line holds the CSV size and mtime to detect a stale file."""
    try:
        st = p.stat()
    except OSError:
        return None
    side = _row_index_path(p)
    stamp = f"v1 {_ROW_INDEX_EVERY} {st.st_size} {st.st_mtime_ns}"
    try:
        lines = side.read_text(encoding="ascii").split("\n")
        if lines and lines[0] == stamp:
            return [int(x) for x in lines[1:] if x]
    except (OSError, ValueError):
        pass
    offsets = _build_row_offsets(p)
    if offsets is None:
        return None
    tmp = side.with_name(side.name + f".{os.getpid()}.tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as out:
            out.write(stamp + "\n" + "\n".join(str(o) for o in offsets) + "\n")
        os.replace(tmp, side)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
    return offsets


def _page_from_index(p: Path, offset: int, limit: int):
    """(cols, rows) for a page of a plain CSV via the sidecar, or None when
    the index is not usable. Same shape as the full scan."""
    offsets = _load_row_offsets(p)
    slot = offset // _ROW_INDEX_EVERY
    if not offsets or slot >= len(offsets):
        return None     # offset is past the end: let the full scan answer
    try:
        with p.open("rb") as fb:
            head = io.TextIOWrapper(fb, encoding="utf-8", newline="")
            cols = _dedup_cols(next(csv.reader(head), []))
            head.detach()
            fb.seek(offsets[slot])
            body = io.TextIOWrapper(fb, encoding="utf-8", newline="")
            reader = csv.reader(body)
            skip = offset - slot * _ROW_INDEX_EVERY
            out: list[dict] = []
            for i, rec in enumerate(reader):
                if i < skip:
                    continue
                if len(out) >= limit:
                    break
                out.append(dict(zip(cols, rec)))
            body.detach()
    except (csv.Error, UnicodeDecodeError, OSError):
        return None
    return cols, out


def _dedup_cols(cols: list[str]) -> list[str]:
    """Make column names unique so a result with two same-named columns
    (e.g. `SELECT a.id, b.id FROM a JOIN b`) doesn't collapse to one key when
    each row is built as a dict (the second `id` silently overwrote
    the first). Duplicates get a ` (2)`, ` (3)`, … suffix in first-seen order.
    The CSV / XLSX downloads keep the raw header untouched — this only affects
    the JSON dict shape the grid consumes."""
    seen: dict[str, int] = {}
    out: list[str] = []
    for c in cols:
        seen[c] = seen.get(c, 0) + 1
        out.append(c if seen[c] == 1 else f"{c} ({seen[c]})")
    return out


def _masked_pii_cols(row: dict, cols: list[str],
                     labels: list[str] | None = None) -> list[str]:
    """Which catalog columns were masked in the delivered result — the
    header dot hint. Uses the EXACT resolver the executor used
    (pii.exemption_decision), so db-wide / table-only exemptions and the
    skip_all case are honored instead of re-implemented (the old version
    mis-passed all exemption rows to _column_skips and ignored those
    cases). This mirrors executor.py's own masking decision. (Cells
    masked purely by content detectors in free-text columns are already
    redacted in the file; they just don't earn a column-header dot.)

    Matching runs on the RAW column names (`cols`) so the catalog resolves
    against real names; the returned names use `labels` (the deduped names
    the grid actually keys on) so a duplicate-named PII column still lines up.
    """
    labels = labels if labels is not None else cols
    if not pii.is_enabled():
        return []
    try:
        skip_all, pii_skip = pii.exemption_decision(
            row["target_server_id"], row["database_name"], row["query"], cols,
            principal_id=row["requester_slack_id"])
        pii_ns = pii.exemption_namescan(
            row["target_server_id"], row["database_name"], row["query"], cols,
            principal_id=row["requester_slack_id"])
    except Exception:
        log.exception("piiCols exemption check failed for request %s; "
                      "keeping dots on (fail-closed)", row["id"])
        skip_all, pii_skip, pii_ns = False, set(), set()
    if skip_all:
        return []
    # Soft (keep_value_scan) columns lose the header dot: the column-name mask
    # is off; only individual PII cells are content-masked (no column-wide dot).
    pii_map = pii.column_pii_map(cols, row["query"])
    return [labels[i] for i in sorted(pii_map)
            if i not in pii_skip and i not in pii_ns and i < len(labels)]


def _statement_labels(row: dict, member_count: int) -> list[dict]:
    """`[{n, kind, snippet}]` for the whole run, in script order.

    Read from `requests.run_notes`, which the executor writes from the same
    split it EXECUTED, so a label can never describe a different statement
    from the one that produced the table. Older requests (before migration
    099) have no notes; those are re-split from the stored SQL, which is the
    best available answer and is marked by nothing — the shape is identical.
    """
    notes = row.get("run_notes")
    if isinstance(notes, str):
        try:
            notes = json.loads(notes)
        except Exception:
            notes = None
    stmts = (notes or {}).get("statements") if isinstance(notes, dict) else None
    if stmts:
        out = [{"n": st.get("i"), "kind": st.get("leading"),
                "snippet": st.get("snippet") or ""} for st in stmts]
        # Runs from the window where notes existed but snippets did not: the
        # labels would all be empty and the menu would read `Result N` for a
        # request that has everything else. Fill them from the stored SQL,
        # matched by POSITION against the same split, and only where the row
        # is actually missing one.
        if any(not x["snippet"] for x in out):
            for x, text in zip(out, _resplit_snippets(row.get("query") or "")):
                if not x["snippet"]:
                    x["snippet"] = text
        return out

    return _resplit_labels(row, member_count)



def _member_labels(row: dict, members: list[str]) -> list[dict]:
    """Labels for the tables of a stored result, one per table, in order.

    The switcher asks for table `n` by its place in this list. The labels name
    statements. The two agree only while every statement makes exactly one
    table, so each table is matched to its statement by the name the executor
    gave its file. `stmt` is added where the table's place and its statement's
    place differ (a statement before it made no table). `set` is added where a
    statement made more than one table.

    A member name with no statement number (an older result) keeps the old
    answer: one label per statement.
    """
    places: list[tuple[int, int]] = []
    for m in members:
        place = _member_place(m)
        if place is None:
            return _statement_labels(row, len(members))
        places.append(place)
    if not places:
        return _statement_labels(row, 0)
    top = max(st for st, _k in places)
    by_stmt = {x.get("n"): x for x in _statement_labels(row, top)}
    per_stmt: dict[int, int] = {}
    for st, _k in places:
        per_stmt[st] = per_stmt.get(st, 0) + 1
    out = []
    for pos, (st, k) in enumerate(places, start=1):
        base = by_stmt.get(st) or {}
        label = {"n": pos, "kind": base.get("kind"),
                 "snippet": base.get("snippet") or ""}
        if st != pos:
            label["stmt"] = st
        if k or per_stmt[st] > 1:
            label["set"] = k or 1
        out.append(label)
    return out


def _resplit_snippets(sql: str) -> list[str]:
    """One-line snippets for a stored query, in script order. Empty list on any
    parse trouble: a missing label is a row that says `Result N`, which is the
    state this is improving on, so it must never be the reason a result fails
    to open."""
    try:
        import sqlparse
        from .. import executor, query_safety
        return [executor._sql_snippet(str(st))
                for st in sqlparse.parse(sql)
                if query_safety._has_real_tokens(st)]
    except Exception:
        log.debug("could not re-split a stored query for snippets", exc_info=True)
        return []


def _resplit_labels(row: dict, member_count: int) -> list[dict]:
    # Fallback for a run that predates the notes column. Split with sqlparse
    # rather than query_safety.analyze: analyze STOPS at the first blocker, so
    # for a mixed-tier or multi-statement write script — exactly the scripts
    # worth labelling — it returns one statement or none.
    try:
        import sqlparse
        from .. import executor, query_safety
        out = []
        for i, st in enumerate(sqlparse.parse(row.get("query") or ""), start=1):
            if not query_safety._has_real_tokens(st):
                continue
            tok = st.token_first(skip_cm=True)
            out.append({"n": len(out) + 1,
                        "kind": tok.value.upper() if tok else None,
                        "snippet": executor._sql_snippet(str(st))})
        if out:
            return out
    except Exception:
        log.debug("could not re-split a pre-099 request for labels",
                  exc_info=True)
    return [{"n": i, "kind": None, "snippet": ""}
            for i in range(1, member_count + 1)]


@router.get("/queries/{request_id}/result")
def query_result(request_id: int, statement: int = 1,
                 claims: dict = Depends(deps.current_user)):
    deps.require_whitelisted(claims)
    row = _own_request(request_id, claims["sub"])
    if row["status"] != "completed":
        raise deps._error(409, "conflict",
                          "The result is not ready. "
                          f"Status: {mapping.status_to_web(row['status'])}.")

    if not row.get("csv_file_path"):
        # Write/DDL, or any statement that sent back no result set: report the
        # count and the tier. The client words it (`qhAffectedInfo`).
        n = row.get("row_count")
        tier = row.get("executed_tier") or row.get("required_tier") or "ro"
        return {"kind": "affected", "affected": n, "tier": str(tier).upper(),
                "message": f"{n if n is not None else '?'} row(s) affected.",
                "runMs": mapping.run_ms(row)}

    p = _result_file(row, claims)
    members = _statement_members(p)

    # A single result cell can exceed csv's default 128 KB field limit
    # (e.g. a big JSON/text column); the executor already stored it, so
    # reading must not blow up. Raise the field cap to the size ceiling.
    csv.field_size_limit(cfg.get_int("csv_size_mb_ceiling", 100) * 1024 * 1024)
    max_rows = cfg.get_int("web_result_max_rows", 1000)
    raw_cols: list[str] = []
    cols: list[str] = []
    rows: list[dict] = []
    truncated = False
    # The recorded count is the SUM across statements, so it is the stored
    # count of THIS table only for a single-statement result. Otherwise the
    # stored rows of the chosen table are counted in the same pass.
    recorded = row.get("row_count") if len(members) == 1 else None
    stored_rows = 0
    with _open_statement(p, statement) as fh:
        reader = csv.reader(fh)
        for i, rec in enumerate(reader):
            if i == 0:
                raw_cols = rec
                cols = _dedup_cols(rec)
                continue
            stored_rows += 1
            if len(rows) >= max_rows:
                truncated = True
                if recorded is not None:
                    break
                continue    # keep counting: the client pages the rest
            rows.append(dict(zip(cols, rec)))
    total = recorded if recorded is not None else stored_rows

    return {
        "kind": "table",
        "cols": cols,
        "rows": rows,
        # Real per-column SQL types, captured from the driver's cursor
        # description at execution time (migration 083). The grid's header
        # tooltip used to guess these from a column-NAME map built off the
        # schema snapshot, which dropped any name found in two tables with
        # different types — so `id`, `user_id` and `created_at` never had one.
        # NULL for requests executed before 083; the grid falls back.
        # Which statement these rows came from, and how many the request
        # produced. A multi-statement result carries one table per statement;
        # without these the client cannot tell it is looking at one of several.
        "statement": statement,
        "statementCount": len(members),
        # One label per table, on EVERY table's response. The switcher's menu
        # is open while one table is on screen and has to name the other N-1;
        # describing only the current one would cost a request per row. `n` is
        # the table's position, the number `?statement=` takes. `stmt` and
        # `set` say which statement made it when the two are not one to one
        # (see _member_labels).
        "statements": _member_labels(row, members),
        # Only meaningful for a single-statement result — the executor records
        # types for one table, and with several there is no single right answer.
        "colTypes": (row.get("result_column_types") or None)
                    if len(members) == 1 else None,
        "piiCols": _masked_pii_cols(row, raw_cols, cols),
        # Were these rows returned with masking OFF? The client used to fall
        # back to what its own tab submitted, which is wrong the moment a
        # result outlives the submit that made it — a reload, another browser,
        # a colleague opening the same request.
        #
        # Read from the AUDIT ROW the executor wrote, not from
        # `requests.unmasked`. That column is INTENT; the executor re-derives
        # the verdict from live super-admin standing at run time and can refuse
        # it. The audit row is written only when the verdict was yes, so it is
        # the one record of what actually happened to these rows.
        "unmasked": _ran_unmasked(row["id"]),
        "runMs": mapping.run_ms(row),
        "rowCount": row.get("row_count"),
        # Full row count so the grid can page the whole result via /rows,
        # not just the first page returned inline here. `row_count` is the SUM
        # across statements, so it is only the right total when there is one.
        "total": total,
        # `truncated`: this page is smaller than the stored result, or the
        # stored result was cut. `capped`: the stored result itself hit the
        # row or size cap (the executor records that in `requests.truncated`).
        "truncated": truncated or bool(row.get("truncated")),
        "capped": bool(row.get("truncated")),
    }


@router.get("/queries/{request_id}/rows")
def query_rows(request_id: int, offset: int = 0, limit: int = 100,
               statement: int = 1,
               claims: dict = Depends(deps.current_user)):
    """A page of a completed table result. Reads a window from the stored
    (already PII-masked) CSV so the grid pages large results without holding
    the whole set in memory. offset/limit are clamped; rows are dicts, the
    same shape as /result.rows."""
    deps.require_whitelisted(claims)
    row = _own_request(request_id, claims["sub"])
    if row["status"] != "completed" or not row.get("csv_file_path"):
        raise deps._error(409, "conflict", "This result has no table to page.")
    p = _result_file(row, claims)
    offset = max(0, int(offset))
    limit = max(1, min(int(limit), 2000))
    csv.field_size_limit(cfg.get_int("csv_size_mb_ceiling", 100) * 1024 * 1024)
    cols: list[str] = []
    out: list[dict] = []
    if (offset >= _ROW_INDEX_MIN_OFFSET and statement == 1
            and p.suffix.lower() == ".csv"):
        fast = _page_from_index(p, offset, limit)
        if fast is not None:
            cols, out = fast
            return {"cols": cols, "rows": out, "offset": offset,
                    "limit": limit, "statement": statement,
                    "statementCount": 1}
    with _open_statement(p, statement) as fh:
        reader = csv.reader(fh)
        for i, rec in enumerate(reader):
            if i == 0:
                cols = _dedup_cols(rec)   # keep same-named columns distinct
                continue
            if (i - 1) < offset:      # (i-1) = zero-based data-row index
                continue
            if len(out) >= limit:
                break
            out.append(dict(zip(cols, rec)))
    return {"cols": cols, "rows": out, "offset": offset, "limit": limit,
            "statement": statement, "statementCount": len(_statement_members(p))}


@router.get("/queries/{request_id}/result.csv")
def query_result_csv(request_id: int, statement: int | None = None, bom: int = 0,
                     claims: dict = Depends(deps.current_user)):
    """The stored result. `statement` picks one table out of a multi-statement
    archive, so Export beside a statement switcher downloads what is on screen.

    Without it the whole artefact is served, which for a multi-statement result
    is the zip of every table — the old behaviour, and still the right answer
    for "give me everything".

    `bom=1` puts a UTF-8 byte order mark in front of a CSV download, so that
    Excel shows Turkish letters right. It does nothing for a zip or an XLSX.
    """
    deps.require_whitelisted(claims)
    row = _own_request(request_id, claims["sub"])
    if row["status"] != "completed":
        raise deps._error(409, "conflict", "The result is not ready.")
    p = _result_file(row, claims)

    if statement is not None and p.suffix.lower() == ".zip":
        # Stream the one member as CSV. Written to a temp file rather than held
        # in memory: the cap is 100 MB and this path exists for the large ones.
        fd, tmp_path = tempfile.mkstemp(prefix=f"qhs_{request_id}_", suffix=".csv")
        os.close(fd)
        with _open_statement(p, statement) as fh, \
                open(tmp_path, "w", newline="", encoding="utf-8") as out:
            shutil.copyfileobj(fh, out)
        audit_mod.log(request_id, claims["sub"], claims.get("name"),
                      "web_result_downloaded",
                      {"file": p.name, "statement": statement,
                       **({"bom": True} if bom else {})})
        name = f"queryhub_result_{request_id}_q{statement}.csv"
        if bom:
            return _csv_with_bom(Path(tmp_path), name,
                                 BackgroundTask(os.remove, tmp_path))
        return FileResponse(
            tmp_path, media_type="text/csv", filename=name,
            background=BackgroundTask(os.remove, tmp_path))

    # A zip is a zip. It used to be served as the XLSX media type, because the
    # branch below only knew "csv or not" — the filename saved correctly, so
    # nothing broke visibly, but the header was simply wrong.
    media = {".csv": "text/csv", ".zip": "application/zip"}.get(
        p.suffix.lower(),
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    with_bom = bool(bom) and p.suffix.lower() == ".csv"
    audit_mod.log(request_id, claims["sub"], claims.get("name"),
                  "web_result_downloaded",
                  {"file": p.name, **({"bom": True} if with_bom else {})})
    if with_bom:
        return _csv_with_bom(p, f"queryhub_result_{request_id}.csv")
    return FileResponse(p, media_type=media,
                        filename=f"queryhub_result_{request_id}{p.suffix}")


_BOM = b"\xef\xbb\xbf"
_CHUNK = 1 << 16


def _csv_with_bom(path: Path, filename: str,
                  background: BackgroundTask | None = None) -> StreamingResponse:
    """Serve a CSV file with a UTF-8 byte order mark in front.

    Excel reads a CSV in the local code page unless the file starts with a BOM,
    so Turkish letters arrive broken. The BOM goes into this download only. The
    stored file stays plain, because the grid, the Slack upload and Copy as CSV
    read it, and a BOM there would stick to the first column name.
    """
    def body():
        yield _BOM
        with path.open("rb") as fh:
            while chunk := fh.read(_CHUNK):
                yield chunk
    return StreamingResponse(
        body(), media_type="text/csv; charset=utf-8", background=background,
        headers={"Content-Disposition": f'attachment; filename="{filename}"',
                 "Content-Length": str(path.stat().st_size + len(_BOM))})


# Downloads in other shapes. Each reads the stored, already PII-masked CSV, so
# a new format can never show more than the CSV does.
_EXPORTS = {
    "json": (result_export.stream_json, "application/json"),
    "md": (result_export.stream_markdown, "text/markdown; charset=utf-8"),
    "sql": (result_export.stream_sql_insert, "application/sql"),
    "tsv": (result_export.stream_tsv, "text/tab-separated-values; charset=utf-8"),
}


def _check_export_size(p: Path, index: int, cap: int) -> None:
    """Refuse an empty file or a result with more than `cap` rows, before the
    answer starts. Reads at most cap + 1 rows."""
    csv.field_size_limit(cfg.get_int("csv_size_mb_ceiling", 100) * 1024 * 1024)
    with _open_statement(p, index) as fh:
        reader = csv.reader(fh)
        if next(reader, None) is None:
            raise deps._error(409, "conflict", "This result has no table to export.")
        for n, _row in enumerate(reader, start=1):
            if n > cap:
                raise deps._error(
                    413, "too_large",
                    f"This result has more than {cap:,} rows. Download it as CSV "
                    "instead.")


def _export_body(p: Path, index: int, make):
    csv.field_size_limit(cfg.get_int("csv_size_mb_ceiling", 100) * 1024 * 1024)
    with _open_statement(p, index) as fh:
        reader = csv.reader(fh)
        header = next(reader, None)
        if header is None:
            return
        yield from make(_dedup_cols(header), reader)


def _export_response(request_id: int, statement: int | None, claims: dict,
                     fmt: str) -> StreamingResponse:
    deps.require_whitelisted(claims)
    row = _own_request(request_id, claims["sub"])
    if row["status"] != "completed":
        raise deps._error(409, "conflict", "The result is not ready.")
    p = _result_file(row, claims)
    if p.suffix.lower() == ".zip" and statement is None:
        raise deps._error(
            409, "conflict",
            "This result has several tables. Ask for one table with "
            "?statement=N.")
    if p.suffix.lower() not in (".csv", ".zip"):
        raise deps._error(409, "conflict",
                          "QueryHub cannot export this stored result in this "
                          "format. Download the file directly.")
    index = statement or 1
    _check_export_size(p, index, max(1, cfg.get_int("result_export_max_rows", 100000)))
    make, media = _EXPORTS[fmt]
    if fmt == "json" and p.suffix.lower() == ".csv":
        # One table: the executor recorded its column types, so numbers,
        # booleans and NULLs come out as JSON values (result_export.json_kind).
        types = row.get("result_column_types")
        if isinstance(types, str):
            try:
                types = json.loads(types)
            except ValueError:
                types = None
        if isinstance(types, dict) and types:
            make = functools.partial(result_export.stream_json, types=types)
    if fmt in ("json", "sql") and p.suffix.lower() == ".csv":
        # One table with a NULL sidecar: a real NULL and an empty string stay
        # apart. No sidecar (or a bad one) keeps the old output.
        nulls = result_export.null_mask(p)
        if nulls is not None:
            make = functools.partial(cast("Callable[..., Any]", make), nulls=nulls)
    audit_mod.log(request_id, claims["sub"], claims.get("name"),
                  "web_result_downloaded",
                  {"format": fmt, "file": p.name,
                   **({"statement": statement} if statement else {})})
    suffix = f"_q{statement}" if statement else ""
    return StreamingResponse(
        _export_body(p, index, make), media_type=media,
        headers={"Content-Disposition":
                 f'attachment; filename="queryhub_result_{request_id}{suffix}.{fmt}"'})


@router.get("/queries/{request_id}/result.json")
def query_result_json(request_id: int, statement: int | None = None,
                      claims: dict = Depends(deps.current_user)):
    """The stored result as JSON: the column names and one object per row."""
    return _export_response(request_id, statement, claims, "json")


@router.get("/queries/{request_id}/result.md")
def query_result_markdown(request_id: int, statement: int | None = None,
                          claims: dict = Depends(deps.current_user)):
    """The stored result as a Markdown table."""
    return _export_response(request_id, statement, claims, "md")


@router.get("/queries/{request_id}/result.sql")
def query_result_sql(request_id: int, statement: int | None = None,
                     claims: dict = Depends(deps.current_user)):
    """The stored result as INSERT statements for a placeholder table name."""
    return _export_response(request_id, statement, claims, "sql")


@router.get("/queries/{request_id}/result.tsv")
def query_result_tsv(request_id: int, statement: int | None = None,
                     claims: dict = Depends(deps.current_user)):
    """The stored result as a tab-separated file."""
    return _export_response(request_id, statement, claims, "tsv")


@router.get("/queries/{request_id}/result.xlsx")
def query_result_xlsx(request_id: int, statement: int | None = None,
                      claims: dict = Depends(deps.current_user)):
    """Full result as a real streamed XLSX. If the stored artifact is already
    xlsx, serve it; otherwise convert the stored (already PII-masked) CSV using
    openpyxl's write-only workbook so a large result doesn't balloon memory."""
    deps.require_whitelisted(claims)
    row = _own_request(request_id, claims["sub"])
    if row["status"] != "completed":
        raise deps._error(409, "conflict", "The result is not ready.")
    p = _result_file(row, claims)
    xlsx_media = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    audit_mod.log(request_id, claims["sub"], claims.get("name"),
                  "web_result_downloaded", {"format": "xlsx", "file": p.name,
                                            **({"statement": statement} if statement else {})})
    if p.suffix.lower() == ".xlsx":
        return FileResponse(p, media_type=xlsx_media,
                            filename=f"queryhub_result_{request_id}.xlsx")
    # A multi-statement result is an archive of tables. Asked for one, convert
    # that one; asked for none, there is no single workbook to build and saying
    # so is better than picking a table on the caller's behalf.
    if p.suffix.lower() == ".zip" and statement is None:
        raise deps._error(
            409, "conflict",
            "This result has several tables. Ask for one table with "
            "?statement=N. To get every table, download the archive from "
            "result.csv.")
    if p.suffix.lower() not in (".csv", ".zip"):
        raise deps._error(409, "conflict",
                          "QueryHub cannot export this stored result as Excel. "
                          "Download the file directly.")
    name = f"queryhub_result_{request_id}.xlsx"
    cached = _xlsx_cache_path(p, statement or 1)
    if _xlsx_cache_fresh(cached, p):
        return FileResponse(cached, media_type=xlsx_media, filename=name)
    try:
        # Built beside the result, then renamed into place, so two downloads
        # at once never serve a half-written file.
        fd, tmp_path = tempfile.mkstemp(dir=p.parent, prefix=f".{cached.stem}.",
                                        suffix=".xlsx")
        os.close(fd)
    except OSError:
        fd, tmp_path = tempfile.mkstemp(prefix=f"qhx_{request_id}_", suffix=".xlsx")
        os.close(fd)
        _write_xlsx(p, statement or 1, tmp_path)
        # No room beside the result: stream a temp file and delete it after.
        return FileResponse(tmp_path, media_type=xlsx_media, filename=name,
                            background=BackgroundTask(os.remove, tmp_path))
    try:
        _write_xlsx(p, statement or 1, tmp_path)
        _stamp_like(tmp_path, p)
        os.replace(tmp_path, cached)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(tmp_path)
        raise
    return FileResponse(cached, media_type=xlsx_media, filename=name)


# The conversion is kept for the result's own life. It carries the source's
# mtime, so `cleanup_old_results.py`, which reaps .xlsx files by mtime, removes
# it together with the CSV it came from, and a stale one can be told apart
# from a current one. It sits in the results directory with the CSV, under the
# same 0600 permissions (mkstemp), and holds nothing the CSV does not.
def _xlsx_cache_path(p: Path, statement: int) -> Path:
    return p.with_name(f"{p.stem}.s{int(statement)}.xlsx")


def _xlsx_cache_fresh(cached: Path, source: Path) -> bool:
    try:
        return int(cached.stat().st_mtime) == int(source.stat().st_mtime)
    except OSError:
        return False


def _stamp_like(path: str, source: Path) -> None:
    st = source.stat()
    os.utime(path, (st.st_atime, st.st_mtime))


def _write_xlsx(p: Path, statement: int, out_path: str) -> None:
    from openpyxl import Workbook
    csv.field_size_limit(cfg.get_int("csv_size_mb_ceiling", 100) * 1024 * 1024)
    wb = Workbook(write_only=True)
    ws = wb.create_sheet("Result")
    # Every cell through the export guard, the header row included. The rows
    # were guarded when the CSV was written; the header was not before
    # 2026-09-24, and a file written then is still served from here.
    from ..executor import _xlsx_cell
    with _open_statement(p, statement) as fh:
        for rec in csv.reader(fh):
            ws.append([_xlsx_cell(v) for v in rec])
    wb.save(out_path)


# ---- /scheduled (real scheduled queries, from `requests`) --------------------
#
# The genuine scheduled queries live in `requests` (status='scheduled' with a
# future scheduled_for), created by a submit carrying schedule.runAt — so the
# Scheduled panel reflects real pending runs, and cancelling one cancels the
# request so it never executes. No separate table needed.

@router.get("/scheduled")
def scheduled_list(claims: dict = Depends(deps.current_user)):
    deps.require_whitelisted(claims)
    rows = db.fetch_all(
        "SELECT id, query, target_server_id, database_name, scheduled_for, created_at, "
        "       run_on "
        "FROM requests WHERE requester_slack_id = %s AND status = 'scheduled' "
        "  AND scheduled_for > NOW() ORDER BY scheduled_for",
        (claims["sub"],))
    return {"scheduled": [mapping.scheduled_entry(r, _alias_of) for r in rows]}


@router.delete("/scheduled/{request_id}", status_code=204)
def scheduled_cancel(request_id: int, claims: dict = Depends(deps.current_user)):
    deps.require_whitelisted(claims)
    # The cancel and its audit row commit together, as in the Slack handler.
    with db.transaction() as cur:
        cur.execute(
            "UPDATE requests SET status = 'cancelled', decided_at = NOW(), "
            "  decision_reason = 'cancelled by requester (scheduled)' "
            "WHERE id = %s AND requester_slack_id = %s AND status = 'scheduled' "
            "RETURNING id", (request_id, claims["sub"]))
        row = cur.fetchone()
        if row is not None:
            audit_mod.log_in(cur, request_id, claims["sub"], claims.get("name"),
                             "cancelled", {"by": "requester", "phase": "scheduled"})
    if row is None:
        raise deps._error(404, "not_found", "No such scheduled query.")


# ---- live status stream (WebSocket) ------------------------------------------
#
# The contract's recommended upgrade over 1.5s HTTP polling. The bot writes
# request/audit changes in a SEPARATE process, so this handler detects
# changes with a short server-side DB poll and pushes deltas over one
# persistent connection — the client no longer re-issues authenticated GETs
# every 1.5s. Auth happens on the handshake (session cookie); the frontend
# falls back to HTTP polling if the socket can't open.

_WS_POLL_SEC = 1.0
_WS_MAX_TICKS = 900          # ~15 min ceiling per socket
# awaiting_dba_manual too: nothing changes until a person closes it, which can
# be days, and the socket used to sit open for its full fifteen minutes.
_WS_TERMINAL = {"failed", "rejected", "cancelled", "expired", "changes_requested",
                "awaiting_dba_manual"}


_WS_RECHECK_TICKS = 30       # re-check the session about every 30 seconds


async def _ws_session_refusal(claims: dict) -> int | None:
    """Run the shared session checks off the event loop. Returns the HTTP
    status the check refused with, or None when the session is fine."""
    try:
        await asyncio.to_thread(deps.check_session_claims, claims)
    except HTTPException as e:
        return e.status_code
    return None


async def _ws_auth(websocket: WebSocket, request_id: int) -> str | None:
    """Authenticate a stream handshake from the session cookie. Returns the
    slack id on success; closes the socket and returns None otherwise."""
    # Origin first, and it has to live here rather than in the middleware: the
    # `@app.middleware("http")` security layer only sees http scope, so a
    # WebSocket handshake bypasses the CSRF check every other route gets.
    #
    # SameSite=Lax already stops a cross-site, script-initiated handshake from
    # carrying the session cookie in a current browser, so this is
    # defence-in-depth — the same reasoning the HTTP middleware states for
    # itself. It earns its place because that cookie attribute is otherwise the
    # ONLY thing between a page on another origin and a live status stream for
    # someone else's query, and a future change to the cookie flags would remove
    # it silently.
    if not deps.origin_is_same_site(websocket):
        await websocket.close(code=4403)
        return None
    token = websocket.cookies.get(deps.SESSION_COOKIE)
    claims = sessions.verify_access(token) if token else None
    if not claims:
        await websocket.close(code=4401)
        return None
    uid = claims["sub"]
    refused = await _ws_session_refusal(claims)
    if refused is not None:
        await websocket.close(code=4401 if refused == 401 else 4403)
        return None
    ok = await asyncio.to_thread(
        lambda: admins.is_admin(uid) or requesters.is_allowed(uid))
    if not ok:
        await websocket.close(code=4403)
        return None
    owns = await asyncio.to_thread(
        db.fetch_one,
        "SELECT 1 AS x FROM requests WHERE id = %s AND requester_slack_id = %s",
        (request_id, uid))
    if owns is None:
        await websocket.close(code=4404)
        return None
    return uid


@router.websocket("/queries/{request_id}/stream")
async def query_stream(websocket: WebSocket, request_id: int):
    uid = await _ws_auth(websocket, request_id)
    if uid is None:
        return
    await websocket.accept()
    last_status: str | None = None
    last_audit_id = 0
    # Claims were verified at the handshake. Read them again for the re-check.
    ws_claims = sessions.verify_access(websocket.cookies.get(deps.SESSION_COOKIE) or "")
    try:
        for tick in range(_WS_MAX_TICKS):
            if tick and tick % _WS_RECHECK_TICKS == 0:
                if ws_claims is None or await _ws_session_refusal(ws_claims) is not None:
                    await websocket.close(code=1008)
                    return
            r = await asyncio.to_thread(
                db.fetch_one,
                "SELECT status, scheduled_for, executed_at, decided_by_slack_id, "
                "       decided_by_name FROM requests "
                "WHERE id = %s AND requester_slack_id = %s",
                (request_id, uid))
            if r is None:
                break

            web_status = mapping.status_to_web(r["status"])
            if web_status != last_status:
                last_status = web_status
                await websocket.send_json({
                    "type": "status", "id": str(request_id), "status": web_status,
                    "approver": mapping.approver_label(
                        r.get("decided_by_slack_id"), r.get("decided_by_name"),
                        people.display_name, uid),
                })

            # Read only the rows newer than the last one sent.
            arows = await asyncio.to_thread(
                db.fetch_all,
                "SELECT id, actor_slack_id, actor_name, action, created_at "
                "FROM audit_log WHERE request_id = %s AND id > %s ORDER BY id",
                (request_id, last_audit_id))
            if arows:
                last_audit_id = max(last_audit_id, *(r["id"] for r in arows))
            for e in mapping.audit_entries(arows, uid):
                await websocket.send_json({
                    "type": "audit", "id": str(request_id), "entry": e})

            # A scheduled query runs much later — don't hold the socket open.
            if (r.get("scheduled_for") and not r.get("executed_at")
                    and r["status"] in ("scheduled", "approved", "pending")
                    and r["scheduled_for"] > datetime.now(timezone.utc)):
                break
            if r["status"] == "completed":
                await websocket.send_json({
                    "type": "result_ready", "id": str(request_id)})
                break
            if r["status"] in _WS_TERMINAL:
                break

            await asyncio.sleep(_WS_POLL_SEC)
    except WebSocketDisconnect:
        return
    except Exception:
        log.exception("query_stream error for request %s", request_id)
    finally:
        try:
            await websocket.close()
        except Exception:
            pass
