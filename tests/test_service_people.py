"""The service door's writes for teams and new people (contract 4.6 and 4.7).

test_service_writes.py proves the shared pipeline (the off switch, the rate
limit, the Idempotency-Key, shadow and the refusal rows) on the grant routes.
This file proves the three routes of this release through the real app:

1. POST /people/{principal}/teams/{teamId}: add a manual membership.
2. DELETE /people/{principal}/teams/{teamId}: remove a manual membership.
3. POST /people: add a person that QueryHub does not have.

and the rules in `service_writes` that they decide with. The DB is a fake:
the routes see `team_row`, `team_access`, `membership` and the writers as
stubs. test_integration_service_people.py runs their SQL on a real DB.
"""
import hashlib
import json
import logging
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from queryhub import admins, audit, db, grants, requesters, service_writes
from queryhub import config as cfg
from queryhub.web import app as web_app

KEY = "qhs_1a2b3c4d_" + "A" * 43
AUTH = {"Authorization": f"Bearer {KEY}"}

SUBJECT = "U0SUBJECT01"
APPROVER = "U0APPROVER1"
LEAD = "U0PODLEAD01"
OFF = "U0DISABLED1"
NOBODY = "U0UNKNOWN01"
NEWBIE = "U0NEWBIE001"
REF = "https://chat.example.test/archives/C1/p1"

# Team 10 gives RO on a production connection and RW on a staging one.
# Team 11 gives nothing. Team 12 gives only staging access.
TEAMS = {10: {"id": 10, "name": "Orders", "source": "pod-sync"},
         11: {"id": 11, "name": "Empty", "source": None},
         12: {"id": 12, "name": "Testers", "source": None}}


def _row(target_id, alias, tier, *, auto=False, everywhere=False, sao=False):
    return {"target_id": None if everywhere else target_id,
            "alias": None if everywhere else alias, "tier": tier,
            "auto_approve": auto, "all_targets": everywhere,
            "super_admin_only": sao}


ACCESS = {10: [_row(1, "prod-orders", "ro"), _row(3, "test-core", "rw"),
               _row(1, "prod-orders", "ro", auto=True)],
          11: [],
          12: [_row(3, "test-core", "rw")]}


class _Cur:
    """The cursor of one fake transaction. A kept answer is written only
    when the transaction ends without an error, as a real rollback does."""

    def __init__(self, st):
        self.st, self.pending, self._next = st, {}, None

    def execute(self, sql, params=None):
        self._next = None
        if "FROM service_idempotency" in sql and sql.lstrip().startswith("SELECT"):
            self._next = self.st["store"].get(tuple(params))
        elif sql.startswith("INSERT INTO service_idempotency"):
            name, key, digest, status, response = params
            self.pending[(name, key)] = {
                "body_sha256": digest, "status": status,
                "response": json.loads(response) if response else None}

    def fetchone(self):
        return self._next


