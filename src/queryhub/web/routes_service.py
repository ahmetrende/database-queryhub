"""The service door: `/api/service/v1`, read and write routes.

A service (for example a Slack bot that handles access requests) reads access
here with a service key. docs/AUTH.md section 10 has the whole flow.

Rules of this router:

1. Each route uses `service_auth.require_service(scope)`. No route uses
   `deps.current_user`, so no session and no portal assertion opens a route
   here. tests/test_service_routes_gated.py proves both for each route.
2. A route reads through the same functions as the admin screen, so the two
   cannot disagree.
3. A service is not a person. Its audit actor is `svc:<name>`, and the person
   that the service acts for (`onBehalfOf`) goes in the audit details.

4. A write route (`access:write`) runs `_run`: the order of checks of the
   contract, the Idempotency-Key, the modes of `service_access_write`, one
   audit row for each refusal and the approver DM. `service_writes` holds the
   rules. The writes cover a person's grants and auto-approve rules, team
   membership, and a new person.
5. The DM route (`dm:send`) has its own small flow. A key sends only to its
   own recipients, with an hourly limit per service name. The audit row holds
   the hash of the text, not the text.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response

from .. import (
    access_grant_default,
    admins,
    audit,
    auto_approve,
    auto_approve_limits,
    db,
    db_scope,
    grants,
    local_users,
    ownership,
    service_writes,
    slack_client,
    targets,
)
from .. import config as cfg
from ..service_keys import ServicePrincipal
from ..service_writes import Refused
from . import deps, mapping, request_id, routes_admin
from .service_auth import require_service

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/service/v1")

READ = "access:read"
WRITE = "access:write"

# A trace id that the service sends. It goes in the audit details only, never
# in the log format: request_id.py makes the server's own id for each request.
_CLIENT_TRACE_RE = re.compile(r"^[\x21-\x7e]{1,128}$")


def _principal_or_400(principal: str) -> str:
    if not routes_admin._valid_principal(principal):
        raise deps._error(400, "bad_request",
                          "The principal id is not valid. "
                          "Use a Slack user id or local:<username>.")
    return principal


def _on_behalf_of(value: str | None) -> str | None:
    """The optional `onBehalfOf` of a read. A value must be a principal id."""
    if value is None or value == "":
        return None
    if not routes_admin._valid_principal(value):
        raise deps._error(400, "bad_request",
                          "onBehalfOf is not valid. "
                          "Use a Slack user id or local:<username>.")
    return value


def _client_trace(request: Request) -> str | None:
    raw = (request.headers.get("x-request-id") or "").strip()
    return raw if _CLIENT_TRACE_RE.match(raw) else None


def audit_details(svc: ServicePrincipal, request: Request,
                  on_behalf_of: str | None) -> dict:
    """The fields that each audit row of a service call carries."""
    return {"via": svc.name, "service_principal_id": svc.id,
            "key_prefix": svc.key_prefix, "on_behalf_of": on_behalf_of,
            "x_request_id": _client_trace(request),
            "trace_id": request_id.current()}


def _connection_rows() -> list[dict]:
    """Every target that is not deleted, with the fields the door shows."""
    return [r for r in targets.list_admin_rows() if not r.get("deleted_at")]


@router.get("/connections")
def service_connections(svc: ServicePrincipal = Depends(require_service(READ))):
    """Every connection that is not deleted, for a name-to-id lookup.

    `grantable` is false where the service door never writes a grant: the
    control-plane target, a super-admin-only target and a read replica. A
    true value does not promise a write: the tier and environment rules still
    apply. No host, port or user name is in the answer. No audit row.

    `limits` has the most days that a grant and an auto-approve rule can last.
    The write routes check an end against the same two functions, so a service
    can name the limit before a person asks for a longer end.

    `ownerTeam` owns the connection, and `databaseOwners` lists the databases
    that another team owns. When a replica has no owner, read the owner of its
    `replicaOf`.
    """
    rows = _connection_rows()
    control = grants.control_plane_target_ids()
    catalog = db_scope.catalog_databases_map([r["id"] for r in rows])
    owners = ownership.owner_names()
    out = []
    for r in rows:
        replica = r.get("replica_of") is not None
        owned = owners.get(r["id"]) or {}
        out.append({
            "connectionId": r["alias"],
            "name": r["alias"],
            "engine": r.get("engine") or "postgres",
            "env": targets.environment(r["alias"]),
            "enabled": bool(r.get("enabled")),
            "superAdminOnly": bool(r.get("super_admin_only")),
            "replicaOf": r.get("replica_of_alias") if replica else None,
            "grantable": not (r["id"] in control or r.get("super_admin_only")
                              or replica),
            "databases": catalog.get(r["id"], []),
            "ownerTeam": owned.get("owner"),
            "databaseOwners": owned.get("databases", []),
        })
    return {
        "connections": out,
        "limits": {
            "grantMaxDays": access_grant_default.default_days(),
            "autoApproveMaxDays": auto_approve_limits.max_days(),
        },
    }


@router.get("/people/{principal}/effective-access")
def service_effective_access(principal: str, request: Request,
                             onBehalfOf: str | None = None,  # noqa: N803 -- API name
                             svc: ServicePrincipal = Depends(require_service(READ))):
    """What this person can reach. The body is the body of
    `GET /api/admin/people/{id}/effective-access`. Writes one
    `effective_access_viewed` audit row with the service as the actor."""
    _principal_or_400(principal)
    obo = _on_behalf_of(onBehalfOf)
    payload = routes_admin.effective_access_payload(principal)
    details = {"subject": principal, "targets": len(payload["access"]),
               **audit_details(svc, request, obo)}
    with db.transaction() as cur:
        audit.log_in(cur, None, svc.actor_id, f"{svc.name} (service)",
                     "effective_access_viewed", details)
    return payload


def _ended(expires_at: str | None, now: datetime) -> bool:
    """True when an ISO end time is in the past. No end is not ended."""
    if not expires_at:
        return False
    end = datetime.fromisoformat(expires_at)
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    return end <= now


def _env_of(alias: str | None) -> str | None:
    return targets.environment(alias) if alias else None


@router.get("/people/{principal}/grants")
def service_person_grants(principal: str,
                          svc: ServicePrincipal = Depends(require_service(READ))):
    """The person's own grants, ended ones too. A team grant is not in the
    list: effective-access shows it. `databases: null` means every database.
    No audit row."""
    _principal_or_400(principal)
    now = datetime.now(timezone.utc)
    out = []
    for e in routes_admin.user_grant_entries(principal):
        dbs = e.get("databases")
        out.append({
            "id": e["id"],
            "connectionId": e.get("connectionId"),
            "env": _env_of(e.get("connectionId")),
            "tier": e.get("tier"),
            "databases": None if dbs == "*" else dbs,
            "expiresAt": e.get("expiresAt"),
            "grantedBy": e.get("grantedBy"),
            "grantedAt": e.get("grantedAt"),
            "ended": _ended(e.get("expiresAt"), now),
        })
    return {"grants": out}


@router.get("/people/{principal}/auto-approve")
def service_person_auto_approve(principal: str,
                                svc: ServicePrincipal = Depends(require_service(READ))):
    """The person's own auto-approve rules that have not ended. A team rule
    is not in the list: effective-access shows it. `database: null` means
    every database. No audit row."""
    _principal_or_400(principal)
    out = [{
        "id": e["id"],
        "connectionId": e.get("connectionId"),
        "env": _env_of(e.get("connectionId")),
        "tier": e.get("tier"),
        "database": e.get("databaseId"),
        "expiresAt": e.get("expiresAt"),
        "enabled": bool(e.get("enabled", True)),
        "reason": e.get("reason"),
        "grantedAt": e.get("grantedAt"),
    } for e in routes_admin.auto_grant_entries()
        if e.get("subjectType") == "user" and e.get("user") == principal]
    return {"autoApprove": out}


@router.get("/teams")
def service_teams(svc: ServicePrincipal = Depends(require_service(READ))):
    """Every team with its members, the source of each member row, its live
    grants and its auto-approve rules. No audit row."""
    grants_by: dict[str, list[dict]] = {}
    for e in routes_admin.team_grant_entries():
        dbs = e.get("databases")
        grants_by.setdefault(str(e.get("subject")), []).append({
            "id": e["id"], "connectionId": e.get("connectionId"),
            "env": _env_of(e.get("connectionId")), "tier": e.get("tier"),
            "databases": None if dbs == "*" else dbs,
            "expiresAt": e.get("expiresAt")})
    auto_by: dict[str, list[dict]] = {}
    for e in routes_admin.auto_grant_entries():
        if e.get("subjectType") != "team":
            continue
        auto_by.setdefault(str(e.get("teamId")), []).append({
            "id": e["id"], "connectionId": e.get("connectionId"),
            "env": _env_of(e.get("connectionId")), "tier": e.get("tier"),
            "database": e.get("databaseId"), "expiresAt": e.get("expiresAt"),
            "enabled": bool(e.get("enabled", True))})
    out = []
    for t in routes_admin._teams_payload():
        out.append({
            "id": t["id"], "name": t["name"], "desc": t.get("desc") or "",
            "syncedFrom": t.get("syncedFrom"),
            "leads": t.get("leads") or [],
            "members": t.get("memberRows") or [
                {"handle": m, "source": "manual", "idpGroup": None}
                for m in t.get("members") or []],
            "grants": grants_by.get(t["id"], []),
            "autoApprove": auto_by.get(t["id"], []),
        })
    return {"teams": out}


# ---- writes (access:write) -------------------------------------------------------
#
# The order of checks is section 5 of the contract. The gate (steps 1 to 3)
# runs as the dependency. `_run` makes the rest:
#
#  4. `service_access_write` is off: 403 service_write_disabled.
#  5. The hourly limit: 429 rate_limited. This refusal writes no audit row, so a
#     client in a loop cannot fill the audit log.
#  6. The Idempotency-Key (not for a dry run).
#  7-12. The body, the approver, the person, the connection and the tier rule:
#     the `_build_*` function of the route.
#  13. Shadow or dry run: the plan, and nothing written.
#  14. Staging: a production connection gets 403 service_write_staging_only.
#  15. The change, its audit row and the kept answer, in one transaction.
#  16. After the commit: the DMs.
#
# Each refusal from step 6 on writes one `service_write_refused` row, except
# in a dry run. That row records an attempt and changes no state, so it goes
# in its own transaction.

_PRINTABLE_RE = re.compile(r"^[\x21-\x7e]+$")
_COMMON = frozenset({"onBehalfOf", "requestRef", "reason", "dryRun"})
_BAD_JSON = object()
_MAX_DATABASES = 50


async def _raw_body(request: Request) -> bytes:
    """The body as bytes. The route parses it, so that a bad body gets the
    error envelope in the order of the contract."""
    return await request.body()


@dataclass
class _Call:
    """One write call: who calls, and what the refusal row records."""
    svc: ServicePrincipal
    request: Request
    mode: str
    dry: bool
    key: str | None = None
    ctx: dict = field(default_factory=dict)

    @property
    def service(self) -> str:
        return service_writes.display_name(self.svc.name)

    def actor_name(self, obo: str | None, obo_name: str | None) -> str:
        return f"{self.service} (for {obo_name or obo})"

    def details(self, obo: str | None, obo_name: str | None, ref: str,
                reason: str) -> dict:
        return {**audit_details(self.svc, self.request, obo),
                "on_behalf_of_name": obo_name, "request_ref": ref,
                "idempotency_key": self.key, "reason": reason}


@dataclass
class _Op:
    """What a write would do. `write` runs inside the transaction and returns
    the answer body (None for 204). `after` runs after the commit."""
    action: str
    subject: str
    target_id: int | None
    alias: str | None
    env: str
    tier: str | None
    plan: dict
    status: int
    obo: str | None
    obo_name: str | None
    ref: str
    reason: str
    write: Callable[[Any], dict | None]
    approver_text: str
    after: Callable[[], None] | None = None


def _bad(message: str) -> Refused:
    return Refused(400, "bad_request", message)


def _http(e: Refused):
    return deps._error(e.status, e.code, e.message, **e.extra)


def _parse(raw: bytes):
    if not raw or not raw.strip():
        return {}
    try:
        return json.loads(raw)
    except ValueError:
        return _BAD_JSON


def _fields(body, allowed: set[str]) -> None:
    """The body is an object, and every field in it is known. An unknown
    field is refused, not dropped: a client that believes it set a field
    must not get a success."""
    if not isinstance(body, dict):
        raise _bad("The body must be a JSON object.")
    unknown = sorted(set(body) - allowed - _COMMON)
    if unknown:
        raise _bad(f"Unknown field: {unknown[0]}.")


def _text(body: dict, name: str, max_len: int = 500) -> str:
    v = body.get(name)
    if not isinstance(v, str) or not v.strip():
        raise _bad(f"{name} is required.")
    v = v.strip()
    if len(v) > max_len:
        raise _bad(f"{name} is longer than {max_len} characters.")
    return v


def _common(call: _Call, body: dict) -> tuple[str | None, str, str]:
    """onBehalfOf, requestRef and reason. onBehalfOf is optional in a dry
    run only. It must be a Slack user id, so that the approver DM can reach
    the person."""
    obo = body.get("onBehalfOf")
    if obo is None:
        if not call.dry:
            raise _bad("onBehalfOf is required.")
    elif not isinstance(obo, str) or not routes_admin._SLACK_ID_RE.match(obo):
        raise _bad("onBehalfOf must be a Slack user id.")
    call.ctx["on_behalf_of"] = obo
    ref = _text(body, "requestRef")
    if (not ref.startswith("https://") or not _PRINTABLE_RE.match(ref)
            or any(c in ref for c in "<>|")):
        raise _bad("requestRef must be an https link with no spaces.")
    call.ctx["request_ref"] = ref
    reason = _text(body, "reason")
    return obo, ref, reason


def _subject(body: dict) -> str:
    v = body.get("subject")
    if not isinstance(v, str) or not routes_admin._valid_principal(v):
        raise _bad("subject must be one principal id: a Slack user id or "
                   "local:<username>.")
    return v


def _tier(body: dict) -> str:
    v = body.get("tier")
    t = v.strip().lower() if isinstance(v, str) else ""
    if t not in ("ro", "rw", "ddl"):
        raise _bad("tier must be RO or RW.")
    return t


def _databases(value) -> list[str] | None:
    if value is None:
        return None
    if (not isinstance(value, list) or not value or len(value) > _MAX_DATABASES
            or not all(isinstance(d, str) and d.strip() and len(d) <= 128
                       for d in value)):
        raise _bad("databases must be a list of database names, or null for "
                   "every database.")
    return grants.normalise_databases([d.strip() for d in value])


def _grant_end(body: dict) -> datetime:
    """A grant's end: required, ahead, and at most `access_grant_default_days`
    days from now. A grant through the service door always ends."""
    v = body.get("expiresAt")
    if not isinstance(v, str) or not v.strip():
        raise _bad("expiresAt is required. A grant through the service door "
                   "always ends.")
    try:
        at = datetime.fromisoformat(v.strip().replace("Z", "+00:00"))
    except ValueError:
        raise _bad("expiresAt must be an ISO-8601 timestamp.")
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    now = datetime.now(timezone.utc)
    if at <= now:
        raise _bad("expiresAt is in the past.")
    days = access_grant_default.default_days()
    if at > now + timedelta(days=days):
        raise _bad(f"expiresAt is more than {days} days ahead.")
    return at


def _rule_end(value) -> datetime:
    """An auto-approve rule's end, by `auto_approve_limits.check_end`."""
    try:
        return auto_approve_limits.check_end(value)
    except auto_approve_limits.RuleRefused as e:
        raise Refused(400, e.code, e.message) from e


