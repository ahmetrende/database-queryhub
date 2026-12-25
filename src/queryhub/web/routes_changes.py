"""Change requests of a Jr DBA on the web (admin_changes.py).

    GET  /admin/change-requests                  the list
    POST /admin/change-requests                  ask (a Jr DBA)
    POST /admin/change-requests/{id}/decision    approve or deny (a super-admin)
    POST /admin/change-requests/{id}/withdraw    the requester takes it back

The page sends the call that it could not make: the method, the path and the
body. `_resolve` finds the route function of that call in `routes_admin` and
checks the body with the model of the route. An approval calls the function.
"""
from __future__ import annotations

import inspect
import logging
import typing
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import unquote

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field, ValidationError

from .. import admin_changes as changes
from .. import config as cfg
from .. import admins, db, grants, jr_dba, targets
from . import admin, config_admin, deps, mapping, routes_admin

log = logging.getLogger(__name__)

PREFIX = "/api/admin"
router = APIRouter(prefix=PREFIX, dependencies=[Depends(deps.block_pw_gate)])


class AskIn(BaseModel):
    method: str
    path: str = Field(max_length=500)       # below /api, as the page calls it
    body: dict | None = None
    reason: str = ""

    model_config = {"extra": "forbid"}


class DecideIn(BaseModel):
    approve: bool
    note: str | None = Field(default=None, max_length=changes.REASON_MAX)


def _refusal(e: changes.Refused) -> HTTPException:
    return deps._error(e.status, e.code, e.message)


# ---- from a stored call to a route function -----------------------------------

@dataclass(frozen=True)
class Call:
    rule: tuple[str, str]
    fn: Callable[..., Any]
    params: dict[str, Any]
    body_name: str | None
    model: Any

    def run(self, claims: dict):
        kwargs = dict(self.params)
        if self.body_name:
            kwargs[self.body_name] = self.model
        return self.fn(**kwargs, claims=claims)


def listed_route(method: str, template: str) -> bool:
    """Whether a person can ask for this route. `template` is the full path of
    the route, such as `/api/admin/roles/{role_id}`."""
    return (method.upper(), template.removeprefix(PREFIX)) in changes.ROUTES


def _body_type(hint):
    """The model in `Model` or `Model | None`, else None."""
    for t in typing.get_args(hint) or (hint,):
        if isinstance(t, type) and issubclass(t, BaseModel):
            return t
    return None


def _resolve(method: str, path: str, body: dict | None) -> Call:
    """The route function of a call, with checked values. Refuses a call that
    is not in `admin_changes.ROUTES` or whose body the route would refuse."""
    method = method.upper()
    full = PREFIX + path.removeprefix("/admin")
    for route in routes_admin.router.routes:
        if not isinstance(route, APIRoute) or method not in (route.methods or ()):
            continue
        found = route.path_regex.match(full)
        if not found:
            continue
        if not path.startswith("/admin/") or not listed_route(method, route.path):
            break
        hints = typing.get_type_hints(route.endpoint)
        params: dict[str, Any] = {}
        body_name = model = None
        for name in inspect.signature(route.endpoint).parameters:
            if name == "claims":
                continue
            if name in found.groupdict():
                raw = unquote(found.group(name))
                try:
                    params[name] = int(raw) if hints[name] is int else raw
                except ValueError:
                    raise changes.Refused(400, "bad_request", f"{name} is not a number.")
                continue
            kind = _body_type(hints[name])
            if kind is None:        # a parameter that a stored call cannot carry
                raise changes.Refused(400, "not_askable", "This change cannot be requested.")
            body_name = name
            if body is None and type(None) in typing.get_args(hints[name]):
                continue
            try:
                model = kind.model_validate(body or {})
            except ValidationError as e:
                first = e.errors()[0]
                where = ".".join(str(x) for x in first.get("loc", ()))
                raise changes.Refused(400, "validation", f"{where}: {first.get('msg')}")
        if getattr(model, "dryRun", False):
            raise changes.Refused(400, "bad_request", "A preview needs no request.")
        return Call((method, route.path.removeprefix(PREFIX)), route.endpoint,
                    params, body_name, model)
    raise changes.Refused(400, "not_askable",
                          "This change cannot be requested. Ask a super-admin.")


