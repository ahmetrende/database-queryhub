"""Emergency mode of a Jr DBA on the web (emergency.py).

The person opens, extends and closes their own session. A super-admin sees
every session and closes any. An open or an extension needs a session that
signed in with SSO: a program can send a password, and only a person may start
an hour of production writes with no approval.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from .. import emergency, jr_dba
from . import admin, deps, mapping

router = APIRouter(prefix="/api", dependencies=[Depends(deps.block_pw_gate)])

_STATUS = {"not_found": 404, "already_open": 409, "extended_already": 409,
           "not_open": 409, "day_limit": 409, "reason_too_short": 400}


class ReasonIn(BaseModel):
    reason: str = Field(default="", max_length=1000)


def _refusal(e: emergency.Refused):
    return deps._error(_STATUS.get(e.code, 403), e.code, e.message)


def _view(s: dict | None) -> dict | None:
    if s is None:
        return None
    return {"id": str(s["id"]), "person": {"slackId": s["principal_id"],
                                           "name": s["principal_name"]},
            "reason": s["reason"], "openedAt": mapping.iso(s["opened_at"]),
            "endsAt": mapping.iso(s["ends_at"]),
            "extendedAt": mapping.iso(s["extended_at"]),
            "extensionReason": s["extension_reason"],
            "closedAt": mapping.iso(s["closed_at"]), "closeReason": s["close_reason"]}


def _require_sso(claims: dict) -> str:
    deps.require_whitelisted(claims)
    if not deps.signed_in_with_sso(claims):
        raise deps._error(403, "emergency_sso_only",
                          "Sign in with the company SSO to use emergency mode.")
    return claims["sub"]


@router.get("/emergency")
def my_emergency(claims: dict = Depends(deps.current_user)):
    """What the caller can do. `available` is false for everybody who is not a
    Jr DBA, and while the switch is off."""
    deps.require_whitelisted(claims)
    uid = claims["sub"]
    if not jr_dba.is_jr(uid):
        return {"available": False, "canOpen": False, "session": None}
    on = emergency.enabled()
    return {"available": on, "canOpen": on and deps.signed_in_with_sso(claims),
            "session": _view(emergency.current(uid)) if on else None}


@router.post("/emergency", status_code=201)
def open_emergency(body: ReasonIn, claims: dict = Depends(deps.current_user)):
    uid = _require_sso(claims)
    try:
        return {"session": _view(emergency.open_session(uid, claims.get("name"), body.reason))}
    except emergency.Refused as e:
        raise _refusal(e)


@router.post("/emergency/extend")
def extend_emergency(body: ReasonIn, claims: dict = Depends(deps.current_user)):
    uid = _require_sso(claims)
    try:
        return {"session": _view(emergency.extend(uid, claims.get("name"), body.reason))}
    except emergency.Refused as e:
        raise _refusal(e)


@router.post("/emergency/close")
def close_emergency(claims: dict = Depends(deps.current_user)):
    """The person closes their own session. Any sign-in may do it: a close only
    takes power away."""
    deps.require_whitelisted(claims)
    uid = claims["sub"]
    session = emergency.current(uid)
    if session is None:
        raise deps._error(409, "not_open", "No emergency session is open.")
    emergency.close(session["id"], uid, claims.get("name"))
    return {"session": None}


@router.get("/admin/emergency")
def admin_emergency(claims: dict = Depends(deps.current_user)):
    """The newest sessions, the open ones first."""
    admin.require_admin(claims, "access")
    rows = emergency.recent()
    return {"enabled": emergency.enabled(),
            "sessions": [{**(_view(r) or {}), "open": bool(r["is_open"]),
                          "requests": r["requests"]}
                         for r in sorted(rows, key=lambda r: not r["is_open"])]}


@router.post("/admin/emergency/{session_id}/close")
def admin_close_emergency(session_id: int, claims: dict = Depends(deps.current_user)):
    uid = admin.require_admin(claims, "access")
    try:
        closed = emergency.close(session_id, uid, claims.get("name"))
    except emergency.Refused as e:
        raise _refusal(e)
    if not closed:
        raise deps._error(409, "conflict", "This emergency session is closed already.")
    return {"closed": True}