def _rule_tier(body: dict) -> str:
    try:
        return auto_approve_limits.check_tier(_tier(body))
    except auto_approve_limits.RuleRefused as e:
        raise Refused(400, e.code, e.message) from e


def _target_row(*, alias: str | None = None, target_id: int | None = None) -> dict | None:
    col, val = ("alias", alias) if alias is not None else ("id", target_id)
    return db.fetch_one(
        "SELECT id, alias, super_admin_only, replica_of, deleted_at "
        f"  FROM target_servers WHERE {col} = %s", (val,))


def _target(row: dict | None, *, replica_refused: bool = True) -> dict:
    """Steps 9 and 10: the connection exists, is not deleted and is not the
    control plane. A read replica takes no grant: the primary does."""
    if row is None or row.get("deleted_at") is not None:
        raise Refused(404, "not_found", "Refused: no such connection.")
    if row["id"] in grants.control_plane_target_ids():
        raise Refused(403, "forbidden",
                      "Refused: that connection is the bot's own control-plane "
                      "database.")
    if replica_refused and row.get("replica_of") is not None:
        raise _bad("This connection is a read replica. Give the access on its "
                   "primary connection.")
    return row


def _obo_checks(obo: str | None, subject: str, *, gives_read: bool = False) -> str | None:
    """Step 8, and the approver's name for the audit row and the DM. A caller
    that sends `gives_read` calls `service_writes.check_jr_gives_read` later."""
    if obo is None:
        return None
    service_writes.check_on_behalf_of(obo, subject, gives_read=gives_read)
    return service_writes.person_name(obo)


