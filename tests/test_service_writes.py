"""The write routes of the service door: grants and auto-approve rules.

test_service_door.py proves the gate of every route. This file proves what a
write route does after the gate, through the real app:

1. The pipeline of `routes_service._run`: the off switch, the rate limit, the
   Idempotency-Key (replay and conflict), the dry run, shadow, staging, one
   `service_write_refused` row for each refusal, and the approver DM.
2. Each route: its checks in the order of the contract, its refusal codes,
   and the write it hands to the transaction.
3. The rules in `service_writes`, apart from HTTP.

The DB is a fake. The SQL of the writes is tested on a real DB in
test_integration_service_writes.py.
"""
import hashlib
import json
import logging
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import pytest
from starlette.testclient import TestClient

from queryhub import (
    admins,
    audit,
    auto_approve,
    db,
    grants,
    requesters,
    service_writes,
)
from queryhub import config as cfg
from queryhub.web import app as web_app
from queryhub.web import routes_admin

KEY = "qhs_1a2b3c4d_" + "A" * 43
AUTH = {"Authorization": f"Bearer {KEY}"}

SUBJECT = "U0SUBJECT01"
APPROVER = "U0APPROVER1"
LEAD = "U0PODLEAD01"
OFF = "U0DISABLED1"
NOBODY = "U0UNKNOWN01"
REF = "https://chat.example.test/archives/C1/p1"

TARGETS = {
    "prod-orders": {"id": 1, "alias": "prod-orders", "super_admin_only": False,
                    "replica_of": None, "deleted_at": None},
    "control": {"id": 2, "alias": "control", "super_admin_only": False,
                "replica_of": None, "deleted_at": None},
    "test-core": {"id": 3, "alias": "test-core", "super_admin_only": False,
                  "replica_of": None, "deleted_at": None},
    "prod-orders-ro": {"id": 4, "alias": "prod-orders-ro",
                       "super_admin_only": False, "replica_of": 1,
                       "deleted_at": None},
    "gone": {"id": 5, "alias": "gone", "super_admin_only": False,
             "replica_of": None,
             "deleted_at": datetime(2026, 1, 1, tzinfo=timezone.utc)},
    "prod-vault": {"id": 6, "alias": "prod-vault", "super_admin_only": True,
                   "replica_of": None, "deleted_at": None},
}
BY_ID = {t["id"]: t for t in TARGETS.values()}


def _at(days: float) -> datetime:
    return datetime.now(timezone.utc) + timedelta(days=days)


def _in(days: float) -> str:
    return _at(days).isoformat()


class _Cur:
    """The cursor of one fake transaction. A kept answer is written only
    when the transaction ends without an error, as a real rollback does."""

    def __init__(self, st):
        self.st, self.pending, self.sql, self._next = st, {}, [], None

    def execute(self, sql, params=None):
        self.sql.append(sql)
        self._next = None
        if "FROM service_idempotency" in sql and sql.lstrip().startswith("SELECT"):
            self._next = self.st["store"].get(tuple(params))
        elif sql.startswith("INSERT INTO service_idempotency"):
            name, key, digest, status, response = params
            self.pending[(name, key)] = {
                "body_sha256": digest, "status": status,
                "response": json.loads(response) if response else None}
        elif "RETURNING id" in sql:
            self._next = {"id": 1} if self.st["rule_hit"] else None

    def fetchone(self):
        return self._next


