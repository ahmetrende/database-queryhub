"""The service door (/api/service/v1): its gate, its keys and its read routes.

Three properties, each proved for every route on the router, so a new route is
covered the day it is added:

1. Structural: each route carries a `require_service(scope)` gate, and no route
   depends on `deps.current_user`. A session or a portal assertion therefore
   never opens a service route.
2. Behavioural: through the real app, a missing or wrong key gets 401, a closed
   door gets 403 `service_door_closed`, a key without the scope gets 403
   `scope_missing`, and a request with an identity assertion gets 401.
3. The other way round: a service key on an `/api/admin` route gets 401.
"""
import hashlib
import logging
import re
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import pytest
from starlette.testclient import TestClient

from queryhub import config as cfg
from queryhub import db, service_keys
from queryhub.web import app as web_app
from queryhub.web import deps, routes_admin, routes_service, routes_service_sql, service_auth, sessions

KEY = "qhs_1a2b3c4d_" + "A" * 43
WRONG = "qhs_1a2b3c4d_" + "B" * 43


def _routes():
    for route in [*routes_service.router.routes, *routes_service_sql.router.routes]:
        methods = sorted(getattr(route, "methods", set()) - {"HEAD", "OPTIONS"})
        yield route.path, methods, route


def _calls(dependant):
    """Every dependency callable in a route's dependency tree."""
    for d in dependant.dependencies:
        yield d.call
        yield from _calls(d)


def _gate_scopes(route) -> list[str]:
    return [getattr(c, service_auth.SCOPE_ATTR) for c in _calls(route.dependant)
            if hasattr(c, service_auth.SCOPE_ATTR)]


# ---- 1. structural --------------------------------------------------------

def test_the_router_has_the_read_routes():
    """Guard the guard: an empty router would make every check below pass."""
    paths = {p for p, _, _ in _routes()}
    assert paths >= {"/api/service/v1/connections",
                     "/api/service/v1/people/{principal}/effective-access",
                     "/api/service/v1/people/{principal}/grants",
                     "/api/service/v1/people/{principal}/auto-approve",
                     "/api/service/v1/teams"}


@pytest.mark.parametrize("path,methods,route", list(_routes()),
                         ids=[f"{m[0]} {p}" for p, m, _ in _routes()])
def test_every_route_has_exactly_one_service_gate(path, methods, route):
    scopes = _gate_scopes(route)
    assert len(scopes) == 1, f"{methods} {path} has gates {scopes}"
    # A GET reads. A read route that asks for access:write would lock out a
    # read-only key for no reason, and a write route that asks for
    # access:read would let a read-only key write.
    if path.startswith("/api/service/v1/sql/"):
        # SQL runs as the admin role of a server. Only its own key reaches it,
        # for the list of connections too.
        assert scopes == ["sql:write"], f"{methods} {path}: {scopes}"
    elif methods == ["GET"]:
        assert scopes == ["access:read"], f"{path}: {scopes}"
    elif path == "/api/service/v1/dm":
        # A DM changes no access, so a write key does not send one.
        assert scopes == ["dm:send"], f"{methods} {path}: {scopes}"
    else:
        assert scopes == ["access:write"], f"{methods} {path}: {scopes}"


@pytest.mark.parametrize("path,methods,route", list(_routes()),
                         ids=[f"{m[0]} {p}" for p, m, _ in _routes()])
def test_no_route_reads_a_session(path, methods, route):
    calls = list(_calls(route.dependant))
    assert deps.current_user not in calls, path
    assert deps.block_pw_gate not in calls, path


def test_the_structural_check_finds_an_ungated_route():
    """Mutation check: a route with no gate must give no scope."""
    from fastapi import APIRouter
    r = APIRouter()

    @r.get("/x")
    def ungated():
        return {}

    assert _gate_scopes(r.routes[0]) == []


def test_the_router_has_no_router_level_session_dependency():
    assert routes_service.router.dependencies == []
    assert routes_service_sql.router.dependencies == []


# ---- 2. behavioural -------------------------------------------------------