def _live_grant(subject: str, target_id: int) -> dict | None:
    return db.fetch_one(
        "SELECT mode, allowed_databases, expires_at, "
        "       (expires_at IS NOT NULL AND expires_at <= NOW()) AS ended "
        "  FROM user_target_grants "
        " WHERE slack_user_id = %s AND target_server_id = %s "
        "   AND revoked_at IS NULL", (subject, target_id))


def _replay(kept: dict) -> Response:
    headers = {"Idempotent-Replay": "true"}
    if kept["status"] == 204 or kept.get("response") is None:
        return Response(status_code=kept["status"], headers=headers)
    return JSONResponse(status_code=kept["status"], content=kept["response"],
                        headers=headers)


def _answer(status: int, body: dict | None) -> Response:
    if body is None:
        return Response(status_code=status)
    return JSONResponse(status_code=status, content=body)


def _commit(call: _Call, digest: str, status: int,
            write: Callable[[Any], dict | None]) -> tuple[Response, bool]:
    """Step 15. The lock makes two calls with the same key wait for each
    other. The second one finds the first answer and writes nothing.
    Returns (the answer, True when this call wrote)."""
    assert call.key is not None
    with db.transaction() as cur:
        service_writes.lock_in(cur, call.svc.name, call.key)
        kept = service_writes.replay_or_refuse(
            service_writes.stored_in(cur, call.svc.name, call.key), digest)
        if kept is not None:
            return _replay(kept), False
        body = write(cur)
        service_writes.store_in(cur, call.svc.name, call.key, digest, status, body)
    return _answer(status, body), True


def _audit_refused(call: _Call, e: Refused, route: str) -> None:
    try:
        audit.log(None, call.svc.actor_id, f"{call.svc.name} (service)",
                  "service_write_refused",
                  {"route": route, "status": e.status, "code": e.code,
                   "message": e.message, **call.ctx,
                   **audit_details(call.svc, call.request,
                                   call.ctx.get("on_behalf_of")),
                   "idempotency_key": call.key})
    except Exception:
        log.exception("could not write the service_write_refused row")


def _run(request: Request, svc: ServicePrincipal, raw: bytes,
         build: Callable[[_Call, dict], _Op]) -> Response:
    mode = service_writes.mode()
    if mode == "off":
        raise deps._error(403, "service_write_disabled",
                          "Refused: writes through the service door are off. "
                          "An operator sets service_access_write.")
    body = _parse(raw)
    dry = isinstance(body, dict) and body.get("dryRun") is True
    if service_writes.writes_last_hour(svc.actor_id) >= service_writes.max_per_hour():
        raise deps._error(429, "rate_limited",
                          "Refused: this service made too many write calls in "
                          "the last hour.")
    call = _Call(svc=svc, request=request, mode=mode, dry=dry)
    route = f"{request.method} {request.url.path}"
    digest = service_writes.body_hash(request.method, request.url.path,
                                      raw if body is _BAD_JSON else body)
    try:
        if not dry:
            key = (request.headers.get("idempotency-key") or "").strip()
            if not service_writes.valid_key(key):
                raise _bad("Send an Idempotency-Key header: 1 to 128 printable "
                           "characters.")
            call.key = key
            kept = service_writes.replay_or_refuse(
                service_writes.stored(svc.name, key), digest)
            if kept is not None:
                return _replay(kept)
        if body is _BAD_JSON:
            raise _bad("The body is not valid JSON.")
        op = build(call, body)
        if dry or mode == "shadow":
            answer = {"mode": mode, "applied": False,
                      "approverChecked": op.obo is not None, "plan": op.plan}
            if dry:
                return JSONResponse(status_code=200, content=answer)

            def plan_only(cur):
                audit.log_in(cur, None, svc.actor_id,
                             call.actor_name(op.obo, op.obo_name),
                             "service_write_planned",
                             {"op": op.action, "subject": op.subject,
                              "target_id": op.target_id, "connection": op.alias,
                              "tier": op.tier.upper() if op.tier else None,
                              "plan": op.plan,
                              **call.details(op.obo, op.obo_name, op.ref, op.reason)})
                return answer
            return _commit(call, digest, 200, plan_only)[0]
        if mode == "staging" and op.env == "production":
            raise Refused(403, "service_write_staging_only",
                          "Refused: service writes are open for staging "
                          "connections only.")
        response, wrote = _commit(call, digest, op.status, op.write)
    except Refused as e:
        if not dry:
            _audit_refused(call, e, route)
        raise _http(e) from e
    if wrote:
        log.info("service write %s by %s for %s: %s", op.action, svc.actor_id,
                 op.obo, op.subject)
        if op.after is not None:
            op.after()
        if op.obo:
            service_writes.send_dm(op.obo, service_writes.approver_message(
                call.service, op.approver_text, op.ref))
    return response