@pytest.fixture
def st(monkeypatch):
    logging.disable(logging.CRITICAL)
    monkeypatch.setattr(db, "init_pool", lambda: None)
    from queryhub.slack_app import notifications
    monkeypatch.setattr(notifications, "announce_restart", lambda *a, **k: None)
    s = {
        "settings": {"service_door_enabled": "on", "service_access_write": "on",
                     "service_write_max_per_hour": "20",
                     "access_grant_default_days": "90",
                     "auto_approve_max_days": "90"},
        "writes": 0, "store": {}, "audit": [], "refused": [], "dms": [],
        "grantee_dms": [], "calls": [], "txns": [],
        "requesters": {SUBJECT: True, APPROVER: True, OFF: False},
        "admins": {APPROVER}, "approval_role": {APPROVER, LEAD},
        "can_approve": True, "live": {}, "ag": {}, "legacy": {},
        "rule_hit": True, "reach": [], "revoke_hit": True,
    }

    def fetch_one(sql, params=None):
        if "FROM service_principal" in sql:
            if params[1] != "1a2b3c4d":
                return None
            return {"id": 7, "name": "access-bot", "key_prefix": "1a2b3c4d",
                    "key_sha256": hashlib.sha256(KEY.encode()).hexdigest(),
                    "scopes": ["access:read", "access:write"], "stale": False}
        if "FROM audit_log" in sql:
            assert params[0] == "svc:access-bot"
            return {"n": s["writes"]}
        if "FROM service_idempotency" in sql:
            return s["store"].get(tuple(params))
        if "COALESCE(r.name, a.name)" in sql:
            return {"name": "Approver One" if params[0] == APPROVER else None}
        if "FROM requesters WHERE slack_user_id" in sql:
            v = s["requesters"].get(params[0])
            return None if v is None else {"enabled": v}
        if "FROM target_servers WHERE alias" in sql:
            return TARGETS.get(params[0])
        if "FROM target_servers WHERE id" in sql:
            return BY_ID.get(params[0])
        if "FROM user_target_grants" in sql:
            return s["live"].get(tuple(params))
        if "FROM access_grant g" in sql:
            return s["ag"].get(params[0])
        if "FROM auto_approve_grants WHERE id" in sql:
            return s["legacy"].get(params[0])
        raise AssertionError(f"unexpected fetch_one: {sql[:80]}")

    @contextmanager
    def transaction():
        cur = _Cur(s)
        s["txns"].append(cur)
        yield cur
        s["store"].update(cur.pending)

    monkeypatch.setattr(db, "fetch_one", fetch_one)
    monkeypatch.setattr(db, "execute", lambda *a, **k: None)
    monkeypatch.setattr(db, "transaction", transaction)
    monkeypatch.setattr(cfg, "get_setting",
                        lambda k, d=None: s["settings"].get(k, d))
    monkeypatch.setattr(admins, "is_admin", lambda p: p in s["admins"])
    monkeypatch.setattr(admins, "holds_approval_role",
                        lambda p: p in s["approval_role"])
    monkeypatch.setattr(admins, "can_approve",
                        lambda p, req: s["can_approve"] and p in s["admins"])
    monkeypatch.setattr(requesters, "is_allowed",
                        lambda p: bool(s["requesters"].get(p)) or p in s["admins"])
    monkeypatch.setattr(grants, "control_plane_target_ids", lambda: {2})
    monkeypatch.setattr(auto_approve, "validate_scope", lambda tid, name: None)
    monkeypatch.setattr(audit, "log_in", lambda cur, rid, actor, name, action, d:
                        s["audit"].append((actor, name, action, d)))
    monkeypatch.setattr(audit, "log", lambda rid, actor, name, action, d:
                        s["refused"].append((actor, name, action, d)))
    monkeypatch.setattr(service_writes, "send_dm",
                        lambda uid, text: s["dms"].append((uid, text)))

    def grant_in(cur, **kw):
        s["calls"].append(("grant_in", kw))
        return {"allowed_databases": kw["databases"]}, False

    def extend(cur, *, grantee_id, target_id, new_end):
        s["calls"].append(("extend", grantee_id, target_id, new_end))
        live = s["live"].get((grantee_id, target_id))
        if live is None:
            raise LookupError("no live grant")
        return live["expires_at"]

    def revoke_in(cur, **kw):
        s["calls"].append(("revoke_in", kw))
        return {"mode": "ro"} if s["revoke_hit"] else None

    monkeypatch.setattr(grants, "grant_in", grant_in)
    monkeypatch.setattr(grants, "extend_user_grant_in", extend)
    monkeypatch.setattr(grants, "revoke_in", revoke_in)
    monkeypatch.setattr(grants, "notify_grantee", lambda *a, **k:
                        s["grantee_dms"].append(("granted", a, k)))
    monkeypatch.setattr(grants, "notify_grantee_revoked", lambda *a, **k:
                        s["grantee_dms"].append(("revoked", a, k)))
    monkeypatch.setattr(routes_admin, "_reach_refusals",
                        lambda subject, team, tier, items: s["reach"])

    def insert_waiver(cur, user, tier, tid, db_scope, expires_at, minutes,
                      reason, uid):
        s["calls"].append(("waiver", user, tier, tid, db_scope, uid))
        return 41

    monkeypatch.setattr(routes_admin, "_insert_user_waiver", insert_waiver)
    with TestClient(web_app.create_app()) as c:
        s["client"] = c
        yield s


def _code(r):
    return (r.json().get("error") or {}).get("code")


def _grant(**over):
    body = {"subject": SUBJECT, "connectionId": "prod-orders",
            "databases": ["orders"], "tier": "RO", "expiresAt": _in(30),
            "onBehalfOf": APPROVER, "requestRef": REF, "reason": "ticket"}
    body.update(over)
    return {k: v for k, v in body.items() if v is not _DROP}


def _auto(**over):
    body = {"subject": SUBJECT, "connectionId": "prod-orders",
            "database": "orders", "tier": "RO", "expiresAt": _in(30),
            "onBehalfOf": APPROVER, "requestRef": REF, "reason": "ticket"}
    body.update(over)
    return {k: v for k, v in body.items() if v is not _DROP}


def _side(**over):
    body = {"onBehalfOf": APPROVER, "requestRef": REF, "reason": "ticket"}
    body.update(over)
    return {k: v for k, v in body.items() if v is not _DROP}


_DROP = object()


def _send(st, method, path, body, key="k-1", headers=None):
    h = dict(AUTH)
    if key is not None:
        h["Idempotency-Key"] = key
    h.update(headers or {})
    return st["client"].request(method, f"/api/service/v1{path}", json=body,
                                headers=h)


def _post_grant(st, key="k-1", **over):
    return _send(st, "POST", "/grants", _grant(**over), key=key)


def _wrote(st):
    return [c for c in st["calls"] if c[0] in ("grant_in", "revoke_in", "waiver",
                                               "extend")]


# ---- 1. the pipeline ----------------------------------------------------------

