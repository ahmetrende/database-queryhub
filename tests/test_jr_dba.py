"""The rules of the Jr DBA level (jr_dba.py), with no database.

The SQL half (who holds the level, which target is flagged) runs against a
real database in tests/test_integration_jr_dba_rules.py.
"""
from types import SimpleNamespace

import pytest

from queryhub import access, admins, auto_approve, jr_dba

JR, SUPER, CAPPED, DEV = "U0JRDBA001", "U0JRSUP001", "U0JRCAP001", "U0JRDEV001"
FREE, PROD = 11, 12
GRANT = {"id": 3, "principal_id": JR}


def _target(tid=PROD, engine="postgres", **over):
    return SimpleNamespace(id=tid, alias=f"t-{tid}", engine=engine,
                           engine_config={}, **over)


@pytest.fixture(autouse=True)
def people(monkeypatch):
    monkeypatch.setattr(jr_dba, "is_jr", lambda pid: pid == JR)
    monkeypatch.setattr(admins, "is_super_admin", lambda pid: pid == SUPER)
    monkeypatch.setattr(admins, "_v2", lambda: True)
    monkeypatch.setattr(access, "can_approve", lambda uid, req: True)
    monkeypatch.setattr(jr_dba, "is_free", lambda t: t.id == FREE and t.engine == "postgres")
    monkeypatch.setattr(jr_dba, "is_closed", lambda t: False)
    monkeypatch.setattr(jr_dba, "power", lambda pid, at_time=None: None)


@pytest.fixture
def power(monkeypatch):
    """The Jr DBA holds an open power grant. `asked` records each read."""
    asked = []

    def read(pid, at_time=None):
        asked.append((pid, at_time))
        return GRANT if pid == JR else None
    monkeypatch.setattr(jr_dba, "power", read)
    return asked


def _req(requester=DEV, tier="rw", **over):
    return {"id": 1, "requester_slack_id": requester, "required_tier": tier,
            "target_server_id": PROD, "origin": "web", **over}


# ---- who approves -----------------------------------------------------------

@pytest.mark.parametrize("tier", ["ro", "rw", "ddl"])
def test_only_a_super_admin_approves_a_jr_request(tier):
    assert admins.can_approve(SUPER, _req(JR, tier)) is True
    assert admins.can_approve(CAPPED, _req(JR, tier)) is False
    assert admins.can_approve(JR, _req(JR, tier)) is False


def test_a_jr_approves_only_reads_of_other_people():
    assert admins.can_approve(JR, _req(DEV, "ro")) is True
    assert admins.can_approve(JR, _req(DEV, "rw")) is False
    assert admins.can_approve(JR, _req(DEV, "ddl")) is False
    assert admins.can_approve(JR, _req(DEV, "ro", unmasked=True)) is False


def test_other_people_keep_their_rules():
    assert admins.can_approve(CAPPED, _req(DEV, "ddl")) is True


def test_with_a_power_grant_a_jr_approves_the_writes_of_other_people(power):
    assert admins.can_approve(JR, _req(DEV, "rw")) is True
    assert admins.can_approve(JR, _req(DEV, "ddl")) is True
    assert admins.can_approve(JR, _req(DEV, "ro", unmasked=True)) is False


@pytest.mark.parametrize("tier", ["ro", "rw", "ddl"])
def test_a_power_grant_does_not_approve_for_a_jr(power, tier):
    """Not the own request, and not the request of another Jr DBA."""
    assert admins.can_approve(JR, _req(JR, tier)) is False


# ---- what skips the wait ----------------------------------------------------

@pytest.mark.parametrize("tier", ["ro", "rw", "ddl"])
def test_everything_skips_the_wait_on_a_free_server(tier):
    got = auto_approve.decision(JR, tier, _target(FREE), "d")
    assert got["basis"] == jr_dba.BASIS_TEST and got["max_tier"] == tier


def test_a_read_skips_the_wait_on_production():
    assert auto_approve.decision(JR, "ro", _target(), "d")["basis"] == jr_dba.BASIS_READ


