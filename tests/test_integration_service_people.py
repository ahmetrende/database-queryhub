"""The SQL of the service door's team and new-person writes, against a real
database.

test_service_people.py proves the order of checks on a fake DB. What it cannot
show is that the statements mean what the routes assume:

  * `team_row` and `team_access` read a team and what its members get, in both
    access models. A revoked, ended or deleted-connection grant gives nothing.
  * `membership`, `add_member_in` and `remove_member_in` add and end a manual
    membership, in both access models. A sync row and a lead's row stay.
  * `add_person_in` writes an enabled requester, and the migration-109 trigger
    makes the principal, so that a membership can follow in the same
    transaction.
  * the three routes write the rows and the audit rows that they promise.

Every row is keyed to names and ids that no real person, team, target or
service has, and only those rows are removed. The audit log is append-only, so
its rows stay behind.
"""
import os
from datetime import datetime, timedelta, timezone

import pytest
from starlette.requests import Request

from queryhub import admins, db, service_writes, teams
from queryhub.service_keys import ServicePrincipal
from queryhub.web import routes_service

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.environ.get("QH_RUN_INTEGRATION"),
                       reason="set QH_RUN_INTEGRATION=1 (with a reachable control DB) to run"),
]

PREFIX = "it-svc-people-"
TARGET = PREFIX + "target"          # production: the alias names no stage
GONE = PREFIX + "gone"              # a deleted connection
TEAM = PREFIX + "v2"
OTHER_TEAM = PREFIX + "v2-other"
LEGACY_TEAM = PREFIX + "legacy"
USER = "U0ITSVCP01"
NEWBIE = "U0ITSVCP02"
APPROVER = "U0ITSVCP99"
IDS = [USER, NEWBIE, APPROVER]
SVC = "it-svc-people"
ACTOR = f"svc:{SVC}"
REF = "https://chat.example.test/archives/C1/p2"


def _at(days: float) -> datetime:
    return datetime.now(timezone.utc) + timedelta(days=days)


def _wipe():
    like = PREFIX + "%"
    with db.transaction() as cur:
        cur.execute("SET LOCAL app.auth_dm_suppress = 'on'")
        # The legacy rows first: their mirror trigger changes the new model,
        # and nothing writes the legacy model back from the new one.
        cur.execute("SELECT id FROM teams WHERE name LIKE %s", (like,))
        legacy = [r["id"] for r in cur.fetchall()]
        cur.execute("DELETE FROM team_target_grants WHERE team_id = ANY(%s)", (legacy,))
        cur.execute("DELETE FROM team_members WHERE team_id = ANY(%s) "
                    "   OR slack_user_id = ANY(%s)", (legacy, IDS))
        cur.execute("DELETE FROM teams WHERE id = ANY(%s)", (legacy,))

        cur.execute("SELECT id FROM target_servers WHERE alias LIKE %s", (like,))
        tids = [r["id"] for r in cur.fetchall()]
        cur.execute("SELECT id FROM team WHERE name LIKE %s", (like,))
        team_ids = [r["id"] for r in cur.fetchall()]
        # The requester rows before the principals: removing a requester runs
        # the mirror trigger, which would make the principal again.
        cur.execute("DELETE FROM requesters WHERE slack_user_id = ANY(%s)", (IDS,))
        cur.execute("SELECT principal_id FROM principal_identity "
                    " WHERE provider = 'slack' AND external_id = ANY(%s)", (IDS,))
        pids = [r["principal_id"] for r in cur.fetchall()]
        cur.execute("DELETE FROM access_grant WHERE principal_id = ANY(%s) "
                    "   OR team_id = ANY(%s) OR target_id = ANY(%s)",
                    (pids, team_ids, tids))
        cur.execute("DELETE FROM team_member WHERE principal_id = ANY(%s) "
                    "   OR team_id = ANY(%s)", (pids, team_ids))
        cur.execute("DELETE FROM team WHERE id = ANY(%s)", (team_ids,))
        for sql in ("DELETE FROM role_assignment WHERE principal_id = ANY(%s)",
                    "DELETE FROM principal_setting WHERE principal_id = ANY(%s)",
                    "DELETE FROM principal_identity WHERE principal_id = ANY(%s)",
                    "DELETE FROM principal WHERE id = ANY(%s)"):
            cur.execute(sql, (pids,))
        cur.execute("DELETE FROM auth_event_outbox WHERE slack_user_id = ANY(%s)", (IDS,))
        cur.execute("DELETE FROM service_idempotency WHERE service_name = %s", (SVC,))
        cur.execute("DELETE FROM target_servers WHERE id = ANY(%s)", (tids,))