def test_a_grant_is_written_audited_kept_and_told(st):
    r = _post_grant(st)
    assert r.status_code == 201, r.text
    got = r.json()
    assert got["applied"] is True and got["mode"] == "on"
    assert got["grantId"] == f"u:{SUBJECT}:1"
    assert got["tier"] == "RO" and got["databases"] == ["orders"]
    assert got["env"] == "production"
    [(_, kw)] = _wrote(st)
    assert kw["granter_id"] == APPROVER and kw["grantee_id"] == SUBJECT
    assert kw["target_id"] == 1 and kw["mode"] == "ro"
    assert kw["audit_actor_id"] == "svc:access-bot"
    assert kw["audit_actor_name"] == "Access-bot (for Approver One)"
    extra = kw["audit_extra"]
    assert extra["via"] == "access-bot" and extra["on_behalf_of"] == APPROVER
    assert extra["request_ref"] == REF and extra["idempotency_key"] == "k-1"
    assert extra["service_principal_id"] == 7
    assert ("access-bot", "k-1") in st["store"]
    assert st["store"][("access-bot", "k-1")]["status"] == 201
    [(kind, args, kwargs)] = st["grantee_dms"]
    assert kind == "granted" and args[0] == SUBJECT and args[1] == APPROVER
    assert kwargs["via"] == "Access-bot"
    [(uid, text)] = st["dms"]
    assert uid == APPROVER
    assert text.startswith("Access-bot used your approval: RO access to "
                           "`prod-orders` (orders)")
    assert f"<@{SUBJECT}>" in text and REF in text
    assert st["refused"] == []


def test_a_person_disabled_after_the_plan_is_refused_as_needs_human(st, monkeypatch):
    """The plan-time check passed, then the person was disabled. The write
    refuses, and no idempotent answer is kept."""
    def refuse(cur, **kw):
        raise grants.PersonDisabled([{"principal": SUBJECT, "name": None}])

    monkeypatch.setattr(grants, "grant_in", refuse)
    r = _post_grant(st)
    assert r.status_code == 403 and _code(r) == "needs_human", r.text
    assert "disabled" in r.json()["error"]["message"]
    assert ("access-bot", "k-1") not in st["store"]
    assert st["grantee_dms"] == [] and st["dms"] == []


def test_the_door_writes_nothing_when_writes_are_off(st):
    st["settings"]["service_access_write"] = "off"
    r = _post_grant(st)
    assert r.status_code == 403 and _code(r) == "service_write_disabled", r.text
    assert _wrote(st) == [] and st["refused"] == [] and st["audit"] == []


@pytest.mark.parametrize("value", ["", "ON please", "yes", None])
def test_an_unknown_mode_reads_as_off(st, value):
    st["settings"]["service_access_write"] = value
    r = _post_grant(st)
    assert r.status_code == 403 and _code(r) == "service_write_disabled", r.text


def test_the_rate_limit_refuses_and_writes_no_audit_row(st):
    st["writes"] = 20
    r = _post_grant(st)
    assert r.status_code == 429 and _code(r) == "rate_limited", r.text
    assert st["refused"] == [] and st["audit"] == [] and _wrote(st) == []


def test_the_rate_limit_counts_below_the_limit(st):
    st["writes"] = 19
    assert _post_grant(st).status_code == 201


def test_a_bad_limit_setting_reads_as_20(st):
    st["settings"]["service_write_max_per_hour"] = "0"
    st["writes"] = 19
    assert _post_grant(st).status_code == 201
    st["writes"] = 20
    assert _post_grant(st, key="k-2").status_code == 429


@pytest.mark.parametrize("key", [None, "", "has space", "x" * 129])
def test_a_write_needs_a_good_idempotency_key(st, key):
    r = _post_grant(st, key=key)
    assert r.status_code == 400 and _code(r) == "bad_request", r.text
    assert "Idempotency-Key" in r.json()["error"]["message"]
    assert _wrote(st) == []
    [(actor, _, action, d)] = st["refused"]
    assert (actor, action) == ("svc:access-bot", "service_write_refused")
    assert d["status"] == 400 and d["route"] == "POST /api/service/v1/grants"


def test_the_same_key_and_body_replays_the_first_answer(st):
    body = _grant()
    first = _send(st, "POST", "/grants", body)
    again = _send(st, "POST", "/grants", body)
    assert first.status_code == again.status_code == 201
    assert again.json() == first.json()
    assert again.headers.get("Idempotent-Replay") == "true"
    assert "Idempotent-Replay" not in first.headers
    assert len(_wrote(st)) == 1 and len(st["dms"]) == 1
    assert len(st["grantee_dms"]) == 1


def test_a_replay_does_not_care_about_key_order(st):
    body = _grant()
    _send(st, "POST", "/grants", body)
    again = _send(st, "POST", "/grants", dict(reversed(list(body.items()))))
    assert again.status_code == 201
    assert again.headers.get("Idempotent-Replay") == "true"
    assert len(_wrote(st)) == 1


def test_the_same_key_with_another_body_is_a_conflict(st):
    assert _post_grant(st).status_code == 201
    r = _post_grant(st, reason="another ticket")
    assert r.status_code == 409 and _code(r) == "idempotency_conflict", r.text
    assert len(_wrote(st)) == 1
    [(_, _, _, d)] = st["refused"]
    assert d["code"] == "idempotency_conflict" and d["idempotency_key"] == "k-1"