@pytest.fixture
def world(monkeypatch):
    logging.disable(logging.CRITICAL)
    monkeypatch.setattr(db, "init_pool", lambda: None)
    from queryhub.slack_app import notifications
    monkeypatch.setattr(notifications, "announce_restart", lambda *a, **k: None)
    state = {"door": "on", "scopes": ["access:read"], "revoked": False,
             "audit": [], "last_used_writes": 0}

    def fetch_one(sql, params=None):
        if "FROM service_principal" in sql:
            if state["revoked"] or params[1] != "1a2b3c4d":
                return None
            return {"id": 7, "name": "access-bot", "key_prefix": "1a2b3c4d",
                    "key_sha256": hashlib.sha256(KEY.encode()).hexdigest(),
                    "scopes": state["scopes"], "stale": True}
        raise AssertionError(f"unexpected fetch_one: {sql[:80]}")

    def execute(sql, params=None):
        assert "UPDATE service_principal SET last_used_at" in sql
        state["last_used_writes"] += 1

    monkeypatch.setattr(service_keys.db, "fetch_one", fetch_one)
    monkeypatch.setattr(service_keys.db, "execute", execute)
    real = cfg.get_setting
    monkeypatch.setattr(cfg, "get_setting",
                        lambda k, d=None: state["door"] if k == "service_door_enabled"
                        else real(k, d))
    # A valid browser session, to prove that it does not open the door.
    monkeypatch.setattr(sessions, "verify_access",
                        lambda t: {"sub": "U0ADMIN0001", "sid": "s",
                                   "provider": "slack"} if t == "good" else None)
    monkeypatch.setattr(sessions, "session_alive", lambda sid, principal=None: True)
    with TestClient(web_app.create_app()) as c:
        state["client"] = c
        yield state


def _url(path):
    return re.sub(r"\{[^}]+\}", "U0SUBJECT01", path)


def _each_route():
    return [(p, m) for p, ms, _ in _routes() for m in ms]


def _code(r):
    return (r.json().get("error") or {}).get("code")


@pytest.mark.parametrize("path,method", _each_route())
def test_no_key_gets_401(world, path, method):
    r = world["client"].request(method, _url(path))
    assert r.status_code == 401 and _code(r) == "unauthenticated", r.text


@pytest.mark.parametrize("path,method", _each_route())
def test_a_wrong_secret_gets_401(world, path, method):
    r = world["client"].request(method, _url(path),
                                headers={"Authorization": f"Bearer {WRONG}"})
    assert r.status_code == 401 and _code(r) == "unauthenticated", r.text


@pytest.mark.parametrize("path,method", _each_route())
def test_a_revoked_key_gets_401(world, path, method):
    world["revoked"] = True
    r = world["client"].request(method, _url(path),
                                headers={"Authorization": f"Bearer {KEY}"})
    assert r.status_code == 401 and _code(r) == "unauthenticated", r.text


@pytest.mark.parametrize("door", ["off", "", "On please", "true-ish"])
@pytest.mark.parametrize("path,method", _each_route())
def test_a_closed_door_gets_403(world, path, method, door):
    world["door"] = door
    r = world["client"].request(method, _url(path),
                                headers={"Authorization": f"Bearer {KEY}"})
    assert r.status_code == 403 and _code(r) == "service_door_closed", r.text


@pytest.mark.parametrize("path,method", _each_route())
def test_a_key_without_the_scope_gets_403(world, path, method):
    # The key holds only the other scope: a read key on a write route, and a
    # write key on a read route.
    world["scopes"] = ["access:write"] if method == "GET" else ["access:read"]
    r = world["client"].request(method, _url(path),
                                headers={"Authorization": f"Bearer {KEY}"})
    assert r.status_code == 403 and _code(r) == "scope_missing", r.text


@pytest.mark.parametrize("path,method", _each_route())
def test_an_assertion_is_refused_even_with_a_good_key(world, path, method):
    r = world["client"].request(method, _url(path), headers={
        "Authorization": f"Bearer {KEY}", deps.ASSERTION_HEADER: "x.y.z"})
    assert r.status_code == 401 and _code(r) == "unauthenticated", r.text


@pytest.mark.parametrize("path,method", _each_route())
def test_a_session_cookie_does_not_open_the_door(world, path, method):
    c = world["client"]
    c.cookies.set("qh_session", "good")
    try:
        r = c.request(method, _url(path))
    finally:
        c.cookies.clear()
    assert r.status_code == 401 and _code(r) == "unauthenticated", r.text


def test_a_service_key_on_an_admin_route_gets_401(world):
    r = world["client"].get("/api/admin/grants",
                            headers={"Authorization": f"Bearer {KEY}"})
    assert r.status_code == 401 and _code(r) == "unauthenticated", r.text