def _scope_text(databases: list[str] | None) -> str:
    return ", ".join(databases) if databases else "all databases"


# ---- grants -------------------------------------------------------------------

def _build_grant_create(call: _Call, body: dict) -> _Op:
    _fields(body, {"subject", "connectionId", "databases", "tier", "expiresAt"})
    obo, ref, reason = _common(call, body)
    subject = _subject(body)
    alias = _text(body, "connectionId", 200)
    call.ctx.update(subject=subject, connection=alias)
    if "databases" not in body:
        raise _bad("databases is required: a list of names, or null for every "
                   "database.")
    dbs = _databases(body["databases"])
    tier = _tier(body)
    call.ctx["tier"] = tier.upper()
    end = _grant_end(body)
    obo_name = _obo_checks(obo, subject, gives_read=tier == "ro")
    service_writes.check_subject(subject)
    t = _target(_target_row(alias=alias))
    env = targets.environment(alias)
    service_writes.tier_rule(tier=tier, env=env,
                             super_admin_only=bool(t.get("super_admin_only")))
    if obo:
        service_writes.check_approver(obo, tier=tier, target_id=t["id"],
                                      subject=subject)
        service_writes.check_jr_gives_read(obo, subject, tier=tier, target_id=t["id"])
    plan = {"grantId": f"u:{subject}:{t['id']}", "subject": subject,
            "connectionId": alias, "env": env, "tier": tier.upper(),
            "databases": dbs, "expiresAt": mapping.iso(end)}
    done: dict = {}

    def write(cur):
        try:
            row, whitelisted = grants.grant_in(
                cur, granter_id=obo, granter_name=obo_name, grantee_id=subject,
                grantee_profile={}, target_id=t["id"], mode=tier, databases=dbs,
                reason=reason, expires_at=end, audit_actor_id=call.svc.actor_id,
                audit_actor_name=call.actor_name(obo, obo_name),
                audit_extra=call.details(obo, obo_name, ref, reason))
        except grants.PersonDisabled as e:
            # The plan-time check passed, then the person was disabled. A
            # grant never enables anyone, so the door refuses.
            raise service_writes.Refused(
                403, "needs_human",
                "Refused: this person is disabled in QueryHub. A person "
                "decides in the QueryHub UI.") from e
        done.update(whitelisted=whitelisted)
        return {"mode": call.mode, "applied": True, **plan,
                "databases": row["allowed_databases"]}

    def after():
        grants.notify_grantee(subject, obo, [alias], tier, dbs,
                              done.get("whitelisted", False), expires_at=end,
                              via=call.service)

    return _Op(action="grant_create", subject=subject, target_id=t["id"],
               alias=alias, env=env, tier=tier, plan=plan, status=201, obo=obo,
               obo_name=obo_name, ref=ref, reason=reason, write=write, after=after,
               approver_text=(f"{tier.upper()} access to `{alias}` "
                              f"({_scope_text(dbs)}) for <@{subject}>"
                              f"{grants.until_text(end)}"))


def _person_grant_id(grant_id: str) -> tuple[str, int]:
    parsed = routes_admin._parse_grant_id(grant_id)
    if parsed is None:
        raise _bad("Bad grant id. Use u:<principal>:<target id>.")
    if parsed["kind"] != "u":
        raise _bad("A team grant cannot be changed through the service door.")
    return parsed["subject"], parsed["target_id"]


def _build_grant_patch(call: _Call, body: dict, grant_id: str) -> _Op:
    _fields(body, {"expiresAt"})
    obo, ref, reason = _common(call, body)
    subject, tid = _person_grant_id(grant_id)
    call.ctx.update(subject=subject, grant_id=grant_id)
    end = _grant_end(body)
    obo_name = _obo_checks(obo, subject, gives_read=True)
    service_writes.check_subject(subject)
    t = _target(_target_row(target_id=tid))
    alias, env = t["alias"], targets.environment(t["alias"])
    call.ctx["connection"] = alias
    live = _live_grant(subject, tid)
    if live is None:
        raise Refused(404, "not_found", "Refused: no active grant.")
    tier = (live["mode"] or "ro").lower()
    call.ctx["tier"] = tier.upper()
    service_writes.tier_rule(tier=tier, env=env,
                             super_admin_only=bool(t.get("super_admin_only")))
    if obo:
        service_writes.check_approver(obo, tier=tier, target_id=tid, subject=subject)
        service_writes.check_jr_gives_read(
            obo, subject, tier=tier, target_id=tid,
            longer=routes_admin.grant_gets_longer(live["expires_at"], end))
    if live["ended"]:
        raise Refused(409, "grant_ended",
                      "Refused: this grant has ended. Give the access again "
                      "with POST /grants.")
    plan = {"grantId": grant_id, "subject": subject, "connectionId": alias,
            "env": env, "tier": tier.upper(), "from": mapping.iso(live["expires_at"]),
            "expiresAt": mapping.iso(end)}

    def write(cur):
        try:
            old = grants.extend_user_grant_in(cur, grantee_id=subject,
                                              target_id=tid, new_end=end)
        except LookupError:
            raise Refused(404, "not_found", "Refused: no active grant.")
        except grants.GrantEnded:
            raise Refused(409, "grant_ended",
                          "Refused: this grant has ended. Give the access again "
                          "with POST /grants.")
        audit.log_in(cur, None, call.svc.actor_id, call.actor_name(obo, obo_name),
                     "grant_expiry_changed",
                     {"grant_id": grant_id, "grantee": subject, "target_id": tid,
                      "from": mapping.iso(old), "expires_at": mapping.iso(end),
                      "note": routes_admin._end_note(grant_id, old, end),
                      **call.details(obo, obo_name, ref, reason)})
        return {"mode": call.mode, "applied": True, **plan, "from": mapping.iso(old)}

    return _Op(action="grant_expiry_change", subject=subject, target_id=tid,
               alias=alias, env=env, tier=tier, plan=plan, status=200, obo=obo,
               obo_name=obo_name, ref=ref, reason=reason, write=write,
               approver_text=(f"the {tier.upper()} access of <@{subject}> to "
                              f"`{alias}` now ends{grants.until_text(end)}"))


def _build_grant_delete(call: _Call, body: dict, grant_id: str) -> _Op:
    _fields(body, set())
    obo, ref, reason = _common(call, body)
    subject, tid = _person_grant_id(grant_id)
    call.ctx.update(subject=subject, grant_id=grant_id)
    obo_name = _obo_checks(obo, subject)
    t = _target(_target_row(target_id=tid), replica_refused=False)
    alias, env = t["alias"], targets.environment(t["alias"])
    call.ctx["connection"] = alias
    live = _live_grant(subject, tid)
    if live is None:
        raise Refused(404, "not_found", "Refused: no active grant.")
    tier = (live["mode"] or "ro").lower()
    call.ctx["tier"] = tier.upper()
    if obo:
        service_writes.check_approver(obo, tier=tier, target_id=tid, subject=subject)
    plan = {"grantId": grant_id, "subject": subject, "connectionId": alias,
            "env": env, "tier": tier.upper()}

    def write(cur):
        row = grants.revoke_in(cur, actor_id=call.svc.actor_id,
                               actor_name=call.actor_name(obo, obo_name),
                               grantee_id=subject, target_id=tid, reason=reason,
                               audit_extra=call.details(obo, obo_name, ref, reason))
        if row is None:
            raise Refused(404, "not_found", "Refused: no active grant.")
        return None

    def after():
        grants.notify_grantee_revoked(subject, obo, alias, tier, via=call.service)

    return _Op(action="grant_revoke", subject=subject, target_id=tid, alias=alias,
               env=env, tier=tier, plan=plan, status=204, obo=obo,
               obo_name=obo_name, ref=ref, reason=reason, write=write, after=after,
               approver_text=(f"removed the {tier.upper()} access of "
                              f"<@{subject}> to `{alias}`"))