def _target(cur, alias: str, deleted: bool = False) -> int:
    cur.execute("INSERT INTO target_servers (alias, host, default_database, username, "
                "  password_encrypted, enabled, deleted_at) "
                "VALUES (%s, 'it.example.internal', 'd', 'unused', 'unused', FALSE, "
                "        CASE WHEN %s THEN NOW() END) RETURNING id", (alias, deleted))
    return cur.fetchone()["id"]


def _team(cur, name: str) -> int:
    cur.execute("INSERT INTO team (name, display_name) VALUES (%s, %s) RETURNING id",
                (name, name))
    return cur.fetchone()["id"]


def _team_grant(cur, team_id: int, target_id: int, *, database: str | None = None,
                tier: str = "ro", auto: bool = False, valid_from: str = "NOW()",
                valid_until: datetime | None = None, revoked: bool = False) -> None:
    cur.execute(
        "INSERT INTO access_grant (team_id, target_id, all_targets, database_name, "
        "  all_databases, tier, auto_approve, valid_from, valid_until, revoked_at, "
        "  reason) "
        f"VALUES (%s, %s, FALSE, %s, %s, %s, %s, {valid_from}, %s, "
        "        CASE WHEN %s THEN NOW() END, 'it')",
        (team_id, target_id, database, database is None, tier, auto, valid_until,
         revoked))


def _requester(cur, slack_id: str) -> None:
    """An enabled requester. The migration-109 trigger makes the principal."""
    cur.execute("INSERT INTO requesters (slack_user_id, name, enabled) "
                "VALUES (%s, %s, TRUE)", (slack_id, f"IT {slack_id}"))


def _principal(slack_id: str) -> int | None:
    row = db.fetch_one("SELECT principal_id FROM principal_identity "
                       " WHERE provider = 'slack' AND external_id = %s "
                       "   AND NOT is_deleted", (slack_id,))
    return row["principal_id"] if row else None


@pytest.fixture
def world():
    _wipe()
    with db.transaction() as cur:
        cur.execute("SET LOCAL app.auth_dm_suppress = 'on'")
        target = _target(cur, TARGET)
        gone = _target(cur, GONE, deleted=True)
        team = _team(cur, TEAM)
        _team_grant(cur, team, target)
        _requester(cur, USER)
        _requester(cur, APPROVER)
    yield {"target": target, "gone": gone, "team": team}
    _wipe()


@pytest.fixture
def v2(monkeypatch):
    monkeypatch.setattr(teams, "use_v2", lambda: True)


@pytest.fixture
def legacy(monkeypatch):
    monkeypatch.setattr(teams, "use_v2", lambda: False)


# ---- reads ----------------------------------------------------------------------

