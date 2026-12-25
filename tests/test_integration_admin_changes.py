"""Ask, approve and apply a change against a real database, over HTTP.

The real app answers, so the refusal that the page reads (`askable`) and the
route that an approval runs are the real ones."""
from datetime import datetime, timedelta, timezone

import pytest
from starlette.testclient import TestClient

from queryhub import admin_changes, admins, db, grants, teams
from queryhub.web import app as web_app
from queryhub.web import deps
from test_integration_jr_dba_rules import (  # noqa: F401
    CAPPED, CLOSED, FREE, JR, JR2, PROD, SUPER, pytestmark, world)

DEV, TEAM = "U0ITCHG001", "it-change-team"
WHY = "The integration test asks for it."


def _wipe():
    with db.transaction() as cur:
        cur.execute("SET LOCAL app.auth_dm_suppress = 'on'")
        cur.execute("DELETE FROM admin_change_request WHERE requester_id = ANY(%s)",
                    ([JR, JR2],))
        cur.execute("DELETE FROM access_requests WHERE requester_slack_id = ANY(%s)",
                    ([DEV, JR, JR2],))
        cur.execute("DELETE FROM user_target_grants WHERE slack_user_id = %s", (DEV,))
        cur.execute("SELECT principal_id FROM principal_identity WHERE external_id = %s", (DEV,))
        pids = [r["principal_id"] for r in cur.fetchall()]
        cur.execute("SELECT id FROM team WHERE name = %s", (TEAM,))
        tids = [r["id"] for r in cur.fetchall()]
        cur.execute("DELETE FROM access_grant WHERE principal_id = ANY(%s) OR team_id = ANY(%s)",
                    (pids, tids))
        cur.execute("DELETE FROM team_member WHERE principal_id = ANY(%s) OR team_id = ANY(%s)",
                    (pids, tids))
        cur.execute("DELETE FROM team WHERE id = ANY(%s)", (tids,))
        for table in ("role_assignment", "principal_setting", "principal_identity"):
            cur.execute(f"DELETE FROM {table} WHERE principal_id = ANY(%s)", (pids,))
        cur.execute("DELETE FROM requesters WHERE slack_user_id = %s", (DEV,))
        cur.execute("DELETE FROM principal WHERE id = ANY(%s)", (pids,))


@pytest.fixture
def call(world, monkeypatch):  # noqa: F811
    """`call(person, method, path, body)` -> (status, json)."""
    monkeypatch.setattr(teams, "use_v2", lambda: True)
    _wipe()
    db.execute("INSERT INTO requesters (slack_user_id, name, enabled, added_by) "
               "VALUES (%s, 'IT Change Dev', TRUE, 'test')", (DEV,))
    monkeypatch.setattr(deps, "require_whitelisted", lambda c: None)
    app = web_app.create_app()
    client = TestClient(app, raise_server_exceptions=False)

    def run(who, method, path, body=None):
        app.dependency_overrides[deps.current_user] = lambda: {"sub": who, "name": who}
        r = client.request(method, "/api" + path, json=body)
        return r.status_code, (r.json() if r.content else None)
    yield run
    _wipe()


def _ask(call, method, path, body=None, who=JR, reason=WHY):
    return call(who, "POST", "/admin/change-requests",
                {"method": method, "path": path, "body": body, "reason": reason})


def _grant(alias=PROD, **kw):
    return {"subjectType": "user", "subject": DEV, "connectionId": alias,
            "tier": "RW", "databases": ["d"], **kw}


def _held():
    return db.fetch_one("SELECT mode, granted_by FROM user_target_grants "
                        " WHERE slack_user_id = %s AND revoked_at IS NULL", (DEV,))


def _audit(action):
    return db.fetch_one("SELECT actor_slack_id, details FROM audit_log WHERE action = %s "
                        " ORDER BY id DESC LIMIT 1", (action,))


def test_the_refusal_says_that_the_change_can_be_asked_for(call):
    status, body = call(JR, "POST", "/admin/grants", _grant())
    assert status == 403 and body["error"]["askable"] is True
    status, body = call(CAPPED, "POST", "/admin/grants", _grant())
    assert status == 403 and "askable" not in body["error"]
    status, body = call(JR, "POST", "/admin/people-sync/dry-run")
    assert status == 403 and "askable" not in body["error"]
    assert _held() is None


def _expires(days):
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()