@router.post("/grants", status_code=201)
def service_create_grant(request: Request,
                         svc: ServicePrincipal = Depends(require_service(WRITE)),
                         raw: bytes = Depends(_raw_body)):
    """Give one person RO or RW on one connection, with an end. Section 4.2."""
    return _run(request, svc, raw, _build_grant_create)


@router.patch("/grants/{grant_id}")
def service_patch_grant(grant_id: str, request: Request,
                        svc: ServicePrincipal = Depends(require_service(WRITE)),
                        raw: bytes = Depends(_raw_body)):
    """Move the end of a person's live grant. Section 4.3."""
    return _run(request, svc, raw,
                lambda call, body: _build_grant_patch(call, body, grant_id))


@router.delete("/grants/{grant_id}", status_code=204)
def service_delete_grant(grant_id: str, request: Request,
                         svc: ServicePrincipal = Depends(require_service(WRITE)),
                         raw: bytes = Depends(_raw_body)):
    """Revoke a person's grant. Section 4.4."""
    return _run(request, svc, raw,
                lambda call, body: _build_grant_delete(call, body, grant_id))


# ---- auto-approve ---------------------------------------------------------------

def _auto_rule(rule_id: str) -> dict:
    """A person's auto-approve rule by its API id: a number for a legacy rule,
    `ag:<id>` for an access_grant waiver. A team's rule and a rule that a
    legacy row mirrors are not for the service door."""
    if rule_id.startswith("ag:"):
        try:
            ag_id = int(rule_id[3:])
        except ValueError:
            raise _bad("Bad auto-approve id.")
        row = db.fetch_one(
            "SELECT g.team_id, i.external_id AS subject, g.target_id, "
            "       g.database_name, g.tier, g.valid_until AS ends, "
            "       (g.valid_until IS NOT NULL AND g.valid_until <= NOW()) AS ended "
            "  FROM access_grant g "
            "  LEFT JOIN principal_identity i ON i.principal_id = g.principal_id "
            "   AND i.provider = 'slack' AND NOT i.is_deleted "
            " WHERE g.id = %s AND g.auto_approve AND g.mirrored_from IS NULL "
            "   AND g.revoked_at IS NULL AND NOT g.is_deleted", (ag_id,))
        kind, key = "ag", ag_id
    else:
        try:
            legacy_id = int(rule_id)
        except ValueError:
            raise _bad("Bad auto-approve id.")
        row = db.fetch_one(
            "SELECT NULL AS team_id, slack_user_id AS subject, "
            "       target_server_id AS target_id, database_name, "
            "       max_tier AS tier, expires_at AS ends, "
            "       (expires_at IS NOT NULL AND expires_at <= NOW()) AS ended "
            "  FROM auto_approve_grants WHERE id = %s", (legacy_id,))
        kind, key = "legacy", legacy_id
    if row is None:
        raise Refused(404, "not_found", "Refused: no such auto-approve rule.")
    if row["team_id"] is not None:
        raise _bad("A team's auto-approve rule cannot be changed through the "
                   "service door.")
    if row["subject"] is None:
        raise Refused(404, "not_found", "Refused: no such auto-approve rule.")
    if row["target_id"] is None:
        raise Refused(403, "needs_human",
                      "Refused: this rule covers every connection. A person "
                      "changes it in the QueryHub UI.")
    return {**row, "kind": kind, "key": key, "tier": (row["tier"] or "ro").lower()}


def _build_auto_create(call: _Call, body: dict) -> _Op:
    _fields(body, {"subject", "connectionId", "database", "tier", "expiresAt"})
    obo, ref, reason = _common(call, body)
    subject = _subject(body)
    alias = _text(body, "connectionId", 200)
    call.ctx.update(subject=subject, connection=alias)
    if "database" not in body:
        raise _bad("database is required: a name, or null for every database.")
    raw_db = body["database"]
    if raw_db is not None and (not isinstance(raw_db, str) or not raw_db.strip()
                               or len(raw_db) > 128):
        raise _bad("database must be a database name, or null for every database.")
    db_name = auto_approve.normalise_scope(raw_db.strip() if raw_db else None)
    tier = _rule_tier(body)
    call.ctx["tier"] = tier.upper()
    end = _rule_end(body.get("expiresAt"))
    obo_name = _obo_checks(obo, subject)
    service_writes.check_subject(subject)
    t = _target(_target_row(alias=alias))
    env = targets.environment(alias)
    try:
        auto_approve.validate_scope(t["id"], db_name)
    except auto_approve.ScopeError as e:
        raise _bad(str(e))
    service_writes.tier_rule(tier=tier, env=env,
                             super_admin_only=bool(t.get("super_admin_only")))
    if obo:
        service_writes.check_approver(obo, tier=tier, target_id=t["id"],
                                      subject=subject)
    refused = routes_admin._reach_refusals(subject, None, tier, [{
        "tid": t["id"], "db": db_name, "connectionId": alias,
        "databaseId": db_name,
        "label": alias + (f"/{db_name}" if db_name else "")}])
    if refused:
        raise Refused(409, "conflict", refused[0]["reason"], refused=refused)
    plan = {"subject": subject, "connectionId": alias, "env": env,
            "tier": tier.upper(), "database": db_name,
            "expiresAt": mapping.iso(end)}

    def write(cur):
        new_id = routes_admin._insert_user_waiver(
            cur, subject, tier, t["id"], db_name, end, None, reason, obo)
        audit.log_in(cur, None, call.svc.actor_id, call.actor_name(obo, obo_name),
                     "auto_approve_granted",
                     {"user": subject, "target_id": t["id"], "database": db_name,
                      "tier": tier, "grant_id": new_id,
                      "expires_at": mapping.iso(end),
                      **call.details(obo, obo_name, ref, reason)})
        return {"mode": call.mode, "applied": True, "id": str(new_id), **plan}

    where = f"`{alias}`" + (f" ({db_name})" if db_name else "")
    return _Op(action="auto_approve_create", subject=subject, target_id=t["id"],
               alias=alias, env=env, tier=tier, plan=plan, status=201, obo=obo,
               obo_name=obo_name, ref=ref, reason=reason, write=write,
               approver_text=(f"auto-approve up to {tier.upper()} on {where} "
                              f"for <@{subject}>{grants.until_text(end)}"))


def _rule_target(call: _Call, rule: dict, *, replica_refused: bool) -> tuple[dict, str, str]:
    t = _target(_target_row(target_id=rule["target_id"]),
                replica_refused=replica_refused)
    call.ctx.update(connection=t["alias"], tier=rule["tier"].upper())
    return t, t["alias"], targets.environment(t["alias"])