@pytest.fixture
def st(monkeypatch):
    logging.disable(logging.CRITICAL)
    monkeypatch.setattr(db, "init_pool", lambda: None)
    from queryhub.slack_app import notifications
    monkeypatch.setattr(notifications, "dm_all_admins", lambda *a, **k: None)
    s = {
        "settings": {"service_door_enabled": "on", "service_access_write": "on",
                     "service_write_max_per_hour": "20",
                     "web_allowed_email_domain": "example.test"},
        "writes": 0, "store": {}, "audit": [], "refused": [], "dms": [],
        "calls": [],
        "requesters": {SUBJECT: True, APPROVER: True, OFF: False},
        "admins": {APPROVER}, "approval_role": {APPROVER, LEAD},
        "can_approve": True, "members": {}, "teams": dict(TEAMS),
        "access": {k: list(v) for k, v in ACCESS.items()},
        "slack": {NEWBIE: {"name": "New Person", "email": "new@example.test",
                           "tz": "Europe/Istanbul"}},
        "add_hit": True, "remove_hit": True, "person_hit": True,
    }

    def fetch_one(sql, params=None):
        if "FROM service_principal" in sql:
            if params[1] != "1a2b3c4d":
                return None
            return {"id": 7, "name": "access-bot", "key_prefix": "1a2b3c4d",
                    "key_sha256": hashlib.sha256(KEY.encode()).hexdigest(),
                    "scopes": ["access:read", "access:write"], "stale": False}
        if "FROM audit_log" in sql:
            return {"n": s["writes"]}
        if "FROM service_idempotency" in sql:
            return s["store"].get(tuple(params))
        if "COALESCE(r.name, a.name)" in sql:
            return {"name": "Approver One" if params[0] == APPROVER else None}
        if "FROM requesters WHERE slack_user_id" in sql:
            v = s["requesters"].get(params[0])
            return None if v is None else {"enabled": v}
        raise AssertionError(f"unexpected fetch_one: {sql[:80]}")

    @contextmanager
    def transaction():
        cur = _Cur(s)
        yield cur
        s["store"].update(cur.pending)

    def slack_account(uid):
        if uid not in s["slack"]:
            raise service_writes.Refused(403, "slack_account_invalid", "Refused: no.")
        return dict(s["slack"][uid])

    def add_member_in(cur, subject, team_id, obo):
        s["calls"].append(("add_member", subject, team_id, obo))
        return s["add_hit"]

    def remove_member_in(cur, subject, team_id):
        s["calls"].append(("remove_member", subject, team_id))
        return s["remove_hit"]

    def add_person_in(cur, subject, profile, added_by):
        s["calls"].append(("add_person", subject, profile, added_by))
        return s["person_hit"]

    monkeypatch.setattr(db, "fetch_one", fetch_one)
    monkeypatch.setattr(db, "execute", lambda *a, **k: None)
    monkeypatch.setattr(db, "transaction", transaction)
    monkeypatch.setattr(cfg, "get_setting", lambda k, d=None: s["settings"].get(k, d))
    monkeypatch.setattr(admins, "is_admin", lambda p: p in s["admins"])
    monkeypatch.setattr(admins, "holds_approval_role",
                        lambda p: p in s["approval_role"])
    monkeypatch.setattr(admins, "can_approve",
                        lambda p, req: s["can_approve"] and p in s["admins"])
    monkeypatch.setattr(requesters, "is_allowed",
                        lambda p: bool(s["requesters"].get(p)) or p in s["admins"])
    monkeypatch.setattr(grants, "control_plane_target_ids", lambda: {2})
    monkeypatch.setattr(service_writes, "team_row", lambda tid: s["teams"].get(tid))
    monkeypatch.setattr(service_writes, "team_access",
                        lambda tid: list(s["access"].get(tid, [])))
    monkeypatch.setattr(service_writes, "membership",
                        lambda subject, tid: s["members"].get((subject, tid)))
    monkeypatch.setattr(service_writes, "slack_account", slack_account)
    monkeypatch.setattr(service_writes, "add_member_in", add_member_in)
    monkeypatch.setattr(service_writes, "remove_member_in", remove_member_in)
    monkeypatch.setattr(service_writes, "add_person_in", add_person_in)
    monkeypatch.setattr(audit, "log_in", lambda cur, rid, actor, name, action, d:
                        s["audit"].append((actor, name, action, d)))
    monkeypatch.setattr(audit, "log", lambda rid, actor, name, action, d:
                        s["refused"].append((actor, name, action, d)))
    monkeypatch.setattr(service_writes, "send_dm",
                        lambda uid, text: s["dms"].append((uid, text)))
    with TestClient(web_app.create_app()) as c:
        s["client"] = c
        yield s


_DROP = object()


def _side(**over):
    body = {"onBehalfOf": APPROVER, "requestRef": REF, "reason": "ticket"}
    body.update(over)
    return {k: v for k, v in body.items() if v is not _DROP}


def _person(**over):
    body = {"principal": NEWBIE, "teams": ["12"], **_side()}
    body.update(over)
    return {k: v for k, v in body.items() if v is not _DROP}


def _code(r):
    return (r.json().get("error") or {}).get("code")


def _send(st, method, path, body, key="k-1"):
    h = dict(AUTH)
    if key is not None:
        h["Idempotency-Key"] = key
    return st["client"].request(method, f"/api/service/v1{path}", json=body,
                                headers=h)


def _join(st, team="10", who=SUBJECT, key="k-1", **over):
    return _send(st, "POST", f"/people/{who}/teams/{team}", _side(**over), key=key)


def _leave(st, team="10", who=SUBJECT, key="k-1", **over):
    return _send(st, "DELETE", f"/people/{who}/teams/{team}", _side(**over), key=key)


