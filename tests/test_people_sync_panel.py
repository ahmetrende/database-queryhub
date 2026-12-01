"""Admin > People sync: the state, the switch, the dry run and the web decision.

Nothing here reaches a database, the People API or Slack. The SQL of the
decision itself runs in test_integration_people_sync.py.
"""
from __future__ import annotations

import importlib.util
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi import HTTPException

from queryhub import people_sync as ps
from queryhub.slack_app import people_sync_card as card
from queryhub.web import admin as web_admin
from queryhub.web import config_admin
from queryhub.web import routes_admin as ra

ROOT = Path(__file__).resolve().parent.parent
SUPER = {"sub": "U000EXAMPLE", "name": "Super Admin"}
DBA = {"sub": "U000SCOPED1", "name": "Scoped Dba"}
T0 = datetime(2026, 12, 1, 2, 0, tzinfo=timezone.utc)


class FakeCursor:
    def __init__(self, value=None):
        self.value = value
        self.sql: list[tuple[str, tuple]] = []

    def execute(self, sql, params=()):
        self.sql.append((sql, params))

    def fetchone(self):
        return {"value": self.value} if self.value is not None else None


class FakeTxn:
    def __init__(self, cur):
        self.cur = cur

    def __enter__(self):
        return self.cur

    def __exit__(self, *a):
        return False


class FakeSlack:
    def __init__(self, deleted=(), fail=()):
        self.deleted, self.fail = set(deleted), set(fail)
        self.asked: list[str] = []

    def users_info(self, user):
        self.asked.append(user)
        if user in self.fail:
            raise RuntimeError("timeout")
        return {"user": {"id": user, "deleted": user in self.deleted}}


def _pod(pid, name, *emails, lead=None):
    return ps.parse_pod({"id": pid, "name": name},
                        [{"work_email": e, "full_name": e.split("@")[0],
                          "pod_role": "pod_lead" if e == lead else "pod_member"}
                         for e in emails])


def _state():
    team = {"id": 10, "name": "a", "display_name": "Pod A",
            "attributes": {"people_pod_id": "p1"}}
    people = {"ada@x.test": {"id": 1, "email": "ada@x.test", "display_name": "Ada",
                             "enabled": True, "slack_id": "U00000001"},
              "bob@x.test": {"id": 2, "email": "bob@x.test", "display_name": "Bob",
                             "enabled": True, "slack_id": "U00000002"}}
    members = {10: {2: {"team_id": 10, "principal_id": 2, "is_lead": False,
                        "source": "people"}}}
    return ps.State([team], members, people, set(), {"a"})


# --- people_sync.status -------------------------------------------------------


@pytest.fixture
def reads(monkeypatch):
    st = {"run": None, "switch": None, "hold": None, "rows": [], "env": {},
          "enabled": True}

    def fetch_one(sql, params=()):
        if "people_sync_hold" in sql:
            return st["hold"]
        if params and params[0] == ps.ACTION_RUN:
            return st["run"]
        if params and params[0] == ps.ACTION_ENABLED_SET:
            return st["switch"]
        raise AssertionError(sql)

    monkeypatch.setattr(ps.db, "fetch_one", fetch_one)
    monkeypatch.setattr(ps.db, "fetch_all", lambda sql, params=(): st["rows"])
    monkeypatch.setattr(ps, "enabled", lambda: st["enabled"])
    monkeypatch.setattr(ps, "max_disable", lambda: 3)
    for k in (ps.BASE_URL_ENV, ps.API_KEY_ENV):
        monkeypatch.delenv(k, raising=False)
    return st


def test_the_status_of_a_fresh_install_is_on_with_nothing_run(reads):
    out = ps.status()
    assert out["enabled"] is True and out["configured"] is False
    assert out["lastRun"] is None and out["hold"] is None and out["history"] == []
    assert out["switchedBy"] is None and out["maxDisable"] == 3