def test_a_jr_dba_gives_read_access_alone(call):
    status, body = call(JR, "POST", "/admin/grants", _grant(tier="RO", expiresAt=_expires(3)))
    assert status == 201, body
    assert _held() == {"mode": "ro", "granted_by": JR}
    gid = body["id"]
    # A later end is more read access. An earlier end and a removal wait.
    assert call(JR, "PATCH", f"/admin/grants/{gid}", {"expiresAt": _expires(9)})[0] == 200
    for method, body in (("PATCH", {"expiresAt": _expires(1)}), ("DELETE", None)):
        status, out = call(JR, method, f"/admin/grants/{gid}", body)
        assert (status, out["error"].get("askable")) == (403, True), out
    # More than RO waits, and so does RO for a person who has more.
    assert call(JR, "POST", "/admin/grants", _grant())[1]["error"]["askable"] is True
    assert call(SUPER, "POST", "/admin/grants", _grant())[0] == 201
    status, out = call(JR, "POST", "/admin/grants", _grant(tier="RO"))
    assert (status, out["error"].get("askable")) == (403, True)
    assert _held()["mode"] == "rw"


def test_the_read_access_that_a_jr_dba_cannot_give_alone(call):
    _team(DEV)
    for what in ({"subject": JR}, {"subject": JR2}, {"subject": "U0ITNEWONE"},
                 {"subject": None, "subjects": [DEV, JR2]}, {"connectionId": CLOSED},
                 {"autoApprove": True, "expiresAt": _expires(3)},
                 {"subjectType": "team", "subject": TEAM}):
        status, out = call(JR, "POST", "/admin/grants", {**_grant(tier="RO"), **what})
        assert status == 403, (what, out)
    # A capped admin keeps the old rule.
    assert call(CAPPED, "POST", "/admin/grants", _grant(tier="RO"))[0] == 403
    assert _held() is None


def _request(tier, alias, world, who=DEV):  # noqa: F811
    return db.insert_returning(
        "INSERT INTO access_requests (requester_slack_id, requester_name, target_server_id, "
        " database_name, requested_tier, attempted_query, reason, status) "
        "VALUES (%s, 'IT Change Dev', %s, 'd', %s, %s, 'it', 'pending') RETURNING id",
        (who, world[alias].id, tier, "SELECT '" + tier + "'"))["id"]


def test_a_jr_dba_decides_a_request_for_ro_only(call, world):  # noqa: F811
    ids = {k: _request(*k, world) for k in (("ro", PROD), ("rw", PROD), ("ddl", PROD),
                                            ("ro", CLOSED))}
    own, other_jr = _request("ro", PROD, world, JR), _request("ro", PROD, world, JR2)
    listed = call(JR, "GET", "/admin/endpoint-requests")[1]["requests"]
    assert len(listed) >= 6
    assert call(CAPPED, "GET", "/admin/endpoint-requests")[0] == 403
    for rid in (ids["rw", PROD], ids["ddl", PROD], ids["ro", CLOSED], own, other_jr):
        for approve in (True, False):
            status, out = call(JR, "POST", f"/admin/endpoint-requests/{rid}/decision",
                               {"approve": approve})
            assert status == 403 and "askable" not in out["error"], out
    assert _held() is None
    status, out = call(JR, "POST", f"/admin/endpoint-requests/{ids['ro', PROD]}/decision",
                       {"approve": True})
    assert status == 200, out
    assert _held() == {"mode": "ro", "granted_by": JR}


def test_ask_approve_apply(call):
    status, body = _ask(call, "POST", "/admin/grants", _grant())
    assert status == 201, body
    rid = body["request"]["id"]
    assert _held() is None                      # a request changes nothing
    lines = {x["label"]: x["value"] for x in body["request"]["lines"]}
    assert DEV in lines["Who"] and lines["connectionId"] == PROD and lines["tier"] == "RW"
    # The same request twice, and a decision by anybody but a super-admin.
    assert _ask(call, "POST", "/admin/grants", _grant())[1]["error"]["code"] == "already_asked"
    for who in (JR, JR2, CAPPED):
        assert call(who, "POST", f"/admin/change-requests/{rid}/decision",
                    {"approve": True})[0] == 403
    status, body = call(SUPER, "POST", f"/admin/change-requests/{rid}/decision",
                        {"approve": True, "note": "ok"})
    assert status == 200 and body["request"]["status"] == "applied", body
    # The change belongs to the super-admin, and the request names both people.
    assert _held() == {"mode": "rw", "granted_by": SUPER}
    approved = _audit("admin_change_approved")
    assert approved["actor_slack_id"] == SUPER
    assert approved["details"]["requester"] == JR
    status, body = call(SUPER, "POST", f"/admin/change-requests/{rid}/decision",
                        {"approve": True})
    assert status == 409 and body["error"]["code"] == "already_decided"