def test_the_same_key_on_another_route_is_a_conflict(st):
    st["live"][(SUBJECT, 1)] = {"mode": "ro", "allowed_databases": None,
                                "expires_at": _at(3), "ended": False}
    assert _post_grant(st).status_code == 201
    r = _send(st, "PATCH", f"/grants/u:{SUBJECT}:1", _side(expiresAt=_in(9)))
    assert r.status_code == 409 and _code(r) == "idempotency_conflict", r.text


def test_a_refused_call_is_not_kept_so_a_retry_can_pass(st):
    st["can_approve"] = False
    r = _post_grant(st)
    assert r.status_code == 403 and _code(r) == "approver_out_of_scope", r.text
    assert st["store"] == {}
    st["can_approve"] = True
    assert _post_grant(st).status_code == 201


def test_a_dry_run_plans_and_writes_nothing(st):
    r = _post_grant(st, key=None, dryRun=True, onBehalfOf=_DROP)
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["applied"] is False and got["approverChecked"] is False
    assert got["plan"]["grantId"] == f"u:{SUBJECT}:1"
    assert _wrote(st) == [] and st["audit"] == [] and st["refused"] == []
    assert st["store"] == {} and st["dms"] == [] and st["txns"] == []


def test_a_dry_run_with_an_approver_checks_the_approver(st):
    r = _post_grant(st, key=None, dryRun=True)
    assert r.status_code == 200 and r.json()["approverChecked"] is True
    st["can_approve"] = False
    r = _post_grant(st, key=None, dryRun=True)
    assert r.status_code == 403 and _code(r) == "approver_out_of_scope"
    assert st["refused"] == []


def test_dry_run_must_be_true_not_truthy(st):
    r = _post_grant(st, key=None, dryRun="yes")
    assert r.status_code == 400 and "Idempotency-Key" in r.text


def test_shadow_writes_a_planned_row_and_keeps_the_answer(st):
    st["settings"]["service_access_write"] = "shadow"
    body = _grant()
    r = _send(st, "POST", "/grants", body)
    assert r.status_code == 200, r.text
    assert r.json()["mode"] == "shadow" and r.json()["applied"] is False
    assert _wrote(st) == [] and st["dms"] == [] and st["grantee_dms"] == []
    [(actor, name, action, d)] = st["audit"]
    assert actor == "svc:access-bot" and action == "service_write_planned"
    assert name == "Access-bot (for Approver One)"
    assert d["op"] == "grant_create" and d["tier"] == "RO"
    assert d["connection"] == "prod-orders" and d["subject"] == SUBJECT
    assert d["plan"]["grantId"] == f"u:{SUBJECT}:1"
    assert d["request_ref"] == REF and d["idempotency_key"] == "k-1"
    again = _send(st, "POST", "/grants", body)
    assert again.status_code == 200 and again.json() == r.json()
    assert again.headers.get("Idempotent-Replay") == "true"
    assert len(st["audit"]) == 1


def test_shadow_still_refuses_what_on_would_refuse(st):
    st["settings"]["service_access_write"] = "shadow"
    r = _post_grant(st, tier="RW")
    assert r.status_code == 403 and _code(r) == "needs_human", r.text
    assert st["audit"] == [] and len(st["refused"]) == 1


def test_staging_refuses_a_production_connection(st):
    st["settings"]["service_access_write"] = "staging"
    r = _post_grant(st)
    assert r.status_code == 403 and _code(r) == "service_write_staging_only"
    assert _wrote(st) == []
    [(_, _, _, d)] = st["refused"]
    assert d["connection"] == "prod-orders" and d["tier"] == "RO"


def test_staging_writes_on_a_staging_connection(st):
    st["settings"]["service_access_write"] = "staging"
    r = _post_grant(st, connectionId="test-core", tier="RW")
    assert r.status_code == 201, r.text
    assert r.json()["mode"] == "staging" and r.json()["env"] == "staging"


def test_a_refusal_row_carries_the_context(st):
    r = _post_grant(st, subject=OFF)
    assert r.status_code == 403 and _code(r) == "needs_human"
    [(actor, name, action, d)] = st["refused"]
    assert (actor, name, action) == ("svc:access-bot", "access-bot (service)",
                                     "service_write_refused")
    assert d["subject"] == OFF and d["connection"] == "prod-orders"
    assert d["tier"] == "RO" and d["on_behalf_of"] == APPROVER
    assert d["request_ref"] == REF and d["idempotency_key"] == "k-1"
    assert d["via"] == "access-bot" and d["key_prefix"] == "1a2b3c4d"


def test_the_client_trace_goes_in_the_audit_row(st):
    r = _send(st, "POST", "/grants", _grant(), headers={"X-Request-ID": "card-7"})
    assert r.status_code == 201
    [(_, kw)] = _wrote(st)
    assert kw["audit_extra"]["x_request_id"] == "card-7"


# ---- 2. the body ---------------------------------------------------------------

@pytest.mark.parametrize("raw", [b"{", b"[1, 2]", b'"text"'])
def test_a_body_that_is_not_an_object_is_400(st, raw):
    h = dict(AUTH, **{"Idempotency-Key": "k-1",
                      "Content-Type": "application/json"})
    r = st["client"].post("/api/service/v1/grants", content=raw, headers=h)
    assert r.status_code == 400 and _code(r) == "bad_request", r.text


def test_an_unknown_field_is_refused_not_dropped(st):
    r = _post_grant(st, autoApprove=True)
    assert r.status_code == 400 and "Unknown field: autoApprove" in r.text