def test_the_status_reads_the_last_run_and_the_pending_hold(reads, monkeypatch):
    monkeypatch.setenv(ps.BASE_URL_ENV, "https://people.example.internal")
    monkeypatch.setenv(ps.API_KEY_ENV, "k")
    reads["run"] = {"created_at": T0, "details": {
        "origin": "people-api", "pods_after": 32, "people_after": 68,
        "members_added": 1, "lead_changes": 0, "adopted": 0, "removals_waiting": 1,
        "unresolved": 28, "notes": ["n1"]}}
    reads["hold"] = {"id": 7, "first_held_at": T0, "last_held_at": T0,
                     "cards": [{"user": "U1", "channel": "D1", "ts": "1.0"}],
                     "removals": [{"team_id": 10, "team": "Pod A", "principal_id": 2,
                                   "person": "Bob", "slack_id": "U00000002",
                                   "was_lead": True, "move_to": ["Pod B"]}]}
    reads["switch"] = {"actor_slack_id": "U9", "actor_name": "Op", "created_at": T0}
    reads["rows"] = [{"id": 5, "actor_slack_id": "people_sync", "actor_name": "people_sync",
                      "action": ps.ACTION_RUN, "details": '{"pods_after": 32}',
                      "created_at": T0}]
    out = ps.status()
    assert out["configured"] is True
    assert out["lastRun"]["pods"] == 32 and out["lastRun"]["membersAdded"] == 1
    assert out["lastRun"]["notes"] == ["n1"]
    assert out["hold"]["id"] == 7 and out["hold"]["cards"] == 1
    assert out["hold"]["removals"] == [{"teamId": 10, "team": "Pod A", "personId": 2,
                                        "person": "Bob", "slackId": "U00000002",
                                        "wasLead": True, "moveTo": ["Pod B"]}]
    assert out["switchedBy"] == "Op"
    assert out["history"][0]["details"] == {"pods_after": 32}


def test_the_history_lists_only_the_sync_actions():
    assert ps.ACTION_RUN in ps.HISTORY_ACTIONS
    assert ps.ACTION_SKIPPED in ps.HISTORY_ACTIONS
    assert all(a.startswith("people_sync_") for a in ps.HISTORY_ACTIONS)


# --- people_sync.dry_run ------------------------------------------------------


@pytest.fixture
def planning(monkeypatch):
    st = {"last": 0, "people": [{"id": 1, "display_name": "Ada", "slack_id": "U00000001"},
                                {"id": 2, "display_name": "Bob", "slack_id": "U00000002"}]}
    monkeypatch.setattr(ps.db, "transaction", lambda: FakeTxn(object()))
    monkeypatch.setattr(ps, "last_snapshot_people", lambda cur: st["last"])
    monkeypatch.setattr(ps, "load_state", lambda cur: _state())
    monkeypatch.setattr(ps, "enabled_people", lambda cur: st["people"])
    monkeypatch.setattr(ps, "max_disable", lambda: 1)
    return st


def test_a_dry_run_reports_the_plan_and_writes_nothing(planning, monkeypatch):
    monkeypatch.setattr(ps, "apply", lambda *a, **k: pytest.fail("apply ran"))
    monkeypatch.setattr(ps, "refresh_snapshot", lambda *a, **k: pytest.fail("snapshot ran"))
    out = ps.dry_run([_pod("p1", "Pod A", "ada@x.test", "zed@x.test", lead="ada@x.test")],
                     None)
    assert out["refused"] == []
    assert out["adds"] == [{"person": "Ada", "team": "Pod A", "lead": True}]
    assert out["removals"] == [{"person": "Bob", "team": "Pod A", "wasLead": False,
                                "moveTo": []}]
    assert out["unresolved"][0]["email"] == "zed@x.test"
    assert out["slack"] == {"checked": False, "asked": 0, "deleted": [], "unknown": 0}


def test_a_thin_pull_is_refused_with_no_plan(planning):
    planning["last"] = 100
    out = ps.dry_run([_pod("p1", "Pod A", "ada@x.test")], None)
    assert out["refused"] and out["adds"] == [] and out["teams"] == 0


def test_a_dry_run_asks_slack_and_names_the_leavers(planning):
    slack = FakeSlack(deleted={"U00000002"}, fail={"U00000001"})
    out = ps.dry_run([_pod("p1", "Pod A", "ada@x.test", "bob@x.test")], slack)
    assert out["slack"] == {"checked": True, "asked": 2, "deleted": ["Bob"], "unknown": 1}
    assert out["disableRefused"] is False


def test_more_leavers_than_the_limit_says_nobody_is_disabled(planning):
    slack = FakeSlack(deleted={"U00000001", "U00000002"})
    out = ps.dry_run([_pod("p1", "Pod A", "ada@x.test", "bob@x.test")], slack)
    assert out["disableRefused"] is True