def _add(st, key="k-1", **over):
    return _send(st, "POST", "/people", _person(**over), key=key)


def _refused_code(st):
    [(_, _, action, d)] = st["refused"]
    assert action == "service_write_refused"
    return d["code"]


# ---- 1. add a membership ---------------------------------------------------------

def test_a_membership_is_written_audited_kept_and_told(st):
    r = _join(st)
    assert r.status_code == 201, r.text
    got = r.json()
    assert got["applied"] is True and got["mode"] == "on"
    assert got["teamId"] == "10" and got["team"] == "Orders"
    assert got["source"] == "manual" and got["env"] == "production"
    assert got["gives"] == [
        {"connectionId": "prod-orders", "env": "production", "tier": "RO",
         "autoApprove": False},
        {"connectionId": "prod-orders", "env": "production", "tier": "RO",
         "autoApprove": True},
        {"connectionId": "test-core", "env": "staging", "tier": "RW",
         "autoApprove": False}]
    assert st["calls"] == [("add_member", SUBJECT, 10, APPROVER)]
    [(actor, name, action, d)] = st["audit"]
    assert actor == "svc:access-bot" and name == "Access-bot (for Approver One)"
    assert action == "team_member_added"
    assert d["slack_id"] == SUBJECT and d["team_id"] == 10 and d["team"] == "Orders"
    assert d["source"] == "manual" and d["on_behalf_of"] == APPROVER
    assert d["request_ref"] == REF and d["idempotency_key"] == "k-1"
    assert st["store"][("access-bot", "k-1")]["status"] == 201
    [(uid, text)] = st["dms"]
    assert uid == APPROVER
    assert text.startswith(f"Access-bot used your approval: added <@{SUBJECT}> "
                           "to team `Orders`.")
    assert st["refused"] == []


def test_a_membership_replay_writes_nothing_more(st):
    first = _join(st)
    again = _join(st)
    assert again.status_code == 201 and again.json() == first.json()
    assert again.headers.get("Idempotent-Replay") == "true"
    assert len(st["calls"]) == 1 and len(st["audit"]) == 1 and len(st["dms"]) == 1


def test_a_membership_dry_run_writes_nothing(st):
    r = _join(st, key=None, dryRun=True, onBehalfOf=_DROP)
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["applied"] is False and got["approverChecked"] is False
    assert got["plan"]["teamId"] == "10"
    assert st["calls"] == [] and st["audit"] == [] and st["refused"] == []


def test_a_membership_in_shadow_writes_a_plan_row(st):
    st["settings"]["service_access_write"] = "shadow"
    r = _join(st)
    assert r.status_code == 200 and r.json()["applied"] is False, r.text
    [(_, _, action, d)] = st["audit"]
    assert action == "service_write_planned"
    assert d["op"] == "team_member_add" and d["tier"] is None
    assert d["target_id"] is None and d["plan"]["teamId"] == "10"
    assert st["calls"] == [] and st["dms"] == []


@pytest.mark.parametrize("team", ["abc", "0", "-3", "1.5"])
def test_a_bad_team_id_is_refused(st, team):
    r = _join(st, team=team)
    assert r.status_code == 400 and _code(r) == "bad_request", r.text
    assert _refused_code(st) == "bad_request" and st["calls"] == []


def test_a_membership_body_takes_no_other_field(st):
    r = _join(st, teamId="10")
    assert r.status_code == 400 and "Unknown field: teamId" in r.text


def test_a_bad_principal_in_the_path_is_refused(st):
    r = _join(st, who="not-a-person")
    assert r.status_code == 400 and _code(r) == "bad_request", r.text


@pytest.mark.parametrize("obo,code", [(NOBODY, "approver_invalid"),
                                      (SUBJECT, "self_grant_refused")])
def test_the_approver_must_be_a_live_other_person(st, obo, code):
    r = _join(st, onBehalfOf=obo)
    assert r.status_code == 403 and _code(r) == code, r.text
    assert st["calls"] == []


@pytest.mark.parametrize("who,status,code", [(NOBODY, 404, "not_found"),
                                             (OFF, 403, "needs_human")])
def test_a_membership_needs_a_live_person(st, who, status, code):
    r = _join(st, who=who)
    assert r.status_code == status and _code(r) == code, r.text