# ---- what the change touches ----------------------------------------------------

_PERSON_SQL = ("(SELECT i.external_id FROM principal_identity i "
               "  WHERE i.principal_id = {col} AND i.provider = 'slack' "
               "    AND NOT i.is_deleted LIMIT 1)")


def _row_subject(sql: str, value) -> tuple[str | None, int | None]:
    row = db.fetch_one(sql, (value,))
    if row is None:
        raise changes.Refused(404, "not_found", "This row does not exist any more.")
    return row["person"], row.get("team_id")


def _team_named(name: str | None) -> int:
    team = routes_admin._resolve_team(name)
    if team is None:
        raise changes.Refused(404, "not_found", f"No team named '{name}'.")
    return team["id"]


def _touched(call: Call) -> tuple[set[str], set[int], set[int]]:
    """(people, teams, connections) that the call changes."""
    path, p, b = call.rule[1], call.params, call.model
    people: set[str] = set()
    team_ids: set[int] = set()
    conns: set[int] = set()

    def subject(kind: str | None, names) -> None:
        for n in names:
            if (kind or "user").lower() == "team":
                team_ids.add(_team_named(n))
            else:
                people.add(n)

    def found(pair) -> None:
        if pair[0]:
            people.add(pair[0])
        if pair[1]:
            team_ids.add(pair[1])

    aliases: list[str | None] = []
    if path == "/grants":
        subject(b.subjectType, [x for x in (b.subjects or [b.subject]) if x])
        aliases = [b.connectionId]
    elif path == "/grants/{gid}":
        parsed = routes_admin._parse_grant_id(p["gid"])
        if parsed is None or (parsed["kind"] == "t" and not parsed["subject"].isdigit()):
            raise changes.Refused(400, "bad_request", "Bad grant id.")
        if parsed["kind"] == "t":
            team_ids.add(int(parsed["subject"]))
        else:
            people.add(parsed["subject"])
        conns.add(parsed["target_id"])
    elif path == "/grants/fleet":
        subject(b.subjectType, [b.subject])
    elif path == "/grants/fleet/{gid}":
        found(_row_subject("SELECT g.team_id, " + _PERSON_SQL.format(col="g.principal_id")
                           + " AS person FROM access_grant g WHERE g.id = %s", p["gid"]))
    elif path == "/teams":
        people |= set(b.members or [])
    elif path == "/teams/{team_id}":
        now = changes.team_people(p["team_id"])
        # A delete takes the access of every member. An edit touches the
        # people who join or leave.
        people |= now if b is None else now ^ set(b.members or [])
    elif path == "/people":
        people.add((b.principal or "").strip())
        aliases = [g.connectionId for g in b.grants or []]
    elif path.startswith("/people/"):
        people.add(p["slack_id"])
    elif path == "/auto-grants":
        people.add(b.user)
        aliases = [b.connectionId]
    elif path == "/auto-grants/bulk":
        subject(b.subjectType, [b.subject])
        aliases = [t.connectionId for t in b.targets]
    elif path == "/auto-grants/{grant_id}":
        gid = p["grant_id"]
        raw = gid.removeprefix("ag:")
        if not raw.isdigit():
            raise changes.Refused(400, "bad_request", "Bad auto-grant id.")
        found(_row_subject(
            "SELECT g.team_id, " + _PERSON_SQL.format(col="g.principal_id")
            + " AS person FROM access_grant g WHERE g.id = %s" if gid.startswith("ag:")
            else "SELECT slack_user_id AS person FROM auto_approve_grants WHERE id = %s",
            int(raw)))
    elif path == "/scopes":
        people.add(b.admin)
    elif path == "/scopes/{admin_id}":
        people.add(p["admin_id"])
    elif path == "/roles":
        people.add(b.subject)
    elif path == "/roles/{role_id}":
        found(_row_subject("SELECT NULL::int AS team_id, "
                           + _PERSON_SQL.format(col="ra.principal_id")
                           + " AS person FROM role_assignment ra WHERE ra.id = %s",
                           p["role_id"]))
    elif path != "/config":
        # A new entry in ROUTES needs its own branch here.
        raise changes.Refused(400, "not_askable", "This change cannot be requested.")
    for alias in aliases:
        tid = routes_admin._target_id_of(alias)
        if tid is None:
            raise changes.Refused(404, "not_found", f"Unknown connection '{alias}'.")
        conns.add(tid)
    return people, team_ids, conns