@pytest.mark.parametrize("over,needle", [
    ({"onBehalfOf": _DROP}, "onBehalfOf is required"),
    ({"onBehalfOf": "local:alice"}, "Slack user id"),
    ({"onBehalfOf": "svc:access-bot"}, "Slack user id"),
    ({"requestRef": _DROP}, "requestRef is required"),
    ({"requestRef": "http://chat.example.test/x"}, "https link"),
    ({"requestRef": "https://chat.example.test/a b"}, "https link"),
    ({"requestRef": "https://chat.example.test/<x>"}, "https link"),
    ({"requestRef": "https://x.test/" + "a" * 500}, "longer than 500"),
    ({"reason": "  "}, "reason is required"),
    ({"subject": "bob"}, "subject must be"),
    ({"subject": ["U0SUBJECT01"]}, "subject must be"),
    ({"connectionId": _DROP}, "connectionId is required"),
    ({"databases": _DROP}, "databases is required"),
    ({"databases": []}, "databases must be"),
    ({"databases": "orders"}, "databases must be"),
    ({"databases": ["x"] * 51}, "databases must be"),
    ({"tier": "admin"}, "tier must be"),
    ({"expiresAt": _DROP}, "expiresAt is required"),
    ({"expiresAt": "next week"}, "ISO-8601"),
    ({"expiresAt": "2020-01-01T00:00:00Z"}, "in the past"),
    ({"expiresAt": None}, "expiresAt is required"),
])
def test_a_bad_grant_body_is_400(st, over, needle):
    r = _post_grant(st, **over)
    assert r.status_code == 400 and _code(r) == "bad_request", r.text
    assert needle in r.json()["error"]["message"]
    assert _wrote(st) == []


def test_a_grant_end_past_the_default_length_is_400(st):
    st["settings"]["access_grant_default_days"] = "30"
    r = _post_grant(st, expiresAt=_in(31))
    assert r.status_code == 400 and "more than 30 days" in r.text
    assert _post_grant(st, expiresAt=_in(29)).status_code == 201


def test_null_databases_means_every_database(st):
    r = _post_grant(st, databases=None)
    assert r.status_code == 201 and r.json()["databases"] is None
    assert "(all databases)" in st["dms"][0][1]


def test_a_star_in_databases_means_every_database(st):
    r = _post_grant(st, databases=["orders", "*"])
    assert r.status_code == 201 and r.json()["databases"] is None


# ---- 3. grant checks, in order ---------------------------------------------------

@pytest.mark.parametrize("over,status,code", [
    ({"onBehalfOf": "U0NOTLIVE01"}, 403, "approver_invalid"),
    ({"onBehalfOf": SUBJECT}, 403, "self_grant_refused"),
    ({"subject": NOBODY}, 404, "not_found"),
    ({"subject": OFF}, 403, "needs_human"),
    ({"connectionId": "nope"}, 404, "not_found"),
    ({"connectionId": "gone"}, 404, "not_found"),
    ({"connectionId": "control"}, 403, "forbidden"),
    ({"connectionId": "prod-orders-ro"}, 400, "bad_request"),
    ({"tier": "DDL"}, 403, "needs_human"),
    ({"tier": "RW"}, 403, "needs_human"),
    ({"connectionId": "prod-vault"}, 403, "needs_human"),
    ({"connectionId": "test-core", "tier": "DDL"}, 403, "needs_human"),
])
def test_a_grant_refusal(st, over, status, code):
    r = _post_grant(st, **over)
    assert r.status_code == status and _code(r) == code, r.text
    assert _wrote(st) == [] and st["dms"] == []
    [(_, _, _, d)] = st["refused"]
    assert d["status"] == status and d["code"] == code


def test_an_admin_subject_needs_no_requester_row(st):
    st["admins"].add("U0ADMIN0002")
    assert _post_grant(st, subject="U0ADMIN0002").status_code == 201


def test_a_pod_lead_who_is_not_an_admin_cannot_approve(st):
    st["requesters"][LEAD] = True
    r = _post_grant(st, onBehalfOf=LEAD)
    assert r.status_code == 403 and _code(r) == "approver_out_of_scope", r.text


def test_an_approver_who_holds_only_the_role_passes_step_8(st):
    # Not a requester and not an admin, but holds an approval role: step 8
    # passes, and the scope check refuses.
    r = _post_grant(st, onBehalfOf=LEAD)
    assert _code(r) == "approver_out_of_scope", r.text


def test_the_approver_check_gets_the_tier_target_and_person(st, monkeypatch):
    seen = []
    monkeypatch.setattr(admins, "can_approve",
                        lambda p, req: seen.append((p, req)) or True)
    assert _post_grant(st, connectionId="test-core", tier="RW").status_code == 201
    assert seen == [(APPROVER, {"required_tier": "rw", "target_server_id": 3,
                                "requester_slack_id": SUBJECT})]


@pytest.fixture
def jr(st, monkeypatch):
    """The approver is a Jr DBA. `jr["held"]` is what the person has now."""
    from queryhub import jr_dba, teams
    seen = {"held": None}
    monkeypatch.setattr(jr_dba, "is_jr", lambda p: p == APPROVER)
    monkeypatch.setattr(teams, "effective_grant_for_user", lambda p, t: seen["held"])
    monkeypatch.setattr(db, "fetch_all", lambda *a, **k: [])
    return seen