def test_the_connection_list_hides_what_the_door_never_writes(world, monkeypatch):
    from queryhub import db_scope, grants, ownership, targets
    rows = [
        {"id": 1, "alias": "prod-orders", "engine": "postgres", "enabled": True,
         "super_admin_only": False, "replica_of": None, "deleted_at": None,
         "host": "secret-host", "port": 5432},
        {"id": 2, "alias": "control", "engine": "postgres", "enabled": True,
         "super_admin_only": False, "replica_of": None, "deleted_at": None},
        {"id": 3, "alias": "test-core", "engine": "postgres", "enabled": True,
         "super_admin_only": True, "replica_of": None, "deleted_at": None},
        {"id": 4, "alias": "prod-orders-ro", "engine": "postgres",
         "enabled": True, "super_admin_only": False, "replica_of": 1,
         "replica_of_alias": "prod-orders", "deleted_at": None},
        {"id": 5, "alias": "gone", "engine": "postgres", "enabled": False,
         "super_admin_only": False, "replica_of": None,
         "deleted_at": datetime(2026, 1, 1, tzinfo=timezone.utc)},
    ]
    monkeypatch.setattr(targets, "list_admin_rows", lambda: rows)
    monkeypatch.setattr(grants, "control_plane_target_ids", lambda: {2})
    monkeypatch.setattr(db_scope, "catalog_databases_map",
                        lambda ids: {1: ["orders"]})
    pod = {"name": "pod-1", "displayName": "POD 1 - BE"}
    other = {"name": "pod-2", "displayName": "POD 2 - BE"}
    monkeypatch.setattr(ownership, "owner_names", lambda: {
        1: {"owner": pod, "databases": [{"database": "orders", "team": other}]}})
    r = world["client"].get("/api/service/v1/connections",
                            headers={"Authorization": f"Bearer {KEY}"})
    assert r.status_code == 200, r.text
    got = {c["connectionId"]: c for c in r.json()["connections"]}
    assert set(got) == {"prod-orders", "control", "test-core",
                        "prod-orders-ro"}
    assert got["prod-orders"] == {
        "connectionId": "prod-orders", "name": "prod-orders",
        "engine": "postgres", "env": "production", "enabled": True,
        "superAdminOnly": False, "replicaOf": None, "grantable": True,
        "databases": ["orders"], "ownerTeam": pod,
        "databaseOwners": [{"database": "orders", "team": other}]}
    # No owner row: null and an empty list, on a replica too.
    assert got["prod-orders-ro"]["ownerTeam"] is None
    assert got["prod-orders-ro"]["databaseOwners"] == []
    assert got["control"]["grantable"] is False
    assert got["test-core"]["grantable"] is False
    assert got["test-core"]["env"] == "staging"
    assert got["prod-orders-ro"]["grantable"] is False
    assert got["prod-orders-ro"]["replicaOf"] == "prod-orders"
    assert "secret-host" not in r.text
    assert world["last_used_writes"] == 1


@pytest.mark.parametrize("grant_days, rule_days", [(90, 90), (30, 14)])
def test_connections_names_the_limits_that_a_write_enforces(
        world, monkeypatch, grant_days, rule_days):
    """The two numbers follow the settings, and the write routes refuse an end
    one day after them. A fixed number in the answer fails the second case."""
    from queryhub import config as cfg
    from queryhub import db_scope, grants, ownership, targets
    from queryhub.web import routes_service
    settings = {"access_grant_default_days": grant_days,
                "auto_approve_max_days": rule_days}
    real = cfg.get_int
    monkeypatch.setattr(cfg, "get_int",
                        lambda key, *a, **k: settings.get(key) or real(key, *a, **k))
    monkeypatch.setattr(targets, "list_admin_rows", list)
    monkeypatch.setattr(grants, "control_plane_target_ids", frozenset)
    monkeypatch.setattr(db_scope, "catalog_databases_map", lambda ids: {})
    monkeypatch.setattr(ownership, "owner_names", dict)
    r = world["client"].get("/api/service/v1/connections",
                            headers={"Authorization": f"Bearer {KEY}"})
    assert r.status_code == 200, r.text
    assert r.json()["limits"] == {"grantMaxDays": grant_days,
                                  "autoApproveMaxDays": rule_days}

    def end(days):
        return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()
    routes_service._grant_end({"expiresAt": end(grant_days - 1)})
    routes_service._rule_end(end(rule_days - 1))
    with pytest.raises(routes_service.Refused):
        routes_service._grant_end({"expiresAt": end(grant_days + 1)})
    with pytest.raises(routes_service.Refused):
        routes_service._rule_end(end(rule_days + 1))