def test_team_access_reads_only_the_grants_that_apply(world, v2):
    tid, team = world["target"], world["team"]
    with db.transaction() as cur:
        cur.execute("SET LOCAL app.auth_dm_suppress = 'on'")
        _team_grant(cur, team, tid, database="orders", auto=True, valid_until=_at(3))
        _team_grant(cur, team, tid, database="later", valid_from="NOW() + interval '1 day'")
        _team_grant(cur, team, tid, database="revoked", tier="rw", revoked=True)
        _team_grant(cur, team, tid, database="old",
                    valid_from="NOW() - interval '2 hours'",
                    valid_until=datetime.now(timezone.utc) - timedelta(hours=1))
        _team_grant(cur, team, world["gone"])

    row = service_writes.team_row(team)
    assert row == {"id": team, "name": TEAM, "source": "manual"}
    access = service_writes.team_access(team)
    assert sorted((a["target_id"], a["tier"], a["auto_approve"]) for a in access) == [
        (tid, "ro", False), (tid, "ro", False), (tid, "ro", True)]
    assert all(a["alias"] == TARGET and a["all_targets"] is False
               and a["super_admin_only"] is False for a in access)
    assert service_writes.access_env(access) == "production"
    assert service_writes.access_summary(access) == [
        {"connectionId": TARGET, "env": "production", "tier": "RO", "autoApprove": False},
        {"connectionId": TARGET, "env": "production", "tier": "RO", "autoApprove": True},
    ]
    service_writes.team_rule(access, adding=True)


def test_a_deleted_team_is_not_found(world, v2):
    with db.transaction() as cur:
        other = _team(cur, OTHER_TEAM)
    assert service_writes.team_row(other)["name"] == OTHER_TEAM
    assert service_writes.team_access(other) == []
    db.execute("UPDATE team SET is_deleted = TRUE, deleted_at = NOW() WHERE id = %s",
               (other,))
    assert service_writes.team_row(other) is None


# ---- membership, new model ------------------------------------------------------

def test_a_manual_membership_is_added_and_ended(world, v2):
    team = world["team"]
    assert service_writes.membership(USER, team) is None
    with db.transaction() as cur:
        assert service_writes.add_member_in(cur, USER, team, APPROVER) is True
    assert service_writes.membership(USER, team) == {"source": "manual", "is_lead": False}
    row = db.fetch_one("SELECT created_by FROM team_member "
                       " WHERE team_id = %s AND principal_id = %s AND NOT is_deleted",
                       (team, _principal(USER)))
    assert row["created_by"] == _principal(APPROVER)
    with db.transaction() as cur:
        assert service_writes.add_member_in(cur, USER, team, APPROVER) is False

    with db.transaction() as cur:
        assert service_writes.remove_member_in(cur, USER, team) is True
    assert service_writes.membership(USER, team) is None
    ended = db.fetch_one("SELECT is_deleted, deleted_at FROM team_member "
                         " WHERE team_id = %s AND principal_id = %s",
                         (team, _principal(USER)))
    assert ended["is_deleted"] is True and ended["deleted_at"] is not None
    with db.transaction() as cur:
        assert service_writes.remove_member_in(cur, USER, team) is False
    # The soft delete frees the unique index: the person can join again.
    with db.transaction() as cur:
        assert service_writes.add_member_in(cur, USER, team, None) is True


def test_an_unknown_person_gets_no_membership(world, v2):
    with db.transaction() as cur:
        assert service_writes.add_member_in(cur, NEWBIE, world["team"], APPROVER) is False


@pytest.mark.parametrize("source,lead", [("people", False), ("manual", True)])
def test_a_sync_row_or_a_lead_row_stays(world, v2, source, lead):
    team = world["team"]
    db.execute("INSERT INTO team_member (team_id, principal_id, source, is_lead) "
               "VALUES (%s, %s, %s, %s)", (team, _principal(USER), source, lead))
    assert service_writes.membership(USER, team) == {"source": source, "is_lead": lead}
    with db.transaction() as cur:
        assert service_writes.remove_member_in(cur, USER, team) is False
    assert service_writes.membership(USER, team) is not None


# ---- membership, legacy model ---------------------------------------------------