def test_a_jr_dba_approves_only_read_access(st, jr):
    """The same rule as on the web pages (admin_changes.py, rule 6), also when
    `can_approve` says yes to more (a power grant)."""
    _live(st)
    refused = (
        _post_grant(st, connectionId="test-core", tier="RW"),
        _send(st, "DELETE", f"/grants/u:{SUBJECT}:1", _side(), key="k-2"),
        _send(st, "POST", "/auto-approve", _auto(), key="k-3"),
        # An earlier end takes access away.
        _send(st, "PATCH", f"/grants/u:{SUBJECT}:1", _side(expiresAt=_in(1)), key="k-4"))
    for r in refused:
        assert r.status_code == 403 and _code(r) == "approver_out_of_scope", r.text
        assert "Jr DBA" in r.json()["error"]["message"]
    assert _wrote(st) == [] and st["dms"] == []
    assert _post_grant(st, key="k-5").status_code == 201
    assert _send(st, "PATCH", f"/grants/u:{SUBJECT}:1", _side(expiresAt=_in(30)),
                 key="k-6").status_code == 200
    assert [c[0] for c in _wrote(st)] == ["grant_in", "extend"]


def test_a_jr_dba_never_lowers_a_person_with_more_than_ro(st, jr):
    jr["held"] = {"mode": "rw", "allowed_databases": None, "source": "team"}
    r = _post_grant(st)
    assert r.status_code == 403 and _code(r) == "approver_out_of_scope", r.text
    assert "more than RO" in r.json()["error"]["message"] and _wrote(st) == []


def test_a_jr_dba_does_not_extend_a_write_grant(st, jr):
    _live(st, mode="rw", tid=3)
    r = _send(st, "PATCH", f"/grants/u:{SUBJECT}:3", _side(expiresAt=_in(30)))
    assert r.status_code == 403 and _code(r) == "approver_out_of_scope", r.text
    assert _wrote(st) == []


# ---- 4. PATCH and DELETE a grant ---------------------------------------------------

def _live(st, ends_in=3.0, ended=False, mode="ro", tid=1):
    st["live"][(SUBJECT, tid)] = {
        "mode": mode, "allowed_databases": None, "expires_at": _at(ends_in),
        "ended": ended}


def test_patch_moves_the_end_and_audits(st):
    _live(st)
    new = _in(20)
    r = _send(st, "PATCH", f"/grants/u:{SUBJECT}:1", _side(expiresAt=new))
    assert r.status_code == 200, r.text
    assert r.json()["applied"] is True and r.json()["tier"] == "RO"
    [(_, subject, tid, end)] = _wrote(st)
    assert (subject, tid) == (SUBJECT, 1)
    [(actor, name, action, d)] = st["audit"]
    assert actor == "svc:access-bot" and action == "grant_expiry_changed"
    assert d["grant_id"] == f"u:{SUBJECT}:1" and d["on_behalf_of"] == APPROVER
    assert d["note"].startswith(f"Extended u:{SUBJECT}:1")
    assert "now ends" in st["dms"][0][1]


@pytest.mark.parametrize("gid,status,code", [
    ("t:3:1", 400, "bad_request"),
    ("x:1", 400, "bad_request"),
    (f"u:{SUBJECT}:9", 404, "not_found"),
    (f"u:{SUBJECT}:2", 403, "forbidden"),
])
def test_patch_refusals(st, gid, status, code):
    _live(st)
    r = _send(st, "PATCH", f"/grants/{gid}", _side(expiresAt=_in(9)))
    assert r.status_code == status and _code(r) == code, r.text


def test_patch_with_no_live_grant_is_404(st):
    r = _send(st, "PATCH", f"/grants/u:{SUBJECT}:1", _side(expiresAt=_in(9)))
    assert r.status_code == 404 and _code(r) == "not_found"


def test_patch_on_an_ended_grant_is_409(st):
    _live(st, ends_in=-1, ended=True)
    r = _send(st, "PATCH", f"/grants/u:{SUBJECT}:1", _side(expiresAt=_in(9)))
    assert r.status_code == 409 and _code(r) == "grant_ended", r.text
    assert _wrote(st) == []


def test_patch_on_production_rw_needs_a_person(st):
    _live(st, mode="rw")
    r = _send(st, "PATCH", f"/grants/u:{SUBJECT}:1", _side(expiresAt=_in(9)))
    assert r.status_code == 403 and _code(r) == "needs_human"


def test_patch_takes_only_the_end(st):
    _live(st)
    r = _send(st, "PATCH", f"/grants/u:{SUBJECT}:1",
              _side(expiresAt=_in(9), tier="RW"))
    assert r.status_code == 400 and "Unknown field: tier" in r.text


def test_delete_revokes_and_tells_both_people(st):
    _live(st)
    r = _send(st, "DELETE", f"/grants/u:{SUBJECT}:1", _side())
    assert r.status_code == 204, r.text
    [(_, kw)] = _wrote(st)
    assert kw["actor_id"] == "svc:access-bot" and kw["grantee_id"] == SUBJECT
    assert kw["actor_name"] == "Access-bot (for Approver One)"
    assert kw["audit_extra"]["on_behalf_of"] == APPROVER
    [(kind, args, kwargs)] = st["grantee_dms"]
    assert kind == "revoked" and args[:3] == (SUBJECT, APPROVER, "prod-orders")
    assert kwargs["via"] == "Access-bot"
    assert "removed the RO access" in st["dms"][0][1]
    assert st["store"][("access-bot", "k-1")]["status"] == 204
    again = _send(st, "DELETE", f"/grants/u:{SUBJECT}:1", _side())
    assert again.status_code == 204
    assert again.headers.get("Idempotent-Replay") == "true"
    assert len(_wrote(st)) == 1


