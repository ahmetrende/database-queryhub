"""The admin with a DDL ceiling (capped_admin.py): what skips the wait, who
decides on unmasked data, and which page is closed."""
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from queryhub import access, admins, auto_approve, capped_admin, engines, jr_dba
from queryhub.web import admin as web_admin
from queryhub.web import routes_admin

CAPPED, SUPER, OTHER, JR, RO_ADMIN, TEMP = (
    "U0CAPPED01", "U0SUPER001", "U0OTHER001", "U0JRDBA001", "U0ROADM001", "U0TEMP0001")
TEST, PROD, CLOSED = 60, 10, 1
# conftest says "nobody" for both. This file tests the real answers.
_IS_CAPPED, _IS_JR = capped_admin.is_capped, jr_dba.is_jr


def _role(**kw):
    return {"role": "admin", "all_teams": True, "all_targets": True,
            "scope_team_id": None, "scope_target_id": None, "max_tier": "ddl",
            "any_tier": False, "valid_until": None, "level": None,
            "all_databases": True, "scope_database_name": None,
            "excluded_databases": [], **kw}


ROLES = {
    CAPPED: [_role()],
    OTHER: [_role()],
    SUPER: [_role(max_tier=None, any_tier=True)],
    JR: [_role(level="jr_dba")],
    RO_ADMIN: [_role(max_tier="ro")],
    TEMP: [_role(valid_until="2027-01-01")],
}


def _target(tid, engine="postgres"):
    return SimpleNamespace(id=tid, engine=engine, alias=f"t{tid}", engine_config={})


@pytest.fixture(autouse=True)
def _world(monkeypatch):
    from queryhub import grants
    monkeypatch.setattr(capped_admin, "is_capped", _IS_CAPPED)
    monkeypatch.setattr(jr_dba, "is_jr", _IS_JR)
    monkeypatch.setattr(access, "roles", lambda p: ROLES.get(p, []))
    monkeypatch.setattr(admins, "_v2", lambda: True)
    monkeypatch.setattr(access, "target_is_super_admin_only", lambda t: t == CLOSED)
    monkeypatch.setattr(grants, "control_plane_target_ids", lambda: {CLOSED})
    monkeypatch.setattr(capped_admin.db, "fetch_all", lambda *a: [
        {"id": TEST, "free_for_jr": True, "super_admin_only": False},
        {"id": CLOSED, "free_for_jr": False, "super_admin_only": True}])
    monkeypatch.setattr(auto_approve, "effective_grant", lambda *a, **k: None)
    monkeypatch.setattr(engines, "auto_approve_allowed", lambda t: True)
    monkeypatch.setattr(engines, "archive_rule_applies", lambda t: False)


@pytest.mark.parametrize("who,yes", [
    (CAPPED, True), (SUPER, False), (JR, False), (RO_ADMIN, False),
    (TEMP, False), ("U0NOBODY01", False), (None, False)])
def test_who_has_the_role(who, yes):
    assert capped_admin.is_capped(who) is yes


@pytest.mark.parametrize("target,tier,basis", [
    (PROD, "ro", capped_admin.BASIS_READ),
    (PROD, "rw", None), (PROD, "ddl", None),
    (TEST, "ro", capped_admin.BASIS_READ),
    (TEST, "rw", capped_admin.BASIS_TEST),
    (TEST, "ddl", None),
    (CLOSED, "ro", None), (CLOSED, "rw", None)])
def test_what_skips_the_wait(target, tier, basis):
    got = auto_approve.decision(CAPPED, tier, _target(target))
    assert (got or {}).get("basis") == basis


def test_the_connection_list_gets_the_same_answer_from_one_read():
    seen = capped_admin.view(CAPPED)
    got = auto_approve.decision(CAPPED, "ro", _target(PROD), jr=None, capped=seen)
    assert got["basis"] == capped_admin.BASIS_READ


def test_a_target_with_auto_approve_off_still_waits(monkeypatch):
    monkeypatch.setattr(engines, "auto_approve_allowed", lambda t: False)
    assert auto_approve.decision(CAPPED, "ro", _target(PROD)) is None


@pytest.mark.parametrize("who", [RO_ADMIN, TEMP, "U0NOBODY01"])
def test_nothing_changes_for_other_people(who):
    assert auto_approve.decision(who, "ro", _target(TEST)) is None
    assert auto_approve.decision(who, "rw", _target(TEST)) is None


def test_a_waiver_wins_over_the_role(monkeypatch):
    waiver = {"id": 5, "max_tier": "rw"}
    monkeypatch.setattr(auto_approve, "effective_grant", lambda *a, **k: waiver)
    assert auto_approve.decision(CAPPED, "ro", _target(PROD)) is waiver


def _request(**kw):
    return {"id": 7, "requester_slack_id": CAPPED, "required_tier": "ro",
            "target_server_id": PROD, "database_name": "app", "query": "SELECT 1",
            "engine": "postgres", "unmasked": True, "origin": "web", **kw}


@pytest.mark.parametrize("who,yes", [(CAPPED, False), (OTHER, False), (SUPER, True)])
def test_only_a_super_admin_decides_on_unmasked_data(who, yes, monkeypatch):
    monkeypatch.setattr(access, "can_approve", lambda *a: True)
    assert admins.can_approve(who, _request()) is yes


def test_a_short_row_cannot_skip_the_rule(monkeypatch):
    monkeypatch.setattr(access, "can_approve", lambda *a: True)
    monkeypatch.setattr(admins.db, "fetch_one", lambda *a: {"unmasked": True})
    row = _request()
    del row["unmasked"]
    assert admins.can_approve(OTHER, row) is False


def test_a_masked_read_keeps_the_old_rule(monkeypatch):
    monkeypatch.setattr(access, "can_approve", lambda *a: True)
    assert admins.can_approve(OTHER, _request(unmasked=False)) is True


@pytest.mark.parametrize("facts,yes", [
    ({"unmasked": True, "unmask_approved_by": SUPER, "requester_slack_id": CAPPED}, True),
    ({"unmasked": True, "unmask_approved_by": None, "requester_slack_id": CAPPED}, False),
    ({"unmasked": True, "unmask_approved_by": OTHER, "requester_slack_id": CAPPED}, False),
    ({"unmasked": False, "unmask_approved_by": SUPER, "requester_slack_id": CAPPED}, False),
    # The requester lost the role after the approval.
    ({"unmasked": True, "unmask_approved_by": SUPER, "requester_slack_id": RO_ADMIN}, False),
    ({}, False)])
def test_when_the_run_takes_the_mask_off(facts, yes):
    assert capped_admin.may_unmask(facts) is yes


def test_the_roles_page_is_closed(monkeypatch):
    monkeypatch.setattr(routes_admin.db, "fetch_all", lambda *a: [])
    with pytest.raises(HTTPException) as e:
        routes_admin.admin_roles({"sub": CAPPED})
    assert e.value.status_code == 403
    for who in (SUPER, JR, RO_ADMIN):
        assert routes_admin.admin_roles({"sub": who})["roles"] == []


def test_the_profile_names_the_role(monkeypatch):
    monkeypatch.setattr(web_admin.admins, "get_scope", lambda p: {"permanent": {
        "max_tier": "ddl", "scope_target_ids": None, "enabled": True}})
    assert web_admin.admin_block(CAPPED)["level"] == "capped"
    assert web_admin.admin_block(JR)["level"] == "jr_dba"
    assert "level" not in web_admin.admin_block(RO_ADMIN)