def _build_auto_patch(call: _Call, body: dict, rule_id: str) -> _Op:
    _fields(body, {"expiresAt"})
    obo, ref, reason = _common(call, body)
    rule = _auto_rule(rule_id)
    subject, tier = rule["subject"], rule["tier"]
    call.ctx.update(subject=subject, rule_id=rule_id)
    end = _rule_end(body.get("expiresAt"))
    obo_name = _obo_checks(obo, subject)
    t, alias, env = _rule_target(call, rule, replica_refused=True)
    service_writes.tier_rule(tier=tier, env=env,
                             super_admin_only=bool(t.get("super_admin_only")))
    if obo:
        service_writes.check_approver(obo, tier=tier, target_id=t["id"],
                                      subject=subject)
    ended = Refused(409, "rule_ended",
                    "Refused: this auto-approve rule has ended. Create a new rule.")
    if rule["ended"]:
        raise ended
    plan = {"id": rule_id, "subject": subject, "connectionId": alias, "env": env,
            "tier": tier.upper(), "database": rule["database_name"],
            "from": mapping.iso(rule["ends"]), "expiresAt": mapping.iso(end)}

    def write(cur):
        # NOT suppressing app.auth_dm_suppress: the auth-event trigger tells the
        # person. For a legacy rule the migration-109 mirror moves the end of
        # its access_grant copy in this same statement.
        if rule["kind"] == "legacy":
            cur.execute(
                "UPDATE auto_approve_grants SET expires_at = %s "
                " WHERE id = %s AND (expires_at IS NULL OR expires_at > NOW()) "
                "RETURNING id", (end, rule["key"]))
        else:
            cur.execute(
                "UPDATE access_grant SET valid_until = %s "
                " WHERE id = %s AND auto_approve AND mirrored_from IS NULL "
                "   AND revoked_at IS NULL AND NOT is_deleted "
                "   AND (valid_until IS NULL OR valid_until > NOW()) "
                "RETURNING id", (end, rule["key"]))
        if cur.fetchone() is None:
            raise ended
        audit.log_in(cur, None, call.svc.actor_id, call.actor_name(obo, obo_name),
                     "auto_approve_expiry_changed",
                     {"grant_id": rule_id, "user": subject, "target_id": t["id"],
                      "database": rule["database_name"], "tier": tier,
                      "from": mapping.iso(rule["ends"]),
                      "expires_at": mapping.iso(end),
                      **call.details(obo, obo_name, ref, reason)})
        return {"mode": call.mode, "applied": True, **plan}

    return _Op(action="auto_approve_expiry_change", subject=subject,
               target_id=t["id"], alias=alias, env=env, tier=tier, plan=plan,
               status=200, obo=obo, obo_name=obo_name, ref=ref, reason=reason,
               write=write,
               approver_text=(f"auto-approve up to {tier.upper()} on `{alias}` "
                              f"for <@{subject}> now ends{grants.until_text(end)}"))


def _build_auto_delete(call: _Call, body: dict, rule_id: str) -> _Op:
    _fields(body, set())
    obo, ref, reason = _common(call, body)
    rule = _auto_rule(rule_id)
    subject, tier = rule["subject"], rule["tier"]
    call.ctx.update(subject=subject, rule_id=rule_id)
    obo_name = _obo_checks(obo, subject)
    t, alias, env = _rule_target(call, rule, replica_refused=False)
    if obo:
        service_writes.check_approver(obo, tier=tier, target_id=t["id"],
                                      subject=subject)
    plan = {"id": rule_id, "subject": subject, "connectionId": alias, "env": env,
            "tier": tier.upper(), "database": rule["database_name"]}

    def write(cur):
        if rule["kind"] == "legacy":
            cur.execute("DELETE FROM auto_approve_grants WHERE id = %s RETURNING id",
                        (rule["key"],))
        else:
            cur.execute(
                "UPDATE access_grant SET revoked_at = NOW(), "
                "       revoked_by = (SELECT p.id FROM principal p "
                "         JOIN principal_identity i ON i.principal_id = p.id "
                "        WHERE i.provider = 'slack' AND i.external_id = %s "
                "          AND NOT i.is_deleted LIMIT 1) "
                " WHERE id = %s AND auto_approve AND mirrored_from IS NULL "
                "   AND revoked_at IS NULL AND NOT is_deleted RETURNING id",
                (obo, rule["key"]))
        if cur.fetchone() is None:
            raise Refused(404, "not_found", "Refused: no such auto-approve rule.")
        audit.log_in(cur, None, call.svc.actor_id, call.actor_name(obo, obo_name),
                     "auto_approve_revoked",
                     {"grant_id": rule_id, "user": subject, "target_id": t["id"],
                      "database": rule["database_name"], "tier": tier,
                      **call.details(obo, obo_name, ref, reason)})
        return None

    return _Op(action="auto_approve_revoke", subject=subject, target_id=t["id"],
               alias=alias, env=env, tier=tier, plan=plan, status=204, obo=obo,
               obo_name=obo_name, ref=ref, reason=reason, write=write,
               approver_text=(f"removed auto-approve up to {tier.upper()} on "
                              f"`{alias}` for <@{subject}>"))


@router.post("/auto-approve", status_code=201)
def service_create_auto_approve(request: Request,
                                svc: ServicePrincipal = Depends(require_service(WRITE)),
                                raw: bytes = Depends(_raw_body)):
    """Let one person's queries up to RO or RW on one connection skip the
    wait for approval, with an end. Section 4.5."""
    return _run(request, svc, raw, _build_auto_create)


@router.patch("/auto-approve/{rule_id}")
def service_patch_auto_approve(rule_id: str, request: Request,
                               svc: ServicePrincipal = Depends(require_service(WRITE)),
                               raw: bytes = Depends(_raw_body)):
    """Move the end of a person's auto-approve rule. Section 4.5."""
    return _run(request, svc, raw,
                lambda call, body: _build_auto_patch(call, body, rule_id))


@router.delete("/auto-approve/{rule_id}", status_code=204)
def service_delete_auto_approve(rule_id: str, request: Request,
                                svc: ServicePrincipal = Depends(require_service(WRITE)),
                                raw: bytes = Depends(_raw_body)):
    """Remove a person's auto-approve rule. Section 4.5."""
    return _run(request, svc, raw,
                lambda call, body: _build_auto_delete(call, body, rule_id))


# ---- team membership ------------------------------------------------------------

_MAX_TEAMS = 20


def _team_id(value) -> int:
    """A team id from the path or the body: a positive number, or its text."""
    if isinstance(value, bool):
        raise _bad("A team id is a number.")
    if isinstance(value, int):
        tid = value
    elif isinstance(value, str) and value.strip().isdigit():
        tid = int(value.strip())
    else:
        raise _bad("A team id is a number.")
    if not 0 < tid < 2**63:
        raise _bad("A team id is a number.")
    return tid


def _path_subject(principal: str) -> str:
    if not routes_admin._valid_principal(principal):
        raise _bad("The principal id is not valid. Use a Slack user id or "
                   "local:<username>.")
    return principal


def _team(team_id: int) -> dict:
    team = service_writes.team_row(team_id)
    if team is None:
        raise Refused(404, "not_found", "Refused: no such team.")
    return team


def _team_text(team: dict) -> str:
    return f"team `{team['name']}`"