def test_delete_has_no_subject_rule_and_takes_a_replica(st):
    st["live"][(OFF, 4)] = {"mode": "ro", "allowed_databases": None,
                            "expires_at": _at(3), "ended": False}
    r = _send(st, "DELETE", f"/grants/u:{OFF}:4", _side())
    assert r.status_code == 204, r.text


def test_delete_of_rw_on_production_is_allowed(st):
    _live(st, mode="rw")
    assert _send(st, "DELETE", f"/grants/u:{SUBJECT}:1", _side()).status_code == 204


def test_a_lost_race_on_delete_is_404_and_not_kept(st):
    _live(st)
    st["revoke_hit"] = False
    r = _send(st, "DELETE", f"/grants/u:{SUBJECT}:1", _side())
    assert r.status_code == 404 and _code(r) == "not_found", r.text
    assert st["store"] == {} and st["dms"] == [] and st["grantee_dms"] == []


# ---- 5. auto-approve ---------------------------------------------------------------

def test_an_auto_approve_rule_is_written_and_audited(st):
    r = _send(st, "POST", "/auto-approve", _auto())
    assert r.status_code == 201, r.text
    assert r.json()["id"] == "41" and r.json()["database"] == "orders"
    assert ("waiver", SUBJECT, "ro", 1, "orders", APPROVER) in st["calls"]
    [(actor, _, action, d)] = st["audit"]
    assert actor == "svc:access-bot" and action == "auto_approve_granted"
    assert d["grant_id"] == 41 and d["request_ref"] == REF
    assert st["dms"][0][1].startswith(
        "Access-bot used your approval: auto-approve up to RO on "
        "`prod-orders` (orders)")


@pytest.mark.parametrize("over,status,code", [
    ({"database": _DROP}, 400, "bad_request"),
    ({"database": ""}, 400, "bad_request"),
    ({"database": 5}, 400, "bad_request"),
    ({"tier": "DDL"}, 400, "tier_not_allowed"),
    ({"expiresAt": _DROP}, 400, "end_required"),
    ({"expiresAt": "2020-01-01T00:00:00Z"}, 400, "end_in_past"),
    ({"tier": "RW"}, 403, "needs_human"),
    ({"subject": OFF}, 403, "needs_human"),
    ({"connectionId": "control"}, 403, "forbidden"),
    ({"connectionId": "prod-orders-ro"}, 400, "bad_request"),
    ({"databases": ["orders"]}, 400, "bad_request"),
])
def test_an_auto_approve_refusal(st, over, status, code):
    r = _send(st, "POST", "/auto-approve", _auto(**over))
    assert r.status_code == status and _code(r) == code, r.text
    assert _wrote(st) == []


def test_auto_approve_end_too_far_is_400(st):
    st["settings"]["auto_approve_max_days"] = "7"
    r = _send(st, "POST", "/auto-approve", _auto(expiresAt=_in(8)))
    assert r.status_code == 400 and _code(r) == "end_too_far", r.text


def test_auto_approve_beyond_the_persons_reach_is_409(st):
    st["reach"] = [{"target": "prod-orders/orders", "connectionId": "prod-orders",
                    "databaseId": "orders", "reason": "They cannot query it."}]
    r = _send(st, "POST", "/auto-approve", _auto())
    assert r.status_code == 409 and _code(r) == "conflict", r.text
    assert r.json()["error"]["refused"][0]["connectionId"] == "prod-orders"


def test_auto_approve_null_database_means_every_database(st):
    r = _send(st, "POST", "/auto-approve", _auto(database=None))
    assert r.status_code == 201 and r.json()["database"] is None


def _rule(st, kind="legacy", **over):
    row = {"team_id": None, "subject": SUBJECT, "target_id": 1,
           "database_name": "orders", "tier": "ro", "ends": _at(3),
           "ended": False}
    row.update(over)
    if kind == "legacy":
        st["legacy"][12] = row
        return "12"
    st["ag"][12] = row
    return "ag:12"


@pytest.mark.parametrize("kind", ["legacy", "ag"])
def test_patch_moves_the_end_of_a_rule(st, kind):
    rid = _rule(st, kind)
    r = _send(st, "PATCH", f"/auto-approve/{rid}", _side(expiresAt=_in(9)))
    assert r.status_code == 200, r.text
    assert r.json()["id"] == rid
    table = "auto_approve_grants" if kind == "legacy" else "access_grant"
    [update] = [s for s in st["txns"][-1].sql if s.startswith(f"UPDATE {table}")]
    assert "RETURNING id" in update
    [(_, _, action, d)] = st["audit"]
    assert action == "auto_approve_expiry_changed" and d["grant_id"] == rid