def test_an_unknown_team_is_not_found(st):
    r = _join(st, team="99")
    assert r.status_code == 404 and _code(r) == "not_found", r.text


@pytest.mark.parametrize("row,word", [
    (_row(1, "prod-orders", "ddl"), "DDL"),
    (_row(1, "prod-orders", "rw"), "RW on a production"),
    (_row(6, "prod-vault", "ro", sao=True), "super-admin"),
    (_row(None, None, "ro", everywhere=True), "every connection"),
    (_row(2, "control", "ro"), "control-plane"),
    (_row(1, "prod-orders", "rw", auto=True), "RW on a production"),
])
def test_a_team_that_gives_too_much_needs_a_person(st, row, word):
    st["access"][10] = [_row(3, "test-core", "ro"), row]
    r = _join(st)
    assert r.status_code == 403 and _code(r) == "needs_human", r.text
    assert word in r.json()["error"]["message"]
    assert st["calls"] == []


def test_rw_on_staging_and_ro_on_production_pass(st):
    st["access"][10] = [_row(3, "test-core", "rw"), _row(1, "prod-orders", "ro")]
    assert _join(st).status_code == 201


def test_a_pod_lead_who_is_not_an_admin_cannot_add_a_member(st):
    st["requesters"][LEAD] = True
    r = _join(st, onBehalfOf=LEAD)
    assert r.status_code == 403 and _code(r) == "approver_out_of_scope", r.text


def test_an_admin_out_of_scope_cannot_add_a_member(st):
    st["can_approve"] = False
    r = _join(st)
    assert r.status_code == 403 and _code(r) == "approver_out_of_scope", r.text


def test_an_empty_team_still_needs_an_admin(st):
    st["can_approve"] = False
    assert _join(st, team="11").status_code == 201
    st["requesters"][LEAD] = True
    r = _join(st, team="11", onBehalfOf=LEAD, key="k-2")
    assert r.status_code == 403 and _code(r) == "approver_out_of_scope", r.text


def test_the_approver_is_checked_for_each_connection_and_tier(st, monkeypatch):
    asked = []
    monkeypatch.setattr(admins, "can_approve",
                        lambda p, req: asked.append(req) or True)
    assert _join(st).status_code == 201
    assert sorted((a["target_server_id"], a["required_tier"]) for a in asked) == [
        (1, "ro"), (3, "rw")]
    assert all(a["requester_slack_id"] == SUBJECT for a in asked)


def test_a_member_already_gets_409_with_the_source(st):
    st["members"][(SUBJECT, 10)] = {"source": "people", "is_lead": False}
    r = _join(st)
    assert r.status_code == 409 and _code(r) == "already_member", r.text
    assert r.json()["error"]["source"] == "people"


def test_a_race_on_the_insert_is_409_and_keeps_nothing(st):
    st["add_hit"] = False
    r = _join(st)
    assert r.status_code == 409 and _code(r) == "already_member", r.text
    assert st["store"] == {} and st["dms"] == []


def test_staging_mode_refuses_a_team_with_production_access(st):
    st["settings"]["service_access_write"] = "staging"
    r = _join(st)
    assert r.status_code == 403 and _code(r) == "service_write_staging_only", r.text
    assert _join(st, team="12", key="k-2").status_code == 201
    assert _join(st, team="11", key="k-3").status_code == 201


# ---- 2. remove a membership ------------------------------------------------------

def test_a_manual_membership_is_removed_audited_and_told(st):
    st["members"][(SUBJECT, 10)] = {"source": "manual", "is_lead": False}
    r = _leave(st)
    assert r.status_code == 204, r.text
    assert st["calls"] == [("remove_member", SUBJECT, 10)]
    [(_, _, action, d)] = st["audit"]
    assert action == "team_member_removed"
    assert d["team_id"] == 10 and d["source"] == "manual"
    [(uid, text)] = st["dms"]
    assert uid == APPROVER and f"removed <@{SUBJECT}> from team `Orders`" in text


def test_removing_a_person_who_is_not_a_member_is_not_found(st):
    r = _leave(st)
    assert r.status_code == 404 and _code(r) == "not_found", r.text


@pytest.mark.parametrize("source", ["people", "idp"])
def test_a_sync_membership_is_not_removed(st, source):
    st["members"][(SUBJECT, 10)] = {"source": source, "is_lead": False}
    r = _leave(st)
    assert r.status_code == 409 and _code(r) == "managed_by_sync", r.text
    assert r.json()["error"]["source"] == source
    assert st["calls"] == []