def _build_member_add(call: _Call, body: dict, principal: str, team_ref: str) -> _Op:
    _fields(body, set())
    obo, ref, reason = _common(call, body)
    subject = _path_subject(principal)
    tid = _team_id(team_ref)
    call.ctx.update(subject=subject, team_id=tid)
    obo_name = _obo_checks(obo, subject)
    service_writes.check_subject(subject)
    team = _team(tid)
    access = service_writes.team_access(tid)
    service_writes.team_rule(access, adding=True)
    if obo:
        service_writes.check_team_approver(obo, access, subject)
    held = service_writes.membership(subject, tid)
    if held is not None:
        raise Refused(409, "already_member",
                      "Refused: this person is a member of this team already.",
                      source=held.get("source") or "manual")
    env = service_writes.access_env(access)
    plan = {"subject": subject, "teamId": str(tid), "team": team["name"],
            "source": "manual", "env": env,
            "gives": service_writes.access_summary(access)}

    def write(cur):
        if not service_writes.add_member_in(cur, subject, tid, obo):
            raise Refused(409, "already_member",
                          "Refused: this person is a member of this team already.")
        audit.log_in(cur, None, call.svc.actor_id, call.actor_name(obo, obo_name),
                     "team_member_added",
                     {"slack_id": subject, "team": team["name"], "team_id": tid,
                      "source": "manual",
                      **call.details(obo, obo_name, ref, reason)})
        return {"mode": call.mode, "applied": True, **plan}

    return _Op(action="team_member_add", subject=subject, target_id=None,
               alias=None, env=env, tier=None, plan=plan, status=201, obo=obo,
               obo_name=obo_name, ref=ref, reason=reason, write=write,
               approver_text=f"added <@{subject}> to {_team_text(team)}")


def _build_member_remove(call: _Call, body: dict, principal: str,
                         team_ref: str) -> _Op:
    _fields(body, set())
    obo, ref, reason = _common(call, body)
    subject = _path_subject(principal)
    tid = _team_id(team_ref)
    call.ctx.update(subject=subject, team_id=tid)
    obo_name = _obo_checks(obo, subject)
    team = _team(tid)
    held = service_writes.membership(subject, tid)
    if held is None:
        raise Refused(404, "not_found",
                      "Refused: this person is not a member of this team.")
    access = service_writes.team_access(tid)
    service_writes.team_rule(access, adding=False)
    if held.get("is_lead"):
        raise Refused(403, "needs_human",
                      "Refused: this person is a lead of this team. A person "
                      "changes a lead in the QueryHub UI.")
    if obo:
        service_writes.check_team_approver(obo, access, subject)
    source = held.get("source") or "manual"
    if source != "manual":
        raise Refused(409, "managed_by_sync",
                      f"Refused: the {source} sync manages this membership. "
                      "Change it at the source, or the next sync adds it again.",
                      source=source)
    env = service_writes.access_env(access)
    plan = {"subject": subject, "teamId": str(tid), "team": team["name"],
            "source": source, "env": env,
            "takes": service_writes.access_summary(access)}

    def write(cur):
        if not service_writes.remove_member_in(cur, subject, tid):
            raise Refused(404, "not_found",
                          "Refused: this person is not a manual member of this "
                          "team.")
        audit.log_in(cur, None, call.svc.actor_id, call.actor_name(obo, obo_name),
                     "team_member_removed",
                     {"slack_id": subject, "team": team["name"], "team_id": tid,
                      "source": source,
                      **call.details(obo, obo_name, ref, reason)})
        return None

    return _Op(action="team_member_remove", subject=subject, target_id=None,
               alias=None, env=env, tier=None, plan=plan, status=204, obo=obo,
               obo_name=obo_name, ref=ref, reason=reason, write=write,
               approver_text=f"removed <@{subject}> from {_team_text(team)}")


@router.post("/people/{principal}/teams/{team_id}", status_code=201)
def service_add_team_member(principal: str, team_id: str, request: Request,
                            svc: ServicePrincipal = Depends(require_service(WRITE)),
                            raw: bytes = Depends(_raw_body)):
    """Add one person to one team, as a manual member. Section 4.6."""
    return _run(request, svc, raw,
                lambda call, body: _build_member_add(call, body, principal, team_id))


@router.delete("/people/{principal}/teams/{team_id}", status_code=204)
def service_remove_team_member(principal: str, team_id: str, request: Request,
                               svc: ServicePrincipal = Depends(require_service(WRITE)),
                               raw: bytes = Depends(_raw_body)):
    """Remove one person's manual membership of one team. Section 4.6."""
    return _run(request, svc, raw,
                lambda call, body: _build_member_remove(call, body, principal,
                                                        team_id))


# ---- a new person ---------------------------------------------------------------

def _team_ids(value) -> list[int]:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > _MAX_TEAMS:
        raise _bad(f"teams must be a list of at most {_MAX_TEAMS} team ids.")
    out: list[int] = []
    for v in value:
        tid = _team_id(v)
        if tid not in out:
            out.append(tid)
    return out


def _build_person_create(call: _Call, body: dict) -> _Op:
    _fields(body, {"principal", "teams"})
    obo, ref, reason = _common(call, body)
    subject = body.get("principal")
    if not isinstance(subject, str) or not routes_admin._valid_principal(subject):
        raise _bad("principal must be a Slack user id.")
    if not routes_admin._SLACK_ID_RE.match(subject):
        raise _bad("principal must be a Slack user id. A person adds a local "
                   "account in the QueryHub UI, because it has a password.")
    call.ctx["subject"] = subject
    team_ids = _team_ids(body.get("teams"))
    call.ctx["teams"] = team_ids
    obo_name = _obo_checks(obo, subject)
    state = service_writes.person_state(subject)
    if state == "enabled":
        raise Refused(409, "person_exists",
                      "Refused: this person is in QueryHub already. Add a team "
                      "with POST /people/{principal}/teams/{teamId}.")
    if state == "disabled":
        raise Refused(403, "needs_human",
                      "Refused: this person is disabled in QueryHub. A person "
                      "decides in the QueryHub UI.")
    profile = service_writes.slack_account(subject)
    service_writes.check_domain(profile.get("email"))
    if obo and not admins.holds_approval_role(obo):
        raise Refused(403, "approver_out_of_scope",
                      "Refused: onBehalfOf is not an admin or an approver.")
    joined: list[dict] = []
    every: list[dict] = []
    for tid in team_ids:
        team = _team(tid)
        access = service_writes.team_access(tid)
        service_writes.team_rule(access, adding=True)
        if obo:
            service_writes.check_team_approver(obo, access, subject)
        joined.append({"id": str(tid), "name": team["name"],
                       "gives": service_writes.access_summary(access)})
        every += access
    env = service_writes.access_env(every)
    plan = {"principal": subject, "name": profile.get("name"), "env": env,
            "teams": joined}

    def write(cur):
        if not service_writes.add_person_in(cur, subject, profile, obo):
            raise Refused(409, "person_exists",
                          "Refused: this person is in QueryHub already.")
        for tid in team_ids:
            if not service_writes.add_member_in(cur, subject, tid, obo):
                # The requester row makes the principal (migration 109). With
                # no principal the membership cannot be written: roll back.
                raise RuntimeError(f"no membership row for {subject} in team {tid}")
        audit.log_in(cur, None, call.svc.actor_id, call.actor_name(obo, obo_name),
                     "person_added",
                     {"principal": subject, "teams": [t["name"] for t in joined],
                      "team_ids": team_ids, "outside_domain": False,
                      **call.details(obo, obo_name, ref, reason)})
        return {"mode": call.mode, "applied": True, **plan}

    names = ", ".join(f"`{t['name']}`" for t in joined)
    return _Op(action="person_add", subject=subject, target_id=None, alias=None,
               env=env, tier=None, plan=plan, status=201, obo=obo,
               obo_name=obo_name, ref=ref, reason=reason, write=write,
               approver_text=(f"added <@{subject}> to QueryHub"
                              + (f" with the teams {names}" if names else "")))