def _check_settings(body) -> None:
    """Every key must be open for requests, and every value must be one that a
    save would write. A save skips a bad value without a word, so an approval
    could look done and change nothing."""
    asked = body.changes or {}
    if not asked:
        raise changes.Refused(400, "bad_request", "Name at least one setting.")
    now = {r["key"]: r["value"] for r in db.fetch_all("SELECT key, value FROM bot_config")}
    for key, raw in asked.items():
        if not changes.requestable_setting(key, config_admin._TYPES):
            raise changes.Refused(403, "closed_setting",
                                  f"Refused: only a super-admin changes {key}.")
        if key not in now:
            raise changes.Refused(400, "bad_request", f"There is no setting {key}.")
        kind = config_admin._kind(key, now[key])
        value = config_admin._coerce(raw, kind, now[key], key=key)
        if value is None:
            raise changes.Refused(400, "bad_request", f"The value of {key} is not valid.")
        if value == now[key]:
            raise changes.Refused(400, "bad_request", f"{key} has this value already.")


def _check(call: Call, requester: str) -> None:
    """Rule 3 of admin_changes.py, on the state of now."""
    if call.rule[1] == "/config":
        _check_settings(call.model)
        return
    people, team_ids, conns = _touched(call)
    for tid in team_ids:
        people |= changes.team_people(tid)
    changes.check_people(requester, people)
    if conns & set(grants.control_plane_target_ids()):
        raise changes.Refused(403, "forbidden",
                              "Refused: that connection is the bot's own database.")


# ---- how the change reads ---------------------------------------------------------

def _names(people: set[str], team_ids: set[int]) -> list[str]:
    """`Name (id)` for each person, and the name of each team."""
    out = []
    if people:
        rows = db.fetch_all(
            "SELECT slack_user_id AS id, name FROM requesters WHERE slack_user_id = ANY(%s) "
            "UNION SELECT slack_user_id, name FROM admins WHERE slack_user_id = ANY(%s)",
            (sorted(people), sorted(people)))
        by_id = {r["id"]: r["name"] for r in rows if r["name"]}
        out += [f"{by_id[x]} ({x})" if x in by_id else x for x in sorted(people)]
    if team_ids:
        table, name = (("team", "COALESCE(display_name, name)")
                       if routes_admin.teams_mod.use_v2() else ("teams", "name"))
        rows = db.fetch_all(f"SELECT id, {name} AS name FROM {table} WHERE id = ANY(%s)",
                            (sorted(team_ids),))
        out += [f"Team {r['name']}" for r in rows]
    return out


def _say(value) -> str:
    if value is None:
        return "none"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (list, tuple)):
        return ", ".join(_say(v) for v in value) or "none"
    if isinstance(value, dict):
        # A connection with no database named means all of them.
        wide = ("connectionId" in value and not value.get("databaseId")
                and value.get("databases") in (None, [], ["*"]))
        return ", ".join([f"{k} {_say(v)}" for k, v in value.items()
                          if v is not None and not (wide and k == "databases")]
                         + (["every database"] if wide else []))
    return str(value)


# Empty in these fields is the widest choice, not "nothing". The person who
# decides must read it, also when the client leaves the field out.
_WIDE = {"databases": "every database", "databaseId": "every database",
         "connections": "every connection", "scopeTeamId": "every team",
         "scopeTargetId": "every connection", "maxTier": "no limit",
         "expiresAt": "no end", "validUntil": "no end"}
# The fields that a new row gets when the call does not name them.
_LEFT_OUT = {
    "/grants": ("databases", "expiresAt"),
    "/grants/fleet": ("expiresAt",),
    "/auto-grants": ("databaseId",),
    "/people/{slack_id}/row-limit": ("expiresAt",),
    "/scopes": ("connections", "expiresAt"),
    "/scopes/{admin_id}": ("connections", "expiresAt"),
    "/roles": ("scopeTeamId", "scopeTargetId", "maxTier", "validUntil"),
}