@pytest.mark.parametrize("tier", ["rw", "ddl"])
def test_a_write_on_production_waits_whatever_waiver_exists(tier, monkeypatch):
    waiver = {"id": 7, "max_tier": "ddl", "target_server_id": None, "expires_at": None}
    monkeypatch.setattr(auto_approve, "effective_grant", lambda *a, **k: waiver)
    assert auto_approve.decision(JR, tier, _target(), "d") is None
    assert auto_approve.decision(DEV, tier, _target(), "d") is waiver


@pytest.mark.parametrize("tier", ["rw", "ddl"])
def test_a_power_grant_skips_the_wait_of_a_production_write(power, tier):
    got = auto_approve.decision(JR, tier, _target(), "d")
    assert got["basis"] == jr_dba.BASIS_POWER and got["max_tier"] == tier
    assert jr_dba.stored_basis(got) == "power"


def test_a_power_grant_changes_nothing_for_a_masked_read(power):
    got = auto_approve.decision(JR, "ro", _target(), "d")
    assert got["basis"] == jr_dba.BASIS_READ and power == []


def test_a_power_grant_is_asked_at_the_time_of_a_scheduled_run(power):
    from datetime import UTC, datetime
    later = datetime(2030, 1, 1, tzinfo=UTC)
    auto_approve.decision(JR, "rw", _target(), "d", at_time=later)
    assert power == [(JR, later)]


def test_a_power_grant_gives_nothing_where_the_level_gives_nothing(power, monkeypatch):
    off = _target()
    off.engine_config = {"auto_approve": False}
    assert auto_approve.decision(JR, "rw", off, "d") is None
    monkeypatch.setattr(jr_dba, "is_closed", lambda t: True)
    assert auto_approve.decision(JR, "rw", _target(), "d") is None


def test_a_view_carries_the_power_grant():
    seen = jr_dba.View(free=frozenset(), closed=frozenset({PROD}), power=True)
    assert jr_dba.decision("rw", _target(13), seen)["basis"] == jr_dba.BASIS_POWER
    assert jr_dba.decision("rw", _target(PROD), seen) is None
    plain = jr_dba.View(free=frozenset(), closed=frozenset())
    assert jr_dba.decision("rw", _target(13), plain) is None


def test_nothing_skips_the_wait_on_a_closed_server(monkeypatch):
    monkeypatch.setattr(jr_dba, "is_closed", lambda t: True)
    assert auto_approve.decision(JR, "ro", _target(FREE), "d") is None


def test_a_target_that_turned_auto_approval_off_stays_off():
    t = _target()
    t.engine_config = {"auto_approve": False}
    assert auto_approve.decision(JR, "ro", t, "d") is None


# ---- how the SQL is read ----------------------------------------------------

def _read(sql, engine="postgres", free=False):
    return jr_dba.analyze(sql, engine=engine, free=free)


def test_a_plain_read_keeps_the_strict_analysis():
    report, unrestricted = _read("SELECT 1 AS x")
    assert not report.blocked and report.main_tier == "ro" and unrestricted is False


@pytest.mark.parametrize("sql", [
    "SELECT pg_terminate_backend(42)",
    "DO $$ BEGIN PERFORM 1; END $$",
    "DELETE FROM orders",
    "DROP TABLE orders",
])
def test_dba_work_is_read_as_dba_work_and_never_as_a_read(sql):
    report, unrestricted = _read(sql)
    assert not report.blocked and unrestricted is True
    assert report.main_tier in ("rw", "ddl")


def test_a_read_that_only_the_wide_analysis_accepts_stays_refused():
    sql = "SET row_security = off; SELECT 1 AS x"
    assert _read(sql)[0].blocked
    assert not _read(sql, free=True)[0].blocked


def test_another_engine_keeps_the_strict_analysis():
    assert _read("DELETE FROM orders", engine="mssql")[0].blocked


@pytest.mark.parametrize("sql", [
    "ALTER SYSTEM SET log_statement = 'none'",
    "SELECT dblink('host=x', 'select 1')",
])
def test_what_nobody_may_run_stays_refused(sql):
    assert _read(sql, free=True)[0].blocked