def test_a_denied_and_a_withdrawn_request_change_nothing(call):
    rid = _ask(call, "POST", "/admin/grants", _grant())[1]["request"]["id"]
    assert call(JR2, "POST", f"/admin/change-requests/{rid}/withdraw")[0] == 409
    status, body = call(SUPER, "POST", f"/admin/change-requests/{rid}/decision",
                        {"approve": False, "note": "not now"})
    assert status == 200 and body["request"]["status"] == "denied"
    rid = _ask(call, "POST", "/admin/grants", _grant())[1]["request"]["id"]
    assert call(JR, "POST", f"/admin/change-requests/{rid}/withdraw")[1][
        "request"]["status"] == "withdrawn"
    assert call(SUPER, "POST", f"/admin/change-requests/{rid}/decision",
                {"approve": True})[0] == 409
    assert _held() is None


def _team(*members):
    with db.transaction() as cur:
        cur.execute("INSERT INTO team (name, display_name) VALUES (%s, %s) RETURNING id",
                    (TEAM, TEAM))
        tid = cur.fetchone()["id"]
        cur.execute("INSERT INTO team_member (team_id, principal_id) "
                    "SELECT %s, principal_id FROM principal_identity "
                    " WHERE external_id = ANY(%s)", (tid, list(members)))
    return tid


def test_nobody_asks_for_their_own_access_or_for_a_jr_dba(call):
    tid = _team(JR2, DEV)
    role = db.fetch_one("SELECT ra.id FROM role_assignment ra JOIN principal_identity i "
                        "  ON i.principal_id = ra.principal_id WHERE i.external_id = %s",
                        (JR2,))["id"]
    for method, path, body in (
            ("POST", "/admin/grants", _grant(subject=JR)),
            ("POST", "/admin/grants", _grant(subject=None, subjects=[DEV, JR2])),
            ("POST", "/admin/grants", _grant(subjectType="team", subject=TEAM)),
            ("POST", "/admin/grants/fleet", {"subject": JR}),
            ("POST", "/admin/roles", {"subject": JR, "role": "admin"}),
            ("PATCH", f"/admin/roles/{role}", {"clearMaxTier": True}),
            ("DELETE", f"/admin/roles/{role}", None),
            ("PUT", f"/admin/scopes/{JR}", {"role": "super"}),
            ("PUT", f"/admin/people/{JR2}/teams", {"teams": []}),
            ("PUT", f"/admin/people/{JR}/row-limit", {"maxRows": 900000}),
            ("PUT", f"/admin/teams/{tid}", {"name": TEAM, "members": [JR2, DEV, JR]}),
            ("PUT", f"/admin/teams/{tid}", {"name": TEAM, "members": [DEV]}),
            ("DELETE", f"/admin/teams/{tid}", None),
            ("POST", "/admin/auto-grants", {"user": JR, "connectionId": PROD})):
        status, out = _ask(call, method, path, body)
        assert (status, out["error"]["code"]) == (403, "own_access"), (method, path, out)
    # The team keeps its Jr DBA: a new name touches nobody.
    assert _ask(call, "PUT", f"/admin/teams/{tid}",
                {"name": TEAM + "-2", "members": [JR2, DEV]})[0] == 201


def test_another_sign_in_id_of_a_jr_dba_counts_too(call):
    db.execute("INSERT INTO principal_identity (principal_id, provider, external_id) "
               "SELECT principal_id, 'it-sso', 'it-jr-second-id' FROM principal_identity "
               " WHERE external_id = %s", (JR,))
    status, out = _ask(call, "POST", "/admin/grants/fleet", {"subject": "it-jr-second-id"})
    assert (status, out["error"]["code"]) == (403, "own_access"), out