def test_a_lead_is_not_removed_by_a_service(st):
    st["members"][(SUBJECT, 10)] = {"source": "manual", "is_lead": True}
    r = _leave(st)
    assert r.status_code == 403 and _code(r) == "needs_human", r.text


def test_a_removal_is_allowed_from_a_team_with_ddl(st):
    st["access"][10] = [_row(1, "prod-orders", "ddl")]
    st["members"][(SUBJECT, 10)] = {"source": "manual", "is_lead": False}
    assert _leave(st).status_code == 204


def test_a_removal_from_a_team_with_access_everywhere_needs_a_person(st):
    st["access"][10] = [_row(None, None, "ro", everywhere=True)]
    st["members"][(SUBJECT, 10)] = {"source": "manual", "is_lead": False}
    r = _leave(st)
    assert r.status_code == 403 and _code(r) == "needs_human", r.text


def test_a_removal_has_no_check_on_the_person(st):
    st["members"][(OFF, 10)] = {"source": "manual", "is_lead": False}
    assert _leave(st, who=OFF).status_code == 204


def test_a_removal_needs_an_approver_in_scope(st):
    st["members"][(SUBJECT, 10)] = {"source": "manual", "is_lead": False}
    st["can_approve"] = False
    r = _leave(st)
    assert r.status_code == 403 and _code(r) == "approver_out_of_scope", r.text


def test_a_row_that_changed_under_the_removal_is_404(st):
    st["members"][(SUBJECT, 10)] = {"source": "manual", "is_lead": False}
    st["remove_hit"] = False
    r = _leave(st)
    assert r.status_code == 404 and _code(r) == "not_found", r.text
    assert st["store"] == {} and st["dms"] == []


# ---- 3. a new person -------------------------------------------------------------

def test_a_new_person_is_written_with_teams_audited_and_told(st):
    r = _add(st)
    assert r.status_code == 201, r.text
    got = r.json()
    assert got["principal"] == NEWBIE and got["name"] == "New Person"
    assert got["env"] == "staging"
    assert got["teams"] == [{"id": "12", "name": "Testers", "gives": [
        {"connectionId": "test-core", "env": "staging", "tier": "RW",
         "autoApprove": False}]}]
    assert st["calls"] == [
        ("add_person", NEWBIE, {"name": "New Person", "email": "new@example.test",
                                "tz": "Europe/Istanbul"}, APPROVER),
        ("add_member", NEWBIE, 12, APPROVER)]
    [(_, _, action, d)] = st["audit"]
    assert action == "person_added"
    assert d["principal"] == NEWBIE and d["team_ids"] == [12]
    assert d["teams"] == ["Testers"] and d["on_behalf_of"] == APPROVER
    [(uid, text)] = st["dms"]
    assert uid == APPROVER
    assert f"added <@{NEWBIE}> to QueryHub with the teams `Testers`" in text


def test_a_new_person_without_teams(st):
    r = _add(st, teams=_DROP)
    assert r.status_code == 201 and r.json()["teams"] == [], r.text
    assert [c[0] for c in st["calls"]] == ["add_person"]
    assert st["dms"][0][1].endswith("If you did not approve this, tell the DBA team.")
    assert "with the teams" not in st["dms"][0][1]


def test_a_pod_lead_adds_a_person_without_teams_only(st):
    st["requesters"][LEAD] = True
    assert _add(st, teams=[], onBehalfOf=LEAD).status_code == 201
    st["slack"]["U0NEWBIE002"] = dict(st["slack"][NEWBIE])
    r = _add(st, onBehalfOf=LEAD, key="k-2", principal="U0NEWBIE002")
    assert r.status_code == 403 and _code(r) == "approver_out_of_scope", r.text


def test_an_approver_without_a_role_cannot_add_a_person(st):
    st["requesters"]["U0PLAIN0001"] = True
    r = _add(st, onBehalfOf="U0PLAIN0001", teams=[])
    assert r.status_code == 403 and _code(r) == "approver_out_of_scope", r.text
    assert st["calls"] == []


@pytest.mark.parametrize("principal", ["local:someone", "", None, 12, "lower"])
def test_a_new_person_is_a_slack_id(st, principal):
    r = _add(st, principal=principal)
    assert r.status_code == 400 and _code(r) == "bad_request", r.text