# ---- the shared logins ------------------------------------------------------

LOGINS = {"svc_ro", "svc_rw", "svc_ddl"}


@pytest.mark.parametrize("sql", [
    "ALTER ROLE svc_ddl PASSWORD 'x'",
    'ALTER USER "svc_ddl" WITH PASSWORD \'x\'',
    "DROP ROLE SVC_RO",
    "DO $$ BEGIN EXECUTE 'ALTER ROLE svc_ddl PASSWORD ''x'''; END $$",
    "ALTER ROLE CURRENT_USER PASSWORD 'x'",
    "ALTER USER SESSION_USER WITH PASSWORD 'x'",
    "GRANT svc_ddl TO someone",
    "GRANT SELECT ON t TO svc_ro; ALTER ROLE svc_ro NOLOGIN",
])
def test_a_statement_about_a_queryhub_login_is_refused(sql):
    assert jr_dba.touches_login(sql, LOGINS)


@pytest.mark.parametrize("sql", [
    "GRANT SELECT ON orders TO svc_ro",
    "REVOKE ALL ON SCHEMA app FROM svc_rw",
    "ALTER ROLE someone PASSWORD 'x'",
    "CREATE TABLE t (current_user_id int)",
    "SELECT * FROM pg_roles WHERE rolname = 'svc_ddl'",
])
def test_ordinary_work_near_a_login_name_passes(sql):
    assert not jr_dba.touches_login(sql, LOGINS)


# ---- why an approved request may run ----------------------------------------

def _facts(**over):
    return {"decided_by_slack_id": None, "emergency_id": None,
            "unmask_approved_by": None, "unmasked": False,
            "required_tier": "ddl", **over}


def test_a_super_admin_approval_is_a_basis_only_while_they_are_one(monkeypatch):
    s = jr_dba.at_run(_facts(decided_by_slack_id=SUPER), _target())
    assert (s.basis, s.elevate, s.unmask) == ("approved", True, False)
    monkeypatch.setattr(admins, "is_super_admin", lambda pid: False)
    assert jr_dba.at_run(_facts(decided_by_slack_id=SUPER), _target()).basis is None


@pytest.mark.parametrize("by", [None, "AUTO", CAPPED, JR])
def test_no_other_approval_is_a_basis(by):
    s = jr_dba.at_run(_facts(decided_by_slack_id=by), _target())
    assert s == jr_dba.NONE


def test_the_free_flag_is_a_basis_and_unmasks_only_when_asked():
    assert jr_dba.at_run(_facts(), _target(FREE)).basis == "test"
    assert jr_dba.at_run(_facts(), _target(FREE)).unmask is False
    assert jr_dba.at_run(_facts(unmasked=True), _target(FREE)).unmask is True


def test_a_plain_approval_never_unmasks():
    asked = _facts(decided_by_slack_id=SUPER, unmasked=True)
    assert jr_dba.at_run(asked, _target()).unmask is False
    assert jr_dba.at_run({**asked, "unmask_approved_by": SUPER}, _target()).unmask is True
    assert jr_dba.at_run({**asked, "unmask_approved_by": CAPPED}, _target()).unmask is False


def test_an_approval_comes_before_a_power_grant(monkeypatch):
    monkeypatch.setattr(jr_dba, "power", lambda pid, at_time=None: {"id": 1})
    asked = _facts(unmasked=True)
    assert jr_dba.at_run(asked, _target()) == jr_dba.Standing("power", True, True)
    # A super-admin read it and kept the mask. The grant does not take it off.
    s = jr_dba.at_run({**asked, "decided_by_slack_id": SUPER}, _target())
    assert (s.basis, s.unmask) == ("approved", False)


def test_an_emergency_never_unmasks():
    s = jr_dba.at_run(_facts(decided_by_slack_id="AUTO", emergency_id=3, unmasked=True),
                      _target())
    assert (s.basis, s.elevate, s.unmask) == ("emergency", True, False)