def test_the_bot_database_and_the_closed_settings(call, world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(grants, "control_plane_target_ids", lambda: {world[PROD].id})
    assert _ask(call, "POST", "/admin/grants", _grant())[0] == 403
    for key in ("log_level", "kill_switch", "access_model_v2"):
        status, body = _ask(call, "PUT", "/admin/config", {"changes": {key: "x"}})
        assert (status, body["error"]["code"]) == (403, "closed_setting"), key


def test_a_setting_changes_only_after_the_approval(call):
    def now():
        return db.fetch_one("SELECT value FROM bot_config WHERE key = 'max_schedule_days'")["value"]
    before = now()
    try:
        assert _ask(call, "PUT", "/admin/config",
                    {"changes": {"max_schedule_days": "abc"}})[0] == 400
        assert _ask(call, "PUT", "/admin/config",
                    {"changes": {"max_schedule_days": before}})[0] == 400
        body = _ask(call, "PUT", "/admin/config", {"changes": {"max_schedule_days": "11"}})[1]
        assert body["request"]["lines"] == [{"label": "max_schedule_days",
                                             "value": f"{before} → 11"}]
        assert now() == before
        rid = body["request"]["id"]
        assert call(SUPER, "POST", f"/admin/change-requests/{rid}/decision",
                    {"approve": True})[1]["request"]["status"] == "applied"
        assert now() == "11"
    finally:
        db.execute("UPDATE bot_config SET value = %s WHERE key = 'max_schedule_days'", (before,))


def test_a_change_that_the_route_refuses_is_failed_with_the_reason(call):
    db.execute("UPDATE requesters SET enabled = FALSE WHERE slack_user_id = %s", (DEV,))
    rid = _ask(call, "POST", "/admin/grants", _grant())[1]["request"]["id"]
    body = call(SUPER, "POST", f"/admin/change-requests/{rid}/decision",
                {"approve": True})[1]["request"]
    assert body["status"] == "failed" and body["error"]
    assert _held() is None
    assert _audit("admin_change_failed")["details"]["change_request_id"] == int(rid)


def test_the_rules_are_asked_again_at_the_approval(call):
    rid = _ask(call, "POST", "/admin/grants", _grant())[1]["request"]["id"]
    decide = (SUPER, "POST", f"/admin/change-requests/{rid}/decision", {"approve": True})
    db.execute("UPDATE admin_change_request SET created_at = NOW() - INTERVAL '8 days' "
               " WHERE id = %s", (rid,))
    assert call(*decide)[1]["error"]["code"] == "too_old"
    db.execute("UPDATE admin_change_request SET created_at = NOW() WHERE id = %s", (rid,))
    db.execute("UPDATE role_assignment SET level = NULL WHERE principal_id = "
               "(SELECT principal_id FROM principal_identity WHERE external_id = %s)", (JR,))
    assert call(*decide)[1]["error"]["code"] == "not_jr_dba"
    assert _held() is None
    # A denial needs none of this.
    assert call(SUPER, "POST", decide[2], {"approve": False})[0] == 200


def test_who_sees_which_request(call):
    _ask(call, "POST", "/admin/grants", _grant())
    mine = call(JR, "GET", "/admin/change-requests")[1]["requests"]
    assert len(mine) == 1 and mine[0]["mine"] is True
    assert call(JR2, "GET", "/admin/change-requests")[1]["requests"] == []
    assert any(r["requester"]["slackId"] == JR
               for r in call(SUPER, "GET", "/admin/change-requests")[1]["requests"])
    assert call(CAPPED, "GET", "/admin/change-requests")[0] == 403
    assert _ask(call, "POST", "/admin/grants", _grant(), who=SUPER)[0] == 400


def test_a_reason_is_required_and_the_queue_has_a_limit(call, monkeypatch):
    assert _ask(call, "POST", "/admin/grants", _grant(), reason="why")[0] == 400
    monkeypatch.setattr(admin_changes, "MAX_PENDING", 1)
    assert _ask(call, "POST", "/admin/grants", _grant())[0] == 201
    assert _ask(call, "POST", "/admin/grants", _grant(tier="RO"))[1]["error"]["code"] == "too_many"


def test_the_pages_that_a_jr_dba_reads(call):
    for path in ("/admin/config", "/admin/grants", "/admin/auto-grants", "/admin/scopes",
                 "/admin/teams", "/admin/roles", "/admin/grants/fleet"):
        assert call(JR, "GET", path)[0] == 200, path
        assert call(CAPPED, "GET", path)[0] == 403, path
    assert admins.is_super_admin(SUPER)


def test_the_database_refuses_a_decision_by_the_requester(call):
    rid = _ask(call, "POST", "/admin/grants", _grant())[1]["request"]["id"]
    with pytest.raises(Exception, match="other_person"):
        db.execute("UPDATE admin_change_request SET decided_by = requester_id "
                   " WHERE id = %s", (rid,))
