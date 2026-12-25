"""Emergency mode from the first click to the last notice, on a real database."""
import os

import pytest

from queryhub import (config as cfg, core_submit, db, emergency, emergency_notices,
                           jr_dba)
from queryhub.slack_app import notifications
from test_integration_jr_dba_rules import (  # noqa: F401
    CAPPED, CLOSED, FREE, JR, JR2, PROD, SUPER, world)
from test_integration_jr_dba_submit import WRITE, _prep, ready  # noqa: F401

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.environ.get("QH_RUN_INTEGRATION"),
                       reason="set QH_RUN_INTEGRATION=1 (with a reachable control DB) to run"),
]

WHY = "the ledger is down and nobody answers"


def _wipe():
    db.execute("DELETE FROM jr_event_outbox WHERE principal_id = ANY(%s)", ([JR, JR2],))
    db.execute("UPDATE requests SET emergency_id = NULL WHERE requester_slack_id = ANY(%s)",
               ([JR, JR2],))
    db.execute("DELETE FROM emergency_session WHERE principal_id = ANY(%s)", ([JR, JR2],))


@pytest.fixture
def on(ready, monkeypatch):  # noqa: F811
    box = {"on": True, "emergency_max_per_day": 2, "emergency_max_requests": 100}
    monkeypatch.setattr(emergency, "enabled", lambda: box["on"])
    monkeypatch.setattr(cfg, "get_int", lambda k, d=None: box.get(k, d))
    db.execute("UPDATE bot_config SET value = 'on' WHERE key = %s", (emergency.SWITCH,))
    _wipe()
    yield ready, box
    _wipe()
    db.execute("UPDATE bot_config SET value = 'off' WHERE key = %s", (emergency.SWITCH,))


def _submit(target, sql=WRITE, sso=True, **over):
    prep = _prep(target, sql, sso=sso, own_session=True, **over)
    assert isinstance(prep, core_submit.Prepared), prep
    out = core_submit.create_request(prep)
    row = db.fetch_one("SELECT id, status, jr_basis, emergency_id FROM requests WHERE id = %s",
                       (out.row["id"],))
    return row, out


def _kinds():
    return [r["kind"] for r in db.fetch_all(
        "SELECT kind FROM jr_event_outbox WHERE principal_id = %s ORDER BY id", (JR,))]


def _code(fn, *a):
    with pytest.raises(emergency.Refused) as e:
        fn(*a)
    return e.value.code


def test_an_open_session_runs_a_production_write_at_once(on):
    t, _ = on
    s = emergency.open_session(JR, "IT Jr One", WHY)
    row, out = _submit(t[PROD])
    assert (row["status"], row["jr_basis"], row["emergency_id"]) == (
        "approved", "emergency", s["id"])
    assert out.auto_approved
    assert jr_dba.at_run(jr_dba.run_facts(row["id"]), t[PROD]).basis == "emergency"


def test_an_open_session_covers_a_write_that_the_person_sends_from_the_panel(on):
    t, _ = on
    s = emergency.open_session(JR, "IT Jr One", WHY)
    row, _ = _submit(t[PROD], origin="idp")
    assert (row["status"], row["jr_basis"], row["emergency_id"]) == (
        "approved", "emergency", s["id"])


@pytest.mark.parametrize("over", [
    {"sso": False}, {"origin": "cli"}, {"origin": "mcp"},
    {"sso": False, "origin": "idp"},
    {"sql": "CREATE EXTENSION pg_trgm"}, {"sql": "CREATE ROLE it_x LOGIN"},
    {"sql": "CREATE TABLE it_c AS SELECT query_to_xml('select pg_drop_repl' || 'x()', true, "
            "false, '') AS a"},
    {"sql": "CREATE TABLE it_c AS SELECT full_name AS n FROM it_people"},
    {"sql": "SELECT 1", "unmasked": True}])
def test_what_the_session_does_not_cover_waits(on, over):
    t, _ = on
    emergency.open_session(JR, "IT Jr One", WHY)
    row, out = _submit(t[PROD], **over)
    assert (row["status"], row["emergency_id"]) == ("pending", None)
    if "CREATE" in over.get("sql", ""):
        assert over["sql"][:60] in out.aa_warn


def test_no_session_no_power(on):
    t, box = on
    assert _submit(t[PROD])[0]["status"] == "pending"
    emergency.open_session(JR2, "IT Jr Two", WHY)
    assert _submit(t[PROD], sql=WRITE + " AND b = 3")[0]["status"] == "pending"


def test_the_request_limit(on):
    t, box = on
    box["emergency_max_requests"] = 1
    emergency.open_session(JR, "IT Jr One", WHY)
    assert _submit(t[PROD])[0]["status"] == "approved"
    row, out = _submit(t[PROD], sql=WRITE + " AND b = 3")
    assert row["status"] == "pending" and "limit of 1" in out.aa_warn


def test_who_opens_and_how_often(on):
    _, box = on
    assert _code(emergency.open_session, CAPPED, "x", WHY) == "not_jr_dba"
    assert _code(emergency.open_session, SUPER, "x", WHY) == "not_jr_dba"
    assert _code(emergency.open_session, JR, "x", "  too   short ") == "reason_too_short"
    first = emergency.open_session(JR, "x", WHY)
    assert _code(emergency.open_session, JR, "x", WHY) == "already_open"
    emergency.close(first["id"], JR, "x")
    second = emergency.open_session(JR, "x", WHY)
    emergency.close(second["id"], JR, "x")
    assert _code(emergency.open_session, JR, "x", WHY) == "day_limit"
    box["on"] = False
    assert _code(emergency.open_session, JR, "x", WHY) == "emergency_off"


