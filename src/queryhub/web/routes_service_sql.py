"""The SQL routes of the service door: `/api/service/v1/sql`.

An operator tool on a host sends one SQL change with a service key that has the
scope `sql:write`. `service_sql` holds the rules and the run. docs/AUTH.md
section 10.11 has the whole flow.

After the gate, each route makes these checks in this order:

1. `service_sql_mode` is not off: else 403 `service_sql_disabled`. An apply
   needs the mode `on`.
2. The address of the TCP connection is in `service_sql_allowed_sources`: else
   403 `source_not_allowed`. The route does not read X-Forwarded-For, and it
   refuses a call that carries one: behind a proxy, each caller has the address
   of the proxy.

No route here uses `deps.current_user`: tests/test_service_door.py proves it.
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Request

from .. import audit, service_sql
from ..service_keys import SQL_SCOPE, ServicePrincipal
from ..service_writes import Refused
from .routes_service import _BAD_JSON, _bad, _http, _no_control, _parse, _raw_body, audit_details
from .service_auth import require_service

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/service/v1/sql")

_FIELDS = frozenset({"connection", "database", "sql", "client"})
#: What the tool says about its caller. QueryHub cannot check it, so the audit
#: row keeps it under `claimed`.
_CLIENT_FIELDS = {"osUser": "os_user", "claudeSession": "claude_session", "cwd": "cwd"}
_NAME_MAX = 128
_CLAIM_MAX = 300
_FORWARDED = ("x-forwarded-for", "forwarded", "x-real-ip")


def _peer(request: Request) -> str | None:
    return request.client.host if request.client else None


def _open(request: Request, *, apply: bool = False) -> None:
    """The mode and the source, or Refused."""
    mode = service_sql.mode()
    if mode == "off":
        raise Refused(403, "service_sql_disabled",
                      "Refused: SQL through the service door is off. An operator "
                      "sets service_sql_mode to try.")
    if apply and mode != "on":
        raise Refused(403, "service_sql_disabled",
                      "Refused: this QueryHub accepts SQL tries only. An operator "
                      "sets service_sql_mode to on.")
    if (any(h in request.headers for h in _FORWARDED)
            or not service_sql.source_allowed(_peer(request))):
        raise Refused(403, "source_not_allowed",
                      "Refused: this address cannot send SQL. An operator adds it "
                      "to service_sql_allowed_sources.")


def _refused(svc: ServicePrincipal, request: Request, details: dict,
             e: Refused) -> None:
    """The audit row of a refusal by a rule or a limit. A bad body leaves none.
    `route` in the details says which call it was."""
    if e.status not in (403, 409, 429):
        return
    try:
        audit.log(None, svc.actor_id, f"{svc.name} (service)", "opsql_refused",
                  {**audit_details(svc, request, None), "source": _peer(request),
                   **details, "code": e.code})
    except Exception:
        log.exception("could not write the opsql_refused row")


def _word(body: dict, name: str, max_len: int) -> str:
    v = body.get(name)
    if not isinstance(v, str) or not v.strip() or len(v) > max_len or not _no_control(v):
        raise _bad(f"{name} must be 1 to {max_len} characters, with no control "
                   "characters.")
    return v.strip()


def _body(raw: bytes) -> tuple[str, str | None, str, dict]:
    """The checked body: connection, database, SQL and the claimed caller."""
    body = _parse(raw)
    if body is _BAD_JSON:
        raise _bad("The body is not valid JSON.")
    if not isinstance(body, dict):
        raise _bad("The body must be a JSON object.")
    unknown = sorted(set(body) - _FIELDS)
    if unknown:
        raise _bad(f"Unknown field: {unknown[0]}.")
    connection = _word(body, "connection", _NAME_MAX)
    database = None if body.get("database") is None else _word(body, "database", _NAME_MAX)
    sql = body.get("sql")
    if not isinstance(sql, str) or not sql.strip():
        raise _bad("sql is required.")
    if len(sql) > service_sql.SQL_MAX_CHARS:
        raise _bad(f"sql is longer than {service_sql.SQL_MAX_CHARS} characters.")
    try:
        sql.encode("utf-8")
    except UnicodeEncodeError:
        raise _bad("sql is not valid Unicode.") from None
    client = body.get("client")
    if client is None:
        client = {}
    if not isinstance(client, dict) or set(client) - set(_CLIENT_FIELDS):
        raise _bad("client must be an object with osUser, claudeSession and cwd.")
    claimed = {_CLIENT_FIELDS[k]: _word(client, k, _CLAIM_MAX)
               for k in client if client[k] is not None}
    return connection, database, sql, claimed


@router.get("/connections")
def service_sql_connections(request: Request,
                            svc: ServicePrincipal = Depends(require_service(SQL_SCOPE))):
    """The connections that take SQL here, with their default database. No
    host, port or user name is in the answer."""
    try:
        _open(request)
    except Refused as e:
        _refused(svc, request, {"route": "connections"}, e)
        raise _http(e) from e
    return {"connections": service_sql.connections()}


def _prepare(svc: ServicePrincipal, request: Request, raw: bytes,
             details: dict) -> tuple[dict, str, service_sql.Plan]:
    """The connection, the database and the checked SQL of a call. `details`
    gets what the audit row needs, also when a later check refuses."""
    connection, database, sql, claimed = _body(raw)
    details.update(connection=connection, database=database, claimed=claimed)
    target = service_sql.find_target(connection)
    database = database or target["default_database"]
    plan = service_sql.plan(sql)
    details.update(target_id=target["id"], connection=target["alias"],
                   database=database, sql=plan.masked, role=target["super_ddl_role"],
                   autocommit=plan.autocommit)
    return target, database, plan


def _where(target: dict, database: str) -> dict:
    return {"connection": target["alias"], "database": database,
            "role": f"{target['username_ddl']} -> {target['super_ddl_role']}"}


@router.post("/try", status_code=201)
def service_sql_try(request: Request,
                    svc: ServicePrincipal = Depends(require_service(SQL_SCOPE)),
                    raw: bytes = Depends(_raw_body)):
    """Run the SQL, show its effect and roll it back."""
    details: dict = {"route": "try"}
    try:
        _open(request)
        target, database, plan = _prepare(svc, request, raw, details)
        details["ran"] = not plan.only_shown
        result = service_sql.try_sql(
            svc, target, database, plan,
            {**audit_details(svc, request, None), "source": _peer(request), **details})
    except Refused as e:
        _refused(svc, request, details, e)
        raise _http(e) from e
    except service_sql.RunFailed as e:
        raise _http(Refused(422, "sql_failed", e.message, statement=e.statement,
                            sqlstate=e.sqlstate)) from e
    log.info("service SQL try %s by %s on target %s", result["runId"], svc.actor_id,
             target["id"])
    return {**_where(target, database), **result}


@router.post("/apply", status_code=202)
def service_sql_apply(request: Request,
                      svc: ServicePrincipal = Depends(require_service(SQL_SCOPE)),
                      raw: bytes = Depends(_raw_body)):
    """Run the SQL of an open try for real. The body is the body of the try.

    The answer comes before the SQL ends. `GET /sql/runs/{id}` has the end."""
    details: dict = {"route": "apply"}
    try:
        _open(request, apply=True)
        target, database, plan = _prepare(svc, request, raw, details)
        run_id = service_sql.start_apply(
            svc, target, database, plan,
            {**audit_details(svc, request, None), "source": _peer(request), **details})
    except Refused as e:
        _refused(svc, request, details, e)
        raise _http(e) from e
    log.info("service SQL apply %s by %s on target %s", run_id, svc.actor_id,
             target["id"])
    return {**_where(target, database), "runId": run_id, "status": "running",
            "autocommit": plan.autocommit, "sql": plan.masked}


@router.get("/runs/{run_id}")
def service_sql_run(run_id: int, request: Request,
                    svc: ServicePrincipal = Depends(require_service(SQL_SCOPE))):
    """The state of one try or apply of this service."""
    try:
        _open(request)
        state = service_sql.run_state(svc, run_id) if 0 < run_id < 2**63 else None
        if state is None:
            raise Refused(404, "not_found", "Refused: this service has no such run.")
    except Refused as e:
        _refused(svc, request, {"route": "runs"}, e)
        raise _http(e) from e
    return state