def test_the_legacy_model_reads_and_writes_team_members(world, legacy):
    tid = world["target"]
    with db.transaction() as cur:
        cur.execute("SET LOCAL app.auth_dm_suppress = 'on'")
        cur.execute("INSERT INTO teams (name) VALUES (%s) RETURNING id", (LEGACY_TEAM,))
        team = cur.fetchone()["id"]
        cur.execute("INSERT INTO team_target_grants (team_id, target_server_id, mode) "
                    "VALUES (%s, %s, 'ro')", (team, tid))
        cur.execute("INSERT INTO team_target_grants (team_id, target_server_id, mode) "
                    "VALUES (%s, %s, 'rw')", (team, world["gone"]))

    assert service_writes.team_row(team) == {"id": team, "name": LEGACY_TEAM,
                                             "source": None}
    access = service_writes.team_access(team)
    assert [(a["target_id"], a["alias"], a["tier"], a["auto_approve"]) for a in access] \
        == [(tid, TARGET, "ro", False)]

    assert service_writes.membership(USER, team) is None
    with db.transaction() as cur:
        assert service_writes.add_member_in(cur, USER, team, APPROVER) is True
    assert service_writes.membership(USER, team) == {"source": "manual", "is_lead": False}
    with db.transaction() as cur:
        assert service_writes.add_member_in(cur, USER, team, APPROVER) is False
    with db.transaction() as cur:
        assert service_writes.remove_member_in(cur, USER, team) is True
    assert service_writes.membership(USER, team) is None

    db.execute("INSERT INTO team_members (team_id, slack_user_id, source) "
               "VALUES (%s, %s, 'people')", (team, USER))
    with db.transaction() as cur:
        assert service_writes.remove_member_in(cur, USER, team) is False
    assert service_writes.membership(USER, team)["source"] == "people"


# ---- a new person ---------------------------------------------------------------

def test_a_new_person_gets_a_principal_and_a_team_in_one_transaction(world, v2):
    profile = {"name": "IT Newbie", "email": "newbie@example.test", "tz": "Europe/Istanbul"}
    assert service_writes.person_state(NEWBIE) is None
    with db.transaction() as cur:
        assert service_writes.add_person_in(cur, NEWBIE, profile, APPROVER) is True
        assert service_writes.add_member_in(cur, NEWBIE, world["team"], APPROVER) is True
    row = db.fetch_one("SELECT name, email, tz, enabled, added_by FROM requesters "
                       " WHERE slack_user_id = %s", (NEWBIE,))
    assert row == {"name": "IT Newbie", "email": "newbie@example.test",
                   "tz": "Europe/Istanbul", "enabled": True, "added_by": APPROVER}
    assert _principal(NEWBIE) is not None
    assert service_writes.person_state(NEWBIE) == "enabled"
    assert service_writes.membership(NEWBIE, world["team"])["source"] == "manual"
    with db.transaction() as cur:
        assert service_writes.add_person_in(cur, NEWBIE, profile, APPROVER) is False


# ---- the routes -----------------------------------------------------------------

def _call(method: str = "POST") -> routes_service._Call:
    request = Request({"type": "http", "method": method, "path": "/it",
                       "headers": [], "query_string": b""})
    svc = ServicePrincipal(1, SVC, "0a0b0c0d", frozenset({"access:write"}))
    return routes_service._Call(svc=svc, request=request, mode="on", dry=False,
                                key="it-key-2")


@pytest.fixture
def people_pass(monkeypatch):
    """The approver checks and the Slack lookup have their own unit tests.
    Here they pass, so that each test reaches the SQL."""
    monkeypatch.setattr(service_writes, "check_on_behalf_of", lambda obo, s, **kw: None)
    monkeypatch.setattr(service_writes, "person_name", lambda pid: "IT Approver")
    monkeypatch.setattr(service_writes, "check_team_approver", lambda obo, a, s: None)
    monkeypatch.setattr(admins, "holds_approval_role", lambda obo: True)
    monkeypatch.setattr(service_writes, "slack_account", lambda uid: {
        "name": "IT Newbie", "email": "newbie@example.test", "tz": None})