def test_one_extension_with_a_new_reason(on):
    s = emergency.open_session(JR, "x", WHY)
    assert _code(emergency.extend, JR, "x", "short") == "reason_too_short"
    longer = emergency.extend(JR, "x", "the restore needs more time than one hour")
    assert (longer["ends_at"] - s["ends_at"]).total_seconds() == 3600
    assert _code(emergency.extend, JR, "x", WHY) == "extended_already"
    assert _code(emergency.extend, JR2, "x", WHY) == "not_open"


def test_a_close_cancels_what_waits(on):
    t, _ = on
    s = emergency.open_session(JR, "x", WHY)
    row, _out = _submit(t[PROD])
    assert _code(emergency.close, s["id"], JR2, "y") == "not_found"
    assert emergency.close(s["id"], SUPER, "The super") is True
    assert emergency.close(s["id"], SUPER, "The super") is False
    assert db.fetch_one("SELECT status FROM requests WHERE id = %s",
                        (row["id"],))["status"] == "cancelled"
    got = db.fetch_one("SELECT details FROM audit_log WHERE action = 'emergency_closed' "
                       " ORDER BY id DESC LIMIT 1")["details"]
    assert (got["requests"], got["cancelled"], got["why"]) == (1, 1, "super_admin")


def test_the_sweep_ends_warns_and_reports_once(on):
    t, _ = on
    s = emergency.open_session(JR, "x", WHY)
    row, _out = _submit(t[PROD])
    db.execute("UPDATE requests SET status = 'completed', row_count = 3, executed_at = NOW() "
               " WHERE id = %s", (row["id"],))
    db.execute("UPDATE emergency_session SET opened_at = NOW() - interval '55 minutes', "
               " ends_at = NOW() + interval '5 minutes' WHERE id = %s", (s["id"],))
    emergency.sweep()
    emergency.sweep()
    assert _kinds() == ["opened", "ending", "run_finished"]
    db.execute("UPDATE emergency_session SET opened_at = NOW() - interval '61 minutes', "
               " ends_at = NOW() - interval '1 minute' WHERE id = %s", (s["id"],))
    emergency.sweep()
    emergency.sweep()
    assert _kinds() == ["opened", "ending", "run_finished", "closed"]
    assert emergency.current(JR) is None


def test_a_slack_outage_delays_the_notice_and_sends_it_once(on, monkeypatch):
    monkeypatch.setattr(cfg, "ENV", type("E", (), {"slack_enabled": True})())
    monkeypatch.setattr(emergency_notices, "super_admins", lambda: ["U0ONE", "U0TWO"])
    sent, down = [], {"U0TWO"}

    def dm(client, who, text, *a, **k):
        if who in down:
            raise ConnectionError("down")
        sent.append((who, text))
    monkeypatch.setattr(notifications, "dm_requester", dm)
    db.execute("DELETE FROM jr_event_outbox")
    emergency.open_session(JR, "x", WHY)
    emergency_notices.tick(object())
    assert [w for w, _ in sent] == ["U0ONE"]
    down.clear()
    emergency_notices.tick(object())
    emergency_notices.tick(object())
    assert [w for w, _ in sent] == ["U0ONE", "U0TWO"]
    assert WHY in sent[0][1]


def test_the_editor_preview_agrees_with_the_submit(on):
    t, _ = on
    ask = dict(tier="rw", sso=True, origin="web", target=t[PROD], database="d")
    assert emergency.preview(JR, WRITE, **ask) == (False, None)
    emergency.open_session(JR, "x", WHY)
    assert emergency.preview(JR, WRITE, **ask) == (True, None)
    covered, note = emergency.preview(JR, "CREATE EXTENSION pg_trgm", **{**ask, "tier": "ddl"})
    assert covered is False and "CREATE EXTENSION" in note
    assert emergency.preview(JR, WRITE, **{**ask, "sso": False}) == (False, None)
    assert emergency.preview(JR, WRITE, **{**ask, "target": t[CLOSED]}) == (False, None)
    assert emergency.preview(JR, WRITE, **{**ask, "target": t[FREE]}) == (False, None)


def test_a_row_that_always_fails_does_not_hold_the_others(on, monkeypatch):
    monkeypatch.setattr(cfg, "ENV", type("E", (), {"slack_enabled": True})())
    monkeypatch.setattr(emergency_notices, "super_admins", lambda: ["U0ONE"])
    sent = []

    def dm(client, who, text, *a, **k):
        if "opened* by" in text:
            raise ConnectionError("this text always fails")
        sent.append(text)
    monkeypatch.setattr(notifications, "dm_requester", dm)
    db.execute("DELETE FROM jr_event_outbox")
    s = emergency.open_session(JR, "x", WHY)
    emergency.close(s["id"], JR, "x")
    with db.transaction() as cur:
        emergency.note(cur, "extended", JR, session_id=s["id"], payload={"broken": True})
    for _ in range(4):
        emergency_notices.tick(object())
    assert any("is closed" in t for t in sent)
    assert any("Read the audit log" in t for t in sent)