@pytest.fixture
def audit_sink(monkeypatch):
    rows = []

    @contextmanager
    def transaction():
        yield object()

    monkeypatch.setattr(routes_service.db, "transaction", transaction)
    monkeypatch.setattr(routes_service.audit, "log_in",
                        lambda cur, rid, actor, name, action, details:
                        rows.append((actor, name, action, details)))
    return rows


def test_effective_access_is_the_admin_body_and_is_audited_as_the_service(
        world, monkeypatch, audit_sink):
    body = {"slackId": "U0SUBJECT01", "known": True, "access": [{"x": 1}]}
    monkeypatch.setattr(routes_admin, "effective_access_payload",
                        lambda pid: dict(body, slackId=pid))
    r = world["client"].get(
        "/api/service/v1/people/U0SUBJECT01/effective-access",
        params={"onBehalfOf": "U0APPROVER1"},
        headers={"Authorization": f"Bearer {KEY}", "X-Request-ID": "card-42"})
    assert r.status_code == 200, r.text
    assert r.json() == body
    [(actor, name, action, details)] = audit_sink
    assert actor == "svc:access-bot" and name == "access-bot (service)"
    assert action == "effective_access_viewed"
    assert details["subject"] == "U0SUBJECT01" and details["targets"] == 1
    assert details["via"] == "access-bot"
    assert details["service_principal_id"] == 7
    assert details["key_prefix"] == "1a2b3c4d"
    assert details["on_behalf_of"] == "U0APPROVER1"
    assert details["x_request_id"] == "card-42"
    assert details["trace_id"]


@pytest.mark.parametrize("bad", ["bob", "svc:access-bot", "U0", "local:"])
def test_a_bad_principal_gets_400(world, audit_sink, bad):
    r = world["client"].get(f"/api/service/v1/people/{bad}/effective-access",
                            headers={"Authorization": f"Bearer {KEY}"})
    assert r.status_code == 400 and _code(r) == "bad_request", r.text
    assert audit_sink == []


def test_a_bad_on_behalf_of_gets_400(world, audit_sink, monkeypatch):
    monkeypatch.setattr(routes_admin, "effective_access_payload",
                        lambda pid: {"access": []})
    r = world["client"].get(
        "/api/service/v1/people/U0SUBJECT01/effective-access",
        params={"onBehalfOf": "svc:access-bot"},
        headers={"Authorization": f"Bearer {KEY}"})
    assert r.status_code == 400 and _code(r) == "bad_request", r.text
    assert audit_sink == []


def test_the_person_grants_say_which_ended(world, monkeypatch):
    past = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    future = (datetime.now(timezone.utc) + timedelta(days=9)).isoformat()
    seen = []

    def entries(subject=None):
        seen.append(subject)
        return [
            {"id": "u:U0SUBJECT01:1", "connectionId": "prod-orders",
             "databases": ["orders"], "tier": "RO", "expiresAt": future,
             "grantedBy": "U0APPROVER1", "grantedAt": past},
            {"id": "u:U0SUBJECT01:3", "connectionId": "test-core",
             "databases": "*", "tier": "RW", "expiresAt": past,
             "grantedBy": None, "grantedAt": past},
            {"id": "u:U0SUBJECT01:4", "connectionId": "prod-x",
             "databases": "*", "tier": "RO", "expiresAt": None,
             "grantedBy": None, "grantedAt": past},
        ]

    monkeypatch.setattr(routes_admin, "user_grant_entries", entries)
    r = world["client"].get("/api/service/v1/people/U0SUBJECT01/grants",
                            headers={"Authorization": f"Bearer {KEY}"})
    assert r.status_code == 200, r.text
    assert seen == ["U0SUBJECT01"]
    g = {e["id"]: e for e in r.json()["grants"]}
    assert g["u:U0SUBJECT01:1"]["ended"] is False
    assert g["u:U0SUBJECT01:1"]["env"] == "production"
    assert g["u:U0SUBJECT01:3"]["ended"] is True
    assert g["u:U0SUBJECT01:3"]["databases"] is None
    assert g["u:U0SUBJECT01:3"]["env"] == "staging"
    assert g["u:U0SUBJECT01:4"]["ended"] is False