def _sent_lines(call: Call) -> list[tuple[str, str]]:
    """Every field of the call, and the wide defaults that it does not name."""
    # `Who` names these people already.
    skip = {"subject", "subjects", "user", "admin", "principal", "members", "dryRun"}
    sent = call.model.model_dump(mode="json", exclude_unset=True)
    if call.rule[0] != "PATCH":
        for key in _LEFT_OUT.get(call.rule[1], ()):
            if key not in sent:
                # A scope keeps the end that it has when the call names none.
                kept = key == "expiresAt" and call.rule[1].startswith("/scopes")
                sent[key] = "the end that it has now, or no end" if kept else None
    if call.rule[1] == "/grants":
        one = sent.pop("databaseId", None)
        sent["databases"] = sent.get("databases") or ([one] if one else None)
    return [(k, _WIDE[k] if k in _WIDE and v in (None, [], ["*"], "") else _say(v))
            for k, v in sent.items() if k not in skip]


def _current_row(call: Call) -> list[tuple[str, str]]:
    """What a change of an existing row starts from. The path holds an id only."""
    path, p = call.rule[1], call.params
    if path == "/roles/{role_id}":
        r = db.fetch_one("SELECT ra.role, ra.max_tier, ra.valid_until, ts.alias, t.name AS team "
                         "  FROM role_assignment ra "
                         "  LEFT JOIN target_servers ts ON ts.id = ra.scope_target_id "
                         "  LEFT JOIN team t ON t.id = ra.scope_team_id "
                         " WHERE ra.id = %s", (p["role_id"],))
    elif path == "/auto-grants/{grant_id}" and not p["grant_id"].startswith("ag:"):
        r = db.fetch_one("SELECT g.max_tier, ts.alias, g.database_name AS database, "
                         "       g.expires_at AS valid_until "
                         "  FROM auto_approve_grants g "
                         "  LEFT JOIN target_servers ts ON ts.id = g.target_server_id "
                         " WHERE g.id = %s", (int(p["grant_id"]),))
    elif path in ("/auto-grants/{grant_id}", "/grants/fleet/{gid}"):
        gid = str(p.get("grant_id") or p.get("gid")).removeprefix("ag:")
        r = db.fetch_one("SELECT g.tier AS max_tier, ts.alias, g.database_name AS database, "
                         "       g.all_targets AS every_server, g.valid_until "
                         "  FROM access_grant g "
                         "  LEFT JOIN target_servers ts ON ts.id = g.target_id "
                         " WHERE g.id = %s", (int(gid),))
    elif path == "/grants/{gid}":
        parsed = routes_admin._parse_grant_id(p["gid"]) or {}
        t = targets.get(parsed["target_id"]) if parsed else None
        return [("Connection", t.alias)] if t else []
    elif path == "/teams/{team_id}":
        r = routes_admin._team_for_write(p["team_id"])
        return [("Team", (r.get("display_name") or r["name"]))] if r else []
    else:
        return []
    label = {"role": "Role", "max_tier": "Tier now", "valid_until": "Ends now",
             "alias": "Connection", "team": "For team", "database": "Database",
             "every_server": "Every server"}
    return [(label[k], _say(v)) for k, v in (r or {}).items() if v is not None]


def _describe(call: Call) -> list[tuple[str, str]]:
    """The change in lines for the person who decides: who, what exists now,
    and every field that the request sends."""
    if call.rule[1] == "/config":
        now = {r["key"]: r["value"]
               for r in db.fetch_all("SELECT key, value FROM bot_config")}
        return [(k, f"{now.get(k)} → {_say(v)}") for k, v in call.model.changes.items()]
    people, team_ids, _ = _touched(call)
    lines: list[tuple[str, str]] = []
    if call.rule == ("PUT", "/teams/{team_id}"):
        now_in, want = changes.team_people(call.params["team_id"]), set(call.model.members or [])
        for label, group in (("Joins", want - now_in), ("Leaves", now_in - want)):
            if group:
                lines.append((label, ", ".join(_names(group, set()))))
    elif people or team_ids:
        lines.append(("Who", ", ".join(_names(people, team_ids))))
    lines += _current_row(call)
    if call.model is not None:
        lines += _sent_lines(call)
    return lines


