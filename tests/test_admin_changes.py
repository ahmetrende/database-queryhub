"""Change requests of a Jr DBA: which calls the list holds, how a call becomes
a route function, and which settings are closed."""
import inspect
import typing

import pytest
from fastapi import HTTPException

from queryhub import admin_changes as changes
from queryhub import admins, jr_dba
from queryhub.web import admin, config_admin, routes_admin, routes_changes

JR, SUPER = "U0JRDBA001", "U0SUPER001"


def _routes():
    return {(m, r.path.removeprefix("/api/admin")): r
            for r in routes_admin.router.routes for m in r.methods}


@pytest.mark.parametrize("rule", sorted(changes.ROUTES))
def test_every_listed_route_exists_and_can_be_called_from_a_stored_row(rule):
    """An approval calls the function with path values, one body and claims.
    A new parameter of another kind would make that call wrong."""
    route = _routes()[rule]
    hints = typing.get_type_hints(route.endpoint)
    for name in inspect.signature(route.endpoint).parameters:
        assert (name == "claims" or "{" + name + "}" in route.path
                or routes_changes._body_type(hints[name])), name
    # The route keeps its own super-admin check. The approval relies on it.
    assert '"access"' in inspect.getsource(route.endpoint)


def test_the_routes_that_hold_a_secret_or_lower_protection_are_not_listed():
    for method, path in changes.ROUTES:
        assert not path.startswith(("/connections", "/mask", "/people-sync",
                                    "/endpoint-requests", "/queue", "/kill",
                                    "/change-requests")), (method, path)


def test_a_call_gets_typed_values_and_a_checked_body():
    call = routes_changes._resolve("patch", "/admin/roles/12", {"maxTier": "RW"})
    assert call.fn is routes_admin.admin_update_role
    assert call.params == {"role_id": 12} and call.model.maxTier == "RW"
    call = routes_changes._resolve("DELETE", "/admin/grants/u%3AU0SOMEONE1%3A7", None)
    assert call.params == {"gid": "u:U0SOMEONE1:7"} and call.model is None


@pytest.mark.parametrize("method,path,body,code", [
    ("POST", "/admin/connections", {}, "not_askable"),
    ("GET", "/admin/config", None, "not_askable"),
    ("PUT", "/admin/people-sync/enabled", {"enabled": True}, "not_askable"),
    ("POST", "/admin/change-requests/1/decision", {"approve": True}, "not_askable"),
    ("PUT", "/config", {"changes": {}}, "not_askable"),
    ("DELETE", "/admin/roles/1?x=1", None, "bad_request"),
    ("DELETE", "/admin/roles/abc", None, "bad_request"),
    ("POST", "/admin/roles", {"role": "admin"}, "validation"),
    ("POST", "/admin/people", {"principal": "U0NEWONE01", "dryRun": True}, "bad_request"),
])
def test_a_call_that_is_not_listed_or_not_valid_is_refused(method, path, body, code):
    with pytest.raises(changes.Refused) as e:
        routes_changes._resolve(method, path, body)
    assert e.value.code == code


@pytest.mark.parametrize("key,ok", [
    ("max_rows", True), ("batch_enabled", True), ("pending_expiry_hours", True),
    ("log_level", False), ("query_plan_logging", False), ("sql_audit_comment", False),
    ("kill_switch", False), ("service_door_enabled", False),
    ("emergency_mode_enabled", False), ("web_metrics_token", False),
    ("access_model_v2", False), ("a_key_nobody_listed", False)])
def test_which_settings_can_be_asked_for(key, ok):
    assert changes.requestable_setting(key, config_admin._TYPES) is ok