def test_a_local_account_gets_a_clear_message(st):
    r = _add(st, principal="local:someone")
    assert "password" in r.json()["error"]["message"]


@pytest.mark.parametrize("who,status,code", [(SUBJECT, 409, "person_exists"),
                                             (APPROVER, 409, "person_exists"),
                                             (OFF, 403, "needs_human")])
def test_a_known_person_is_not_added_again(st, who, status, code):
    st["slack"][who] = st["slack"][NEWBIE]
    r = _add(st, principal=who, onBehalfOf=APPROVER if who != APPROVER else LEAD)
    assert r.status_code == status and _code(r) == code, r.text


def test_a_slack_account_that_is_not_a_person_is_refused(st):
    st["slack"].pop(NEWBIE)
    r = _add(st)
    assert r.status_code == 403 and _code(r) == "slack_account_invalid", r.text


@pytest.mark.parametrize("email", ["new@other.test", None, ""])
def test_a_person_outside_the_domain_is_refused(st, email):
    st["slack"][NEWBIE]["email"] = email
    r = _add(st)
    assert r.status_code == 403 and _code(r) == "outside_domain", r.text
    assert st["calls"] == []


def test_no_domain_setting_checks_nothing(st):
    st["settings"]["web_allowed_email_domain"] = ""
    st["slack"][NEWBIE]["email"] = None
    assert _add(st).status_code == 201


def test_each_team_of_a_new_person_passes_the_team_rules(st):
    r = _add(st, teams=["12", 99])
    assert r.status_code == 404 and _code(r) == "not_found", r.text
    st["access"][12] = [_row(1, "prod-orders", "rw")]
    r = _add(st, teams=[12], key="k-2")
    assert r.status_code == 403 and _code(r) == "needs_human", r.text
    assert st["calls"] == []


def test_the_teams_of_a_new_person_are_checked_and_deduplicated(st):
    r = _add(st, teams=[12, "12", 11])
    assert r.status_code == 201, r.text
    assert [c[2] for c in st["calls"] if c[0] == "add_member"] == [12, 11]


@pytest.mark.parametrize("teams", ["12", [True], ["x"], list(range(1, 22))])
def test_bad_teams_are_refused(st, teams):
    r = _add(st, teams=teams)
    assert r.status_code == 400 and _code(r) == "bad_request", r.text


def test_staging_mode_takes_a_new_person_with_staging_teams_only(st):
    st["settings"]["service_access_write"] = "staging"
    assert _add(st).status_code == 201
    st["slack"]["U0NEWBIE002"] = dict(st["slack"][NEWBIE])
    r = _add(st, principal="U0NEWBIE002", teams=[10], key="k-2")
    assert r.status_code == 403 and _code(r) == "service_write_staging_only", r.text


def test_a_race_on_the_new_person_is_409(st):
    st["person_hit"] = False
    r = _add(st)
    assert r.status_code == 409 and _code(r) == "person_exists", r.text
    assert st["store"] == {} and st["dms"] == []


def test_a_new_person_dry_run_without_an_approver(st):
    r = _add(st, key=None, dryRun=True, onBehalfOf=_DROP)
    assert r.status_code == 200, r.text
    assert r.json()["approverChecked"] is False
    assert r.json()["plan"]["teams"][0]["id"] == "12"
    assert st["calls"] == [] and st["refused"] == []


# ---- 4. the rules apart from HTTP --------------------------------------------------

def test_the_new_actions_count_for_the_rate_limit():
    assert {"team_member_added", "team_member_removed",
            "person_added"} <= set(service_writes.COUNTED_ACTIONS)


@pytest.mark.parametrize("rows,env", [
    ([], "staging"),
    ([_row(3, "test-core", "rw")], "staging"),
    ([_row(3, "test-core", "rw"), _row(1, "prod-orders", "ro")], "production"),
    ([_row(None, None, "ro", everywhere=True)], "production"),
])
def test_the_env_of_a_team(rows, env):
    assert service_writes.access_env(rows) == env