@pytest.mark.parametrize("over,rid,status,code", [
    ({"team_id": 3}, None, 400, "bad_request"),
    ({"subject": None}, None, 404, "not_found"),
    ({"target_id": None}, None, 403, "needs_human"),
    ({"ended": True}, None, 409, "rule_ended"),
    ({"tier": "rw"}, None, 403, "needs_human"),
    ({}, "99", 404, "not_found"),
    ({}, "ag:x", 400, "bad_request"),
    ({}, "x", 400, "bad_request"),
])
def test_rule_patch_refusals(st, over, rid, status, code):
    made = _rule(st, **over)
    r = _send(st, "PATCH", f"/auto-approve/{rid or made}", _side(expiresAt=_in(9)))
    assert r.status_code == status and _code(r) == code, r.text
    assert st["audit"] == []


def test_a_rule_that_ends_during_the_call_is_409(st):
    rid = _rule(st)
    st["rule_hit"] = False
    r = _send(st, "PATCH", f"/auto-approve/{rid}", _side(expiresAt=_in(9)))
    assert r.status_code == 409 and _code(r) == "rule_ended", r.text
    assert st["store"] == {} and st["audit"] == []


@pytest.mark.parametrize("kind", ["legacy", "ag"])
def test_delete_removes_a_rule(st, kind):
    rid = _rule(st, kind)
    r = _send(st, "DELETE", f"/auto-approve/{rid}", _side())
    assert r.status_code == 204, r.text
    [(_, _, action, d)] = st["audit"]
    assert action == "auto_approve_revoked" and d["grant_id"] == rid
    assert "removed auto-approve up to RO" in st["dms"][0][1]


def test_delete_of_an_rw_rule_on_production_is_allowed(st):
    rid = _rule(st, tier="rw")
    assert _send(st, "DELETE", f"/auto-approve/{rid}", _side()).status_code == 204


def test_delete_of_a_rule_that_is_already_gone_is_404(st):
    rid = _rule(st)
    st["rule_hit"] = False
    r = _send(st, "DELETE", f"/auto-approve/{rid}", _side())
    assert r.status_code == 404 and _code(r) == "not_found"


# ---- 6. the rules apart from HTTP ---------------------------------------------------

def test_the_body_hash_ignores_key_order_and_space():
    a = service_writes.body_hash("post", "/p", {"a": 1, "b": [1, 2]})
    b = service_writes.body_hash("POST", "/p", {"b": [1, 2], "a": 1})
    assert a == b
    assert a != service_writes.body_hash("PATCH", "/p", {"a": 1, "b": [1, 2]})
    assert a != service_writes.body_hash("POST", "/q", {"a": 1, "b": [1, 2]})
    assert len(a) == 64


@pytest.mark.parametrize("key,ok", [
    ("k", True), ("x" * 128, True), ("x" * 129, False), ("", False),
    (None, False), ("a b", False), ("tab\t", False), ("é", False)])
def test_a_key_is_printable_ascii(key, ok):
    assert service_writes.valid_key(key) is ok


@pytest.mark.parametrize("tier,env,sao,ok", [
    ("ro", "production", False, True),
    ("rw", "staging", False, True),
    ("rw", "production", False, False),
    ("ddl", "staging", False, False),
    ("ro", "staging", True, False),
])
def test_the_tier_rule(tier, env, sao, ok):
    if ok:
        service_writes.tier_rule(tier=tier, env=env, super_admin_only=sao)
    else:
        with pytest.raises(service_writes.Refused) as e:
            service_writes.tier_rule(tier=tier, env=env, super_admin_only=sao)
        assert e.value.status == 403 and e.value.code == "needs_human"


def test_the_message_names_the_service_and_the_approver():
    text = grants.grant_message(["prod-orders"], "ro", None, APPROVER,
                                via="Kahya")
    assert f"by <@{APPROVER}> via Kahya" in text
    assert "via" not in grants.grant_message(["prod-orders"], "ro", None, APPROVER)


def test_the_display_name():
    assert service_writes.display_name("kahya") == "Kahya"
    assert service_writes.display_name("access-bot") == "Access-bot"


# ---- 7. the System configuration screen ------------------------------------------

def test_the_two_settings_are_on_the_service_door_card():
    from queryhub.web import config_admin as ca
    assert ca._TYPES["service_access_write"] == "str"
    assert ca._TYPES["service_write_max_per_hour"] == "int"
    [keys] = [k for gid, _, k in ca._GROUPS if gid == "service"]
    assert keys == ["service_door_enabled", "service_access_write",
                    "service_write_max_per_hour", "service_dm_max_per_hour",
                    "service_sql_mode", "service_sql_allowed_sources",
                    "service_sql_max_per_hour"]


@pytest.mark.parametrize("raw,saved", [
    ("off", "off"), ("Shadow", "shadow"), (" staging ", "staging"), ("on", "on"),
    ("true", None), ("yes", None), ("", None)])
def test_the_mode_saves_only_a_known_value(raw, saved):
    from queryhub.web import config_admin as ca
    assert ca._coerce(raw, "str", "off", key="service_access_write") == saved


@pytest.mark.parametrize("raw,saved", [
    ("1", "1"), ("20", "20"), ("1000", "1000"), ("0", None), ("1001", None)])
def test_the_limit_saves_only_1_to_1000(raw, saved):
    from queryhub.web import config_admin as ca
    assert ca._coerce(raw, "int", "20", key="service_write_max_per_hour") == saved