def test_a_jr_dba_does_not_read_a_secret_value(monkeypatch):
    rows = [{"key": k, "value": v, "description": "", "updated_at": None} for k, v in (
        ("max_rows", "10"), ("web_metrics_token", "very-secret"),
        ("web_access_token_minutes", "20"), ("idp_public_keys", "pem"), ("log_level", "INFO"))]
    monkeypatch.setattr(config_admin.db, "fetch_all", lambda *a: [dict(r) for r in rows])
    seen = config_admin.build_config(for_super=False)
    assert "very-secret" not in str(seen) and "pem" not in str(seen)
    assert seen["values"]["max_rows"] == "10"
    assert seen["values"]["web_access_token_minutes"] == "20"
    items = {i["key"]: i for g in seen["groups"] for i in g["items"]}
    assert items["log_level"]["locked"] and "locked" not in items["max_rows"]
    assert config_admin.build_config()["values"]["web_metrics_token"] == "very-secret"


def _code(level, who):
    try:
        admin.require_admin({"sub": who}, level)
    except HTTPException as e:
        return e.status_code, e.detail.get("askable")
    return 200, None


def test_the_read_level(monkeypatch):
    monkeypatch.setattr(admins, "is_admin", lambda u: True)
    monkeypatch.setattr(admins, "is_super_admin", lambda u: u == SUPER)
    monkeypatch.setattr(jr_dba, "is_jr", lambda u: u == JR)
    assert _code("read", JR) == (200, None) and _code("read", SUPER) == (200, None)
    assert _code("read", "U0OTHER001") == (403, None)
    assert _code("access", JR) == (403, True)
    assert _code("access", "U0OTHER001") == (403, None)


def test_a_change_never_touches_the_requester_or_a_jr_dba(monkeypatch):
    monkeypatch.setattr(jr_dba, "is_jr", lambda u: u == "local:other_jr")
    monkeypatch.setattr(changes.db, "fetch_all", lambda *a: [])
    changes.check_people(JR, {"U0SOMEONE1", None})
    for who in (JR, "local:other_jr"):
        with pytest.raises(changes.Refused) as e:
            changes.check_people(JR, {"U0SOMEONE1", who})
        assert e.value.code == "own_access"


@pytest.mark.parametrize("method,path,body,want", [
    # Left out, null, [] and ["*"] say the same words.
    ("POST", "/admin/grants", {"subject": "U0NEWONE01", "connectionId": "example-prod"},
     {"databases": "every database", "expiresAt": "no end"}),
    ("POST", "/admin/grants", {"subject": "U0NEWONE01", "connectionId": "example-prod",
                               "databases": ["*"], "expiresAt": None},
     {"databases": "every database", "expiresAt": "no end"}),
    ("POST", "/admin/grants", {"subject": "U0NEWONE01", "connectionId": "example-prod",
                               "databaseId": "orders"}, {"databases": "orders"}),
    ("POST", "/admin/roles", {"subject": "U0NEWONE01", "role": "approver"},
     {"scopeTeamId": "every team", "scopeTargetId": "every connection",
      "maxTier": "no limit", "validUntil": "no end"}),
    ("POST", "/admin/scopes", {"admin": "U0NEWONE01", "canApprove": ["RO"], "connections": []},
     {"connections": "every connection", "expiresAt": "the end that it has now, or no end"}),
    ("POST", "/admin/auto-grants/bulk",
     {"subject": "U0NEWONE01", "targets": [{"connectionId": "example-prod"},
                                           {"connectionId": "example-test", "databaseId": "app"}]},
     {"targets": "connectionId example-prod, every database, connectionId example-test, databaseId app"}),
])
def test_the_person_who_decides_reads_the_widest_choice(method, path, body, want):
    got = dict(routes_changes._sent_lines(routes_changes._resolve(method, path, body)))
    assert {k: got.get(k) for k in want} == want


def test_an_edit_shows_only_the_fields_that_it_sends():
    call = routes_changes._resolve("PATCH", "/admin/roles/12", {"maxTier": "RW"})
    assert routes_changes._sent_lines(call) == [("maxTier", "RW")]
    call = routes_changes._resolve("PATCH", "/admin/roles/12", {"validUntil": None})
    assert routes_changes._sent_lines(call) == [("validUntil", "no end")]