def _run_write(op):
    with db.transaction() as cur:
        return op.write(cur)


def _last_audit(action: str, key: str, value: str) -> dict:
    return db.fetch_one("SELECT actor_slack_id, details FROM audit_log "
                        f" WHERE action = %s AND details->>'{key}' = %s "
                        " ORDER BY id DESC LIMIT 1", (action, value))


BODY = {"onBehalfOf": APPROVER, "requestRef": REF, "reason": "it"}


@pytest.mark.parametrize("model", ["v2", "legacy"])
def test_the_membership_routes_write_and_audit(world, people_pass, monkeypatch, model):
    monkeypatch.setattr(teams, "use_v2", lambda: model == "v2")
    team = world["team"]
    if model == "legacy":
        with db.transaction() as cur:
            cur.execute("INSERT INTO teams (name) VALUES (%s) RETURNING id",
                        (LEGACY_TEAM,))
            team = cur.fetchone()["id"]
    name = TEAM if model == "v2" else LEGACY_TEAM

    op = routes_service._build_member_add(_call(), dict(BODY), USER, str(team))
    assert op.status == 201 and op.plan["teamId"] == str(team)
    answer = _run_write(op)
    assert answer["applied"] is True and answer["team"] == name
    assert service_writes.membership(USER, team)["source"] == "manual"
    last = _last_audit("team_member_added", "slack_id", USER)
    assert last["actor_slack_id"] == ACTOR
    assert last["details"]["team_id"] == team
    assert last["details"]["request_ref"] == REF
    assert last["details"]["idempotency_key"] == "it-key-2"

    with pytest.raises(service_writes.Refused) as e:
        routes_service._build_member_add(_call(), dict(BODY), USER, str(team))
    assert (e.value.status, e.value.code) == (409, "already_member")

    op = routes_service._build_member_remove(_call("DELETE"), dict(BODY), USER, str(team))
    assert op.status == 204
    assert _run_write(op) is None
    assert service_writes.membership(USER, team) is None
    last = _last_audit("team_member_removed", "slack_id", USER)
    assert last["actor_slack_id"] == ACTOR and last["details"]["source"] == "manual"

    with pytest.raises(service_writes.Refused) as e:
        routes_service._build_member_remove(_call("DELETE"), dict(BODY), USER, str(team))
    assert (e.value.status, e.value.code) == (404, "not_found")


def test_the_person_route_writes_the_person_the_team_and_one_audit_row(world, v2,
                                                                       people_pass):
    body = {**BODY, "principal": NEWBIE, "teams": [str(world["team"])]}
    op = routes_service._build_person_create(_call(), body)
    assert op.status == 201 and op.env == "production"
    answer = _run_write(op)
    assert answer["principal"] == NEWBIE and answer["teams"][0]["name"] == TEAM
    assert service_writes.person_state(NEWBIE) == "enabled"
    assert service_writes.membership(NEWBIE, world["team"])["source"] == "manual"
    last = _last_audit("person_added", "principal", NEWBIE)
    assert last["actor_slack_id"] == ACTOR
    assert last["details"]["team_ids"] == [world["team"]]
    assert last["details"]["teams"] == [TEAM]

    with pytest.raises(service_writes.Refused) as e:
        routes_service._build_person_create(_call(), body)
    assert (e.value.status, e.value.code) == (409, "person_exists")


def test_a_failed_membership_rolls_the_new_person_back(world, v2, people_pass,
                                                      monkeypatch):
    body = {**BODY, "principal": NEWBIE, "teams": [str(world["team"])]}
    op = routes_service._build_person_create(_call(), body)
    monkeypatch.setattr(service_writes, "add_member_in", lambda *a: False)
    with pytest.raises(RuntimeError):
        _run_write(op)
    assert service_writes.person_state(NEWBIE) is None
    assert _principal(NEWBIE) is None