# --- the routes ---------------------------------------------------------------


@pytest.fixture
def route(monkeypatch):
    st: dict = {"super": True, "audit": [], "cur": FakeCursor("on"), "cards": [],
                "fetch": None, "decide": None}
    monkeypatch.setattr(web_admin.admins, "is_admin", lambda uid: True)
    monkeypatch.setattr(web_admin.admins, "is_super_admin", lambda uid: st["super"])
    monkeypatch.setattr(ra.db, "transaction", lambda: FakeTxn(st["cur"]))
    monkeypatch.setattr(ra.audit, "log_in",
                        lambda cur, rid, uid, name, action, details=None:
                        st["audit"].append((uid, action, details)))
    monkeypatch.setattr(ra.cfg, "invalidate_cache", lambda: None)
    monkeypatch.setattr(ps, "enabled", lambda: True)
    monkeypatch.setattr(ps, "client", lambda: None)
    monkeypatch.setattr(ra, "_slack_client", lambda: "slack")
    monkeypatch.setattr(ps, "close_cards",
                        lambda slack, cards, text, skip=None: st["cards"].append(text))
    monkeypatch.setenv(ps.BASE_URL_ENV, "https://people.example.internal")
    monkeypatch.setenv(ps.API_KEY_ENV, "k")

    def fetch(url, key):
        if isinstance(st["fetch"], Exception):
            raise st["fetch"]
        return st["fetch"] or []

    monkeypatch.setattr(ps, "fetch", fetch)
    monkeypatch.setattr(ps, "dry_run", lambda pods, slack: {
        "pods": len(pods), "people": 0, "refused": [], "newTeams": [], "adds": [],
        "leads": [], "removals": [], "slack": {"deleted": []}})
    return st


def test_every_people_sync_route_needs_a_super_admin(route, monkeypatch):
    route["super"] = False
    monkeypatch.setattr(ps, "status", lambda: pytest.fail("status ran"))
    calls = [lambda: ra.admin_people_sync(claims=DBA),
             lambda: ra.admin_people_sync_enabled(ra.PeopleSyncEnabledIn(enabled=False),
                                                  claims=DBA),
             lambda: ra.admin_people_sync_dry_run(claims=DBA),
             lambda: ra.admin_people_sync_decide(7, ra.PeopleSyncDecisionIn(approve=True),
                                                 claims=DBA)]
    for call in calls:
        with pytest.raises(HTTPException) as e:
            call()
        assert e.value.status_code == 403
    assert route["audit"] == []


def test_turning_the_sync_off_writes_the_key_and_one_audit_row(route):
    out = ra.admin_people_sync_enabled(ra.PeopleSyncEnabledIn(enabled=False), claims=SUPER)
    assert out == {"enabled": False, "changed": True}
    sql = [s for s, _ in route["cur"].sql]
    assert "FOR UPDATE" in sql[0] and "INSERT INTO bot_config" in sql[1]
    assert route["cur"].sql[1][1] == (ps.ENABLED_KEY, "off")
    assert route["audit"] == [(SUPER["sub"], ps.ACTION_ENABLED_SET,
                               {"from": "on", "to": "off", "via": "web"})]


def test_the_same_value_again_writes_nothing(route):
    route["cur"] = FakeCursor("true")
    out = ra.admin_people_sync_enabled(ra.PeopleSyncEnabledIn(enabled=True), claims=SUPER)
    assert out == {"enabled": True, "changed": False}
    assert len(route["cur"].sql) == 1 and route["audit"] == []


def test_a_dry_run_without_the_people_api_is_refused(route, monkeypatch):
    monkeypatch.delenv(ps.API_KEY_ENV)
    with pytest.raises(HTTPException) as e:
        ra.admin_people_sync_dry_run(claims=SUPER)
    assert e.value.status_code == 409 and e.value.detail["code"] == "not_configured"
    assert route["audit"] == []


def test_a_failing_people_api_is_a_502_with_no_detail_of_the_error(route):
    route["fetch"] = RuntimeError("secret-token-in-url")
    with pytest.raises(HTTPException) as e:
        ra.admin_people_sync_dry_run(claims=SUPER)
    assert e.value.status_code == 502
    assert "secret" not in e.value.detail["message"]
    assert ra._PEOPLE_DRY_RUN.acquire(blocking=False)     # the lock was released
    ra._PEOPLE_DRY_RUN.release()


