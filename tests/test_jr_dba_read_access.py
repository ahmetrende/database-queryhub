"""Rule 6 of admin_changes.py: the read access that a Jr DBA gives alone."""
import pytest

from queryhub import (access_requests, admin_changes, admins, grants, jr_dba,
                           service_writes, teams)
from queryhub.slack_app import handlers

JR, JR2, DEV = "U0JRDBA001", "U0JRDBA002", "U0DEVELOP1"


@pytest.fixture
def rules(monkeypatch):
    s = {"held": None, "state": "enabled", "can": True}
    monkeypatch.setattr(jr_dba, "is_jr", lambda p: p in (JR, JR2))
    monkeypatch.setattr(admin_changes.db, "fetch_all", lambda *a: [])
    monkeypatch.setattr(grants, "control_plane_target_ids", lambda: {9})
    monkeypatch.setattr(service_writes, "person_state", lambda p: s["state"])
    monkeypatch.setattr(admins, "can_approve", lambda p, r: s["can"])
    monkeypatch.setattr(teams, "effective_grant_for_user", lambda p, t: s["held"])
    return s


@pytest.mark.parametrize("held", [None, {"mode": "ro"}])
def test_ro_for_another_person_needs_nobody(rules, held):
    rules["held"] = held
    admin_changes.check_gives_read(JR, [DEV], 1)


@pytest.mark.parametrize("people,target,over", [
    ([], 1, {}), ([JR], 1, {}), ([DEV, JR2], 1, {}), ([DEV], 9, {}),
    ([DEV], 1, {"state": None}), ([DEV], 1, {"state": "disabled"}),
    ([DEV], 1, {"can": False}), ([DEV], 1, {"held": {"mode": "rw"}}),
    ([DEV], 1, {"held": {"mode": "ddl"}})])
def test_the_rest_waits_for_a_super_admin(rules, people, target, over):
    rules.update(over)
    with pytest.raises(admin_changes.Refused):
        admin_changes.check_gives_read(JR, people, target)


@pytest.mark.parametrize("who,tier,only", [
    (JR, "rw", True), (JR, "ddl", True), (JR, "ro", False), (JR, None, False),
    (DEV, "rw", False)])
def test_who_gives_only_read(rules, who, tier, only):
    assert admins.jr_dba_gives_only_read(who, tier) is only


@pytest.mark.parametrize("tier,decided", [("ro", True), ("rw", False), ("ddl", False)])
def test_the_slack_button_follows_the_rule(rules, monkeypatch, tier, decided):
    """`can_approve` says yes here, as it does with an open power grant."""
    seen, said = [], []
    monkeypatch.setattr(handlers, "_guard_admin", lambda *a: True)
    monkeypatch.setattr(access_requests, "get", lambda i: {
        "id": i, "requested_tier": tier, "target_server_id": 1,
        "requester_slack_id": DEV, "database_name": "d"})
    monkeypatch.setattr(access_requests, "decide", lambda *a, **k: seen.append(a))
    monkeypatch.setattr(handlers.notifications, "dm_requester",
                        lambda c, u, t: said.append(t))
    handlers.handle_access_approve(
        lambda *a, **k: None, {"actions": [{"value": "5"}], "user": {"id": JR}}, None)
    assert bool(seen) is decided
    if not decided:
        assert "Only a super-admin" in said[0]
