"""The service door: `/api/service/v1`, read routes.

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

This release has read routes only. `access:write` is for a later release.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Request

from .. import audit, db, db_scope, grants, targets
from ..service_keys import ServicePrincipal
from . import deps, request_id, routes_admin
from .service_auth import require_service

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/service/v1")

READ = "access:read"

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
    """
    rows = _connection_rows()
    control = grants.control_plane_target_ids()
    catalog = db_scope.catalog_databases_map([r["id"] for r in rows])
    out = []
    for r in rows:
        replica = r.get("replica_of") is not None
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
        })
    return {"connections": out}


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