def test_the_person_auto_approve_keeps_only_their_own_rules(world, monkeypatch):
    monkeypatch.setattr(routes_admin, "auto_grant_entries", lambda: [
        {"id": "5", "subjectType": "user", "user": "U0SUBJECT01", "tier": "RO",
         "connectionId": "prod-orders", "databaseId": None, "enabled": True},
        {"id": "ag:9", "subjectType": "user", "user": "U0SUBJECT01", "tier": "RO",
         "connectionId": "test-core", "databaseId": "core", "enabled": False},
        {"id": "6", "subjectType": "user", "user": "U0OTHER0001", "tier": "RO",
         "connectionId": "prod-orders", "databaseId": None},
        {"id": "ag:10", "subjectType": "team", "teamId": "3", "user": "Team A",
         "tier": "RO", "connectionId": "prod-orders", "databaseId": None},
    ])
    r = world["client"].get("/api/service/v1/people/U0SUBJECT01/auto-approve",
                            headers={"Authorization": f"Bearer {KEY}"})
    assert r.status_code == 200, r.text
    rules = r.json()["autoApprove"]
    assert [x["id"] for x in rules] == ["5", "ag:9"]
    assert rules[1] == {"id": "ag:9", "connectionId": "test-core",
                        "env": "staging", "tier": "RO", "database": "core",
                        "expiresAt": None, "enabled": False, "reason": None,
                        "grantedAt": None}


def test_teams_carry_sources_grants_and_rules(world, monkeypatch):
    monkeypatch.setattr(routes_admin, "_teams_payload", lambda: [
        {"id": "3", "name": "Team A", "desc": "", "leads": [],
         "members": ["U0SUBJECT01", "U0OTHER0001"], "syncedFrom": "people",
         "memberRows": [{"handle": "U0SUBJECT01", "source": "people",
                         "idpGroup": None},
                        {"handle": "U0OTHER0001", "source": "manual",
                         "idpGroup": None}]},
        {"id": "4", "name": "Empty", "desc": "", "leads": [], "members": [],
         "syncedFrom": None, "memberRows": []},
    ])
    monkeypatch.setattr(routes_admin, "team_grant_entries", lambda: [
        {"id": "t:3:1", "subject": "3", "connectionId": "prod-orders",
         "databases": "*", "tier": "RO", "expiresAt": None}])
    monkeypatch.setattr(routes_admin, "auto_grant_entries", lambda: [
        {"id": "ag:10", "subjectType": "team", "teamId": "3", "tier": "RO",
         "connectionId": "prod-orders", "databaseId": "orders"},
        {"id": "5", "subjectType": "user", "user": "U0SUBJECT01", "tier": "RO",
         "connectionId": "prod-orders", "databaseId": None}])
    r = world["client"].get("/api/service/v1/teams",
                            headers={"Authorization": f"Bearer {KEY}"})
    assert r.status_code == 200, r.text
    t3, t4 = r.json()["teams"]
    assert t3["members"][0] == {"handle": "U0SUBJECT01", "source": "people",
                                "idpGroup": None}
    assert t3["grants"] == [{"id": "t:3:1", "connectionId": "prod-orders",
                             "env": "production", "tier": "RO",
                             "databases": None, "expiresAt": None}]
    assert [a["id"] for a in t3["autoApprove"]] == ["ag:10"]
    assert t4["grants"] == [] and t4["autoApprove"] == []


# ---- 3. the keys ----------------------------------------------------------

def test_a_new_key_has_the_documented_shape():
    key, prefix, digest = service_keys.new_key()
    assert re.fullmatch(r"qhs_[0-9a-f]{8}_[A-Za-z0-9_-]{43}", key)
    assert key.startswith(f"qhs_{prefix}_")
    assert digest == hashlib.sha256(key.encode()).hexdigest()
    assert service_keys.looks_like_key(key)
    assert service_keys.new_key()[0] != key


@pytest.mark.parametrize("raw", [None, "", "qhs_", "Bearer x", KEY + "x",
                                 "qhs_1A2B3C4D_" + "A" * 43,
                                 "qhs_1a2b3c4d_" + "A" * 42])
def test_a_value_that_is_not_a_key_reads_nothing(monkeypatch, raw):
    monkeypatch.setattr(service_keys.db, "fetch_one",
                        lambda *a: pytest.fail("read the DB for a non-key"))
    assert service_keys.authenticate(raw) is None


def test_the_actor_id_is_never_a_principal_id():
    svc = service_keys.ServicePrincipal(1, "access-bot", "1a2b3c4d",
                                        frozenset({"access:read"}))
    assert svc.actor_id == "svc:access-bot"
    assert not routes_admin._valid_principal(svc.actor_id)


@pytest.mark.parametrize("scopes,err", [
    ([], "at least one"), (["access:admin"], "Unknown scope"),
    (["", " "], "at least one")])