def test_a_second_dry_run_at_the_same_time_is_refused(route):
    assert ra._PEOPLE_DRY_RUN.acquire(blocking=False)
    try:
        with pytest.raises(HTTPException) as e:
            ra.admin_people_sync_dry_run(claims=SUPER)
        assert e.value.status_code == 409 and e.value.detail["code"] == "busy"
    finally:
        ra._PEOPLE_DRY_RUN.release()


def test_a_dry_run_is_audited_and_says_when_it_ran(route):
    route["fetch"] = [_pod("p1", "Pod A", "ada@x.test")]
    out = ra.admin_people_sync_dry_run(claims=SUPER)
    assert out["pods"] == 1 and out["at"] and out["enabled"] is True
    (uid, action, details), = route["audit"]
    assert action == ps.ACTION_DRY_RUN and details["pods"] == 1


def test_a_web_decision_closes_the_slack_cards(route, monkeypatch):
    row = {"id": 7, "status": "approved", "applied_count": 2, "cards": [{"x": 1}],
           "removals": [{}, {}]}
    seen = {}

    def decide(hold_id, *, approve, actor_id, actor_name):
        seen.update(hold_id=hold_id, approve=approve, actor_id=actor_id)
        return row

    monkeypatch.setattr(ps, "decide", decide)
    out = ra.admin_people_sync_decide(7, ra.PeopleSyncDecisionIn(approve=True), claims=SUPER)
    assert out == {"id": 7, "status": "approved", "applied": 2, "removals": 2}
    assert seen == {"hold_id": 7, "approve": True, "actor_id": SUPER["sub"]}
    assert route["cards"] and "in the web app" in route["cards"][0]


@pytest.mark.parametrize("status,code", [(404, "not_found"), (409, "conflict")])
def test_a_refused_decision_keeps_its_status(route, monkeypatch, status, code):
    def decide(*a, **k):
        raise ps.HoldDecisionRefused("Already approved.", status)

    monkeypatch.setattr(ps, "decide", decide)
    with pytest.raises(HTTPException) as e:
        ra.admin_people_sync_decide(7, ra.PeopleSyncDecisionIn(approve=False), claims=SUPER)
    assert e.value.status_code == status and e.value.detail["code"] == code
    assert route["cards"] == []


# --- the card text ------------------------------------------------------------


def test_a_slack_id_is_a_mention_and_a_local_account_is_a_name():
    hold = {"removals": [{}], "applied_count": 1}
    assert "<@U0AAAAAAAA>" in card.decided_text(hold, approved=True, actor_id="U0AAAAAAAA")
    text = card.decided_text(hold, approved=False, actor_id="local:ops", actor_name="Ops",
                             via="the web app")
    assert "<@" not in text and "Ops in the web app" in text


# --- the switch in the script and in System configuration ---------------------


def _script():
    spec = importlib.util.spec_from_file_location(
        "sync_people_teams_under_test", ROOT / "scripts" / "sync_people_teams.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_daily_run_skips_when_the_switch_is_off(monkeypatch, capsys):
    mod = _script()
    rows = []
    monkeypatch.setattr(mod.ps, "enabled", lambda: False)
    monkeypatch.setattr(mod.ps, "fetch", lambda *a: pytest.fail("People was called"))
    monkeypatch.setattr(mod.db, "transaction", lambda: FakeTxn(object()))
    monkeypatch.setattr(mod.audit, "log_in",
                        lambda cur, rid, uid, name, action, details=None:
                        rows.append(action))
    monkeypatch.setattr(sys, "argv", ["sync_people_teams.py", "--apply"])
    assert mod.main() == 0
    assert rows == [ps.ACTION_SKIPPED]
    assert "Nothing written" in capsys.readouterr().out


def test_the_switch_is_a_toggle_in_system_configuration():
    assert config_admin._TYPES["people_sync_enabled"] == "bool"
    assert config_admin._TYPES["people_sync_max_disable"] == "int"


def test_the_migration_turns_the_sync_on_by_default():
    sql = (ROOT / "migrations" / "226_people_sync_switch.sql").read_text()
    assert "('people_sync_enabled', 'on'" in sql and "ON CONFLICT (key) DO NOTHING" in sql