def test_the_summary_drops_duplicates_and_sorts():
    rows = [_row(3, "test-core", "rw"), _row(1, "prod-orders", "ro"),
            _row(1, "prod-orders", "ro"), _row(None, None, "ro", everywhere=True)]
    assert service_writes.access_summary(rows) == [
        {"connectionId": None, "env": "production", "tier": "RO",
         "autoApprove": False},
        {"connectionId": "prod-orders", "env": "production", "tier": "RO",
         "autoApprove": False},
        {"connectionId": "test-core", "env": "staging", "tier": "RW",
         "autoApprove": False}]


@pytest.mark.parametrize("domain,email,ok", [
    ("", None, True), ("example.test", "a@example.test", True),
    ("@Example.TEST", "A@EXAMPLE.test", True), ("example.test", "a@other.test", False),
    ("example.test", None, False), ("example.test", "no-at-sign", False),
])
def test_check_domain(monkeypatch, domain, email, ok):
    monkeypatch.setattr(cfg, "get_setting",
                        lambda k, d=None: domain if k == "web_allowed_email_domain" else d)
    if ok:
        service_writes.check_domain(email)
    else:
        with pytest.raises(service_writes.Refused) as e:
            service_writes.check_domain(email)
        assert e.value.code == "outside_domain"


def _fake_slack(monkeypatch, answer):
    """users.info answers `answer`: a dict for the user, or an exception."""
    import slack_sdk.errors
    import slack_sdk.web

    class Client:
        def __init__(self, **kw):
            pass

        def users_info(self, user):
            if isinstance(answer, Exception):
                raise answer
            return {"user": answer}

    monkeypatch.setattr(slack_sdk.web, "WebClient", Client)
    monkeypatch.setattr(cfg, "ENV", SimpleNamespace(slack_enabled=True,
                                                    slack_bot_token="xoxb-test"))


def test_slack_account_reads_a_person(monkeypatch):
    _fake_slack(monkeypatch, {"id": NEWBIE, "real_name": "New Person", "tz": "UTC",
                              "profile": {"email": " New@Example.TEST "}})
    assert service_writes.slack_account(NEWBIE) == {
        "name": "New Person", "email": "new@example.test", "tz": "UTC"}


@pytest.mark.parametrize("user", [{"deleted": True}, {"is_bot": True},
                                  {"is_app_user": True}])
def test_slack_account_refuses_a_deleted_account_or_a_bot(monkeypatch, user):
    _fake_slack(monkeypatch, {"id": NEWBIE, "profile": {}, **user})
    with pytest.raises(service_writes.Refused) as e:
        service_writes.slack_account(NEWBIE)
    assert e.value.status == 403 and e.value.code == "slack_account_invalid"


@pytest.mark.parametrize("error,status", [("user_not_found", 403),
                                          ("user_not_visible", 403),
                                          ("ratelimited", 502)])
def test_slack_account_maps_the_slack_errors(monkeypatch, error, status):
    import slack_sdk.errors
    err = slack_sdk.errors.SlackApiError("no", {"ok": False, "error": error})
    _fake_slack(monkeypatch, err)
    with pytest.raises(service_writes.Refused) as e:
        service_writes.slack_account(NEWBIE)
    assert e.value.status == status


def test_slack_account_is_502_when_slack_does_not_answer(monkeypatch):
    _fake_slack(monkeypatch, TimeoutError("slow"))
    with pytest.raises(service_writes.Refused) as e:
        service_writes.slack_account(NEWBIE)
    assert e.value.status == 502 and e.value.code == "upstream"


def test_slack_account_refuses_the_system_user_and_no_slack(monkeypatch):
    _fake_slack(monkeypatch, {"id": "x", "profile": {}})
    with pytest.raises(service_writes.Refused):
        service_writes.slack_account("USLACK" + "BOT")
    monkeypatch.setattr(cfg, "ENV", SimpleNamespace(slack_enabled=False,
                                                    slack_bot_token="xoxb-test"))
    with pytest.raises(service_writes.Refused) as e:
        service_writes.slack_account(NEWBIE)
    assert e.value.code == "slack_account_invalid"


def test_team_rule_lets_a_removal_through_anything_but_everywhere(monkeypatch):
    monkeypatch.setattr(grants, "control_plane_target_ids", lambda: {2})
    service_writes.team_rule([_row(1, "prod-orders", "ddl"),
                              _row(2, "control", "rw")], adding=False)
    with pytest.raises(service_writes.Refused):
        service_writes.team_rule([_row(None, None, "ro", everywhere=True)],
                                 adding=False)