def test_bad_scopes_are_refused(scopes, err):
    with pytest.raises(ValueError, match=err):
        service_keys.check_scopes(scopes)


def test_scopes_come_back_in_a_fixed_order():
    assert service_keys.check_scopes(["access:write", "access:read"]) == [
        "access:read", "access:write"]


@pytest.mark.parametrize("name", ["", "A", "a", "1bot", "bot_x", "x" * 33,
                                  "svc:bot"])
def test_a_bad_name_is_refused_before_the_db(monkeypatch, name):
    monkeypatch.setattr(service_keys.db, "transaction",
                        lambda: pytest.fail("opened a transaction"))
    with pytest.raises(ValueError, match="name"):
        service_keys.create_key(name, ["access:read"], "U0ADMIN0001")


def test_create_needs_an_actor(monkeypatch):
    monkeypatch.setattr(service_keys.db, "transaction",
                        lambda: pytest.fail("opened a transaction"))
    with pytest.raises(ValueError, match="principal id"):
        service_keys.create_key("access-bot", ["access:read"], " ")


class _Cur:
    """A cursor that answers the statements of create_key and revoke_key."""

    def __init__(self, live=0, revoke_hit=True):
        self.live, self.revoke_hit = live, revoke_hit
        self.sql, self._next = [], None

    def execute(self, sql, params=None):
        self.sql.append((sql, params))
        if "count(*)" in sql:
            self._next = {"n": self.live}
        elif sql.startswith("SELECT 1 FROM service_principal"):
            self._next = None
        elif sql.startswith("INSERT INTO service_principal"):
            self._next = {"id": 11, "name": params[0], "key_prefix": params[1],
                          "scopes": params[3], "enabled": True,
                          "created_by": params[4], "created_at": None}
        elif sql.startswith("UPDATE service_principal SET revoked_at"):
            self._next = ({"id": 11, "name": "access-bot", "key_prefix": params[1],
                           "scopes": ["access:read"], "revoked_at": None}
                          if self.revoke_hit else None)
        else:
            self._next = None

    def fetchone(self):
        return self._next


def _patch_tx(monkeypatch, cur, audit_rows):
    @contextmanager
    def transaction():
        yield cur

    monkeypatch.setattr(service_keys.db, "transaction", transaction)
    monkeypatch.setattr(service_keys.audit, "log_in",
                        lambda c, rid, actor, name, action, details:
                        audit_rows.append((actor, action, details)))


def test_create_stores_only_the_hash_and_audits(monkeypatch):
    cur, audit_rows = _Cur(live=1), []
    _patch_tx(monkeypatch, cur, audit_rows)
    key, row = service_keys.create_key("access-bot", ["access:read"],
                                       "U0ADMIN0001")
    assert service_keys.looks_like_key(key)
    assert cur.sql[0][0].startswith("SELECT pg_advisory_xact_lock")
    insert = [p for s, p in cur.sql if s.startswith("INSERT")][0]
    assert key not in insert
    assert insert[2] == hashlib.sha256(key.encode()).hexdigest()
    assert "key_sha256" not in row
    [(actor, action, details)] = audit_rows
    assert (actor, action) == ("U0ADMIN0001", "service_key_created")
    assert details["live_keys"] == 2 and key not in str(details)


def test_a_third_live_key_is_refused(monkeypatch):
    cur, audit_rows = _Cur(live=2), []
    _patch_tx(monkeypatch, cur, audit_rows)
    with pytest.raises(ValueError, match="2 live keys"):
        service_keys.create_key("access-bot", ["access:read"], "U0ADMIN0001")
    assert not [s for s, _ in cur.sql if s.startswith("INSERT")]
    assert audit_rows == []


def test_revoke_audits_and_a_missing_prefix_says_none(monkeypatch):
    cur, audit_rows = _Cur(), []
    _patch_tx(monkeypatch, cur, audit_rows)
    row = service_keys.revoke_key("1a2b3c4d", "U0ADMIN0001")
    assert row["key_prefix"] == "1a2b3c4d"
    assert audit_rows[0][:2] == ("U0ADMIN0001", "service_key_revoked")
    cur2, audit2 = _Cur(revoke_hit=False), []
    _patch_tx(monkeypatch, cur2, audit2)
    assert service_keys.revoke_key("1a2b3c4d", "U0ADMIN0001") is None
    assert audit2 == []
    with pytest.raises(ValueError, match="8 hex"):
        service_keys.revoke_key("qhs_1a2b", "U0ADMIN0001")