@router.post("/people", status_code=201)
def service_add_person(request: Request,
                       svc: ServicePrincipal = Depends(require_service(WRITE)),
                       raw: bytes = Depends(_raw_body)):
    """Add a person that QueryHub does not have, with optional teams.
    Section 4.7."""
    return _run(request, svc, raw, _build_person_create)


# ---- a DM (dm:send) -------------------------------------------------------------
#
# Not a change of access, so no `_run`, Idempotency-Key or common fields.

DM = "dm:send"
DM_TEXT_MAX = 3000
_DM_USERNAME_MAX = 40
_DM_FIELDS = frozenset({"text", "to", "username", "iconEmoji"})
_DM_ICON_RE = re.compile(r":[a-z0-9_+-]{1,50}:")


def _no_control(value: str) -> bool:
    """False for a control character or half of a surrogate pair."""
    return not any(unicodedata.category(c) in ("Cc", "Cs") for c in value)


def _dm_fields(svc: ServicePrincipal, raw: bytes) -> dict:
    """The checked body of a DM call: to, text, username, icon_emoji."""
    body = _parse(raw)
    if body is _BAD_JSON:
        raise _bad("The body is not valid JSON.")
    if not isinstance(body, dict):
        raise _bad("The body must be a JSON object.")
    unknown = sorted(set(body) - _DM_FIELDS)
    if unknown:
        raise _bad(f"Unknown field: {unknown[0]}.")
    text = _text(body, "text", DM_TEXT_MAX)
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        raise _bad("text is not valid Unicode.")
    to = body.get("to")
    if to is None:
        if len(svc.dm_recipients) != 1:
            raise _bad("to is required: the key has more than one recipient.")
        to = svc.dm_recipients[0]
    elif not isinstance(to, str) or not to or len(to) > 64 or not _no_control(to):
        raise _bad("to must be a Slack user id.")
    username = body.get("username")
    if username is not None and (
            not isinstance(username, str) or not username.strip()
            or len(username) > _DM_USERNAME_MAX or not _no_control(username)):
        raise _bad(f"username must be 1 to {_DM_USERNAME_MAX} characters, with "
                   "no control characters.")
    icon = body.get("iconEmoji")
    if icon is not None and (not isinstance(icon, str)
                             or not _DM_ICON_RE.fullmatch(icon)):
        raise _bad("iconEmoji must be an emoji name such as :bell:.")
    return {"to": to, "text": text, "username": username, "icon_emoji": icon}


def _dm_details(svc: ServicePrincipal, request: Request, dm: dict) -> dict:
    """The audit details of a DM. Never the text: it can carry a login link."""
    return {**audit_details(svc, request, None), "to": dm["to"],
            "text_chars": len(dm["text"]),
            "text_sha256": hashlib.sha256(dm["text"].encode("utf-8")).hexdigest(),
            "username": dm["username"], "icon_emoji": dm["icon_emoji"]}


def _dm_refused(svc: ServicePrincipal, details: dict, code: str) -> None:
    try:
        audit.log(None, svc.actor_id, f"{svc.name} (service)",
                  "service_dm_refused", {**details, "code": code})
    except Exception:
        log.exception("could not write the service_dm_refused row")


def _dm_failed(svc: ServicePrincipal, details: dict, error: str) -> None:
    try:
        audit.log(None, svc.actor_id, f"{svc.name} (service)",
                  "service_dm_failed", {**details, "error": error})
    except Exception:
        log.exception("could not write the service_dm_failed row")


def _dm_reserve(svc: ServicePrincipal, details: dict, limit: int) -> int | None:
    """Write the `service_dm` row, unless the service is at its limit. Returns
    the count before this row, or None at the limit.

    The row comes before the send. So the limit counts attempts, and it holds
    when two calls race. The lock and the count use the service name, because
    two live keys of one service share the limit."""
    with db.transaction() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                    (f"service-dm:{svc.name}",))
        cur.execute(
            "SELECT count(*) AS n FROM audit_log "
            " WHERE actor_slack_id = %s AND action = 'service_dm' "
            "   AND created_at > NOW() - interval '1 hour'", (svc.actor_id,))
        count = int(cur.fetchone()["n"])
        if count >= limit:
            return None
        audit.log_in(cur, None, svc.actor_id, f"{svc.name} (service)",
                     "service_dm", details)
    return count


def _dm_send(dm: dict) -> None:
    # A recipient of a key is a Slack user id: service_keys checks it when the
    # key is created. The check is here too, because a local account has no
    # Slack user and Slack answers user_not_found for it.
    if not local_users.has_slack(dm["to"]):
        raise ValueError("the recipient has no Slack user")
    client = slack_client.make(token=cfg.ENV.slack_bot_token, timeout=10)
    opened = client.conversations_open(users=dm["to"])
    extra = {k: dm[k] for k in ("username", "icon_emoji") if dm[k] is not None}
    client.chat_postMessage(channel=opened["channel"]["id"], text=dm["text"],
                            unfurl_links=False, **extra)


@router.post("/dm")
def service_send_dm(request: Request,
                    svc: ServicePrincipal = Depends(require_service(DM)),
                    raw: bytes = Depends(_raw_body)):
    """Send a Slack DM to one of the fixed recipients of the key."""
    try:
        dm = _dm_fields(svc, raw)
    except Refused as e:
        raise _http(e) from e
    details = _dm_details(svc, request, dm)
    if dm["to"] not in svc.dm_recipients:
        _dm_refused(svc, details, "recipient_not_allowed")
        raise deps._error(403, "recipient_not_allowed",
                          "Refused: this key cannot DM that user. Use a recipient "
                          "of the key.")
    if not getattr(cfg.ENV, "slack_enabled", True):
        raise deps._error(503, "slack_unavailable",
                          "Refused: Slack is off on this QueryHub. Use another "
                          "way to send the message.")
    limit = cfg.get_int("service_dm_max_per_hour", 30)
    count = _dm_reserve(svc, details, limit)
    if count is None:
        _dm_refused(svc, details, "rate_limited")
        # Not an HTTPException: the app's handler drops its headers.
        return JSONResponse(
            status_code=429, headers={"Retry-After": "3600"},
            content={"error": {
                "code": "rate_limited",
                "message": "Refused: this service sent too many DMs in the last "
                           "hour. Try again later."}})

    try:
        from slack_sdk.errors import SlackApiError
    except ImportError:  # the no-Slack profile
        class SlackApiError(Exception):  # type: ignore[no-redef]
            pass

    # No traceback and no exception text in a log line: either can hold the
    # token or the message.
    try:
        _dm_send(dm)
    except SlackApiError as e:
        slack_code = str(e.response.get("error") or "unknown_error")
        _dm_failed(svc, details, slack_code)
        log.warning("service DM by %s refused by Slack: %s", svc.actor_id, slack_code)
        raise deps._error(502, "slack_refused",
                          f"Slack refused the message: {slack_code}. Check the "
                          "recipient.") from None
    except Exception as e:
        _dm_failed(svc, details, type(e).__name__)
        log.warning("service DM by %s not sent: %s", svc.actor_id, type(e).__name__)
        raise deps._error(503, "slack_unavailable",
                          "Slack did not take the message. Try again later.") from None
    log.info("service DM sent by %s to %s", svc.actor_id, dm["to"])
    return {"sent": True, "to": dm["to"],
            "remainingThisHour": max(limit - count - 1, 0)}