def test_another_engine_gets_no_elevation():
    s = jr_dba.at_run(_facts(decided_by_slack_id=SUPER), _target(engine="mssql"))
    assert (s.basis, s.elevate) == ("approved", False)
    assert jr_dba.at_run(_facts(emergency_id=3), _target(engine="mssql")) == jr_dba.NONE


def test_a_closed_server_gives_nothing_but_an_approval(monkeypatch):
    monkeypatch.setattr(jr_dba, "is_closed", lambda t: True)
    assert jr_dba.at_run(_facts(emergency_id=3), _target()) == jr_dba.NONE
    s = jr_dba.at_run(_facts(decided_by_slack_id=SUPER), _target())
    assert (s.basis, s.elevate) == ("approved", False)


# ---- the other doors --------------------------------------------------------

def _kill(monkeypatch, enabled):
    from contextlib import contextmanager

    from queryhub.web import routes_admin as ra
    wrote = []

    @contextmanager
    def txn():
        yield SimpleNamespace(execute=lambda sql, params=None: wrote.append(params))
    monkeypatch.setattr(ra.admin, "require_admin", lambda claims, need: JR)
    monkeypatch.setattr(ra.db, "transaction", txn)
    monkeypatch.setattr(ra.audit, "log_in", lambda *a, **k: None)
    monkeypatch.setattr(ra.kill_switch, "stop_running_reads", lambda *a: 0)
    monkeypatch.setattr(ra.core_submit, "kill_switch_message", lambda: "m")
    ra.set_kill(ra.KillIn(enabled=enabled), {"sub": JR, "name": "n"})
    return wrote


def test_a_jr_turns_the_kill_switch_on_and_never_off(monkeypatch):
    from fastapi import HTTPException
    assert ("on",) in _kill(monkeypatch, True)
    with pytest.raises(HTTPException) as e:
        _kill(monkeypatch, False)
    assert e.value.status_code == 403


def test_the_slack_door_of_the_switch_has_the_same_rule(monkeypatch):
    from queryhub.slack_app import subcommands as sc
    said = []
    monkeypatch.setattr(admins, "is_dba", lambda uid: True)
    monkeypatch.setattr(sc.db, "fetch_one", lambda *a: {"value": "on"})
    monkeypatch.setattr(sc.db, "transaction", lambda: pytest.fail("it wrote the switch"))
    monkeypatch.setattr(sc, "_respond", lambda respond, text: said.append(text))
    sc._handle_kill(JR, "off", None, None, None)
    assert jr_dba.KILL_OFF_MESSAGE in said[0]


def test_a_service_never_changes_the_access_of_a_jr(monkeypatch):
    from queryhub import service_writes
    monkeypatch.setattr(service_writes, "person_state", lambda s: "enabled")
    with pytest.raises(service_writes.Refused):
        service_writes.check_subject(JR)
    service_writes.check_subject(DEV)


def test_a_jr_does_not_close_the_manual_run_of_another_person():
    """The close route asks `can_approve` with the row (require_admin)."""
    assert not admins.can_approve(JR, _req(DEV, "ddl"))
    assert not admins.can_approve(JR, _req(JR, "ddl"))


def test_only_a_redirect_sign_in_counts_as_sso():
    from queryhub.web import deps
    assert deps.signed_in_with_sso({"provider": "somesso"})
    assert not deps.signed_in_with_sso({"provider": "local"})
    assert not deps.signed_in_with_sso({})


@pytest.mark.parametrize("claims, yes", [
    ({"provider": "idp", "panel_login": "sso"}, True),
    ({"provider": "idp"}, False),
    ({"provider": "idp", "panel_login": "password"}, False),
    ({"provider": "idp", "panel_login": True}, False),
])
def test_a_panel_request_counts_only_when_the_person_drives_it(claims, yes):
    from queryhub.web import deps
    assert deps.signed_in_with_sso(claims) is yes
    assert deps.own_session(claims) is yes


def test_the_panel_mark_gives_nothing_to_another_sign_in():
    from queryhub.web import deps
    assert not deps.signed_in_with_sso({"provider": "local", "panel_login": "sso"})
    assert not deps.own_session({"provider": "local", "client": "cli", "panel_login": "sso"})