def _lines(row: dict) -> list[tuple[str, str]]:
    """`_describe` for a stored row. A row that does not resolve any more, such
    as a role that is gone, shows its call."""
    try:
        return _describe(_resolve(row["method"], row["path"], row["body"]))
    except changes.Refused as e:
        return [("Call", f"{row['method']} {row['path']}"), ("Now", e.message)]


def _view(row: dict, uid: str, *, lines: bool = True) -> dict:
    return {"id": str(row["id"]), "title": row["title"], "reason": row["reason"],
            "requester": {"slackId": row["requester_id"], "name": row["requester_name"]},
            "status": ("expired" if row["status"] == "pending" and row["too_old"]
                       else row["status"]),
            "mine": row["requester_id"] == uid,
            "createdAt": mapping.iso(row["created_at"]),
            "decidedBy": row["decided_name"] or row["decided_by"],
            "decidedAt": mapping.iso(row["decided_at"]),
            "note": row["decision_note"], "error": row["error"],
            "lines": [{"label": k, "value": v} for k, v in _lines(row)] if lines else []}


def _tell(tasks: BackgroundTasks, row: dict) -> None:
    from .routes_queries import _bot_client
    lines = _lines(row)
    tasks.add_task(lambda: changes.tell(_bot_client(), changes.get(row["id"]) or row, lines))


# ---- routes -------------------------------------------------------------------------

@router.get("/change-requests")
def list_changes(claims: dict = Depends(deps.current_user)):
    """A super-admin sees every request. A Jr DBA sees their own."""
    uid = admin.require_admin(claims, "read")
    rows = changes.listed(None if admins.is_super_admin(uid) else uid)
    return {"requests": [_view(r, uid, lines=r["status"] == "pending") for r in rows],
            "validDays": changes.VALID_DAYS}


@router.post("/change-requests", status_code=201)
def ask_change(body: AskIn, tasks: BackgroundTasks,
               claims: dict = Depends(deps.current_user)):
    uid = admin.require_admin(claims, "read")
    if not jr_dba.is_jr(uid):
        raise deps._error(400, "not_needed", "You can make this change yourself.")
    try:
        call = _resolve(body.method, body.path, body.body)
        _check(call, uid)
        row = changes.ask(uid, claims.get("name"), method=call.rule[0], path=body.path,
                          body=body.body, title=changes.ROUTES[call.rule],
                          reason=body.reason)
    except changes.Refused as e:
        raise _refusal(e)
    _tell(tasks, row)
    return {"request": _view(row, uid)}


@router.post("/change-requests/{request_id}/withdraw")
def withdraw_change(request_id: int, tasks: BackgroundTasks,
                    claims: dict = Depends(deps.current_user)):
    uid = admin.require_admin(claims, "read")
    try:
        row = changes.withdraw(request_id, uid, claims.get("name"))
    except changes.Refused as e:
        raise _refusal(e)
    _tell(tasks, row)
    return {"request": _view(row, uid)}


@router.post("/change-requests/{request_id}/decision")
def decide_change(request_id: int, body: DecideIn, tasks: BackgroundTasks,
                  claims: dict = Depends(deps.current_user)):
    """Approve or deny. An approval runs the change at once, as the caller. The
    answer has `status`: applied, failed (with `error`) or denied."""
    uid = admin.require_admin(claims, "access")
    name = claims.get("name")
    try:
        row = changes.check_decider(changes.get(request_id), uid)
        call = None
        if body.approve:
            changes.check_still_valid(row)
            call = _resolve(row["method"], row["path"], row["body"])
            _check(call, row["requester_id"])
        lines = _lines(row)         # read before the change, so it says "from"
        row = changes.claim(row, uid, name, approve=body.approve, note=body.note)
    except changes.Refused as e:
        raise _refusal(e)
    if call is not None:
        error = None
        try:
            call.run(claims)
        except HTTPException as e:
            error = (e.detail.get("message") if isinstance(e.detail, dict)
                     else str(e.detail)) or "The change was refused."
        except Exception:
            log.exception("change request %s failed", request_id)
            error = "Internal error. The log of the web service has the details."
        row = changes.finish(row, uid, name, error)
        cfg.invalidate_cache()
    from .routes_queries import _bot_client
    tasks.add_task(lambda: changes.tell(_bot_client(), row, lines))
    return {"request": _view(row, uid, lines=False)}
