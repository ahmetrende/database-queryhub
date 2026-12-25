"""The power grant of a Jr DBA (migration 242), on a real database: who gets
one, what it lets through, and which notices it writes."""
import importlib.util
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from queryhub import (auto_approve, core_submit, db, emergency, emergency_notices,
                           jr_dba, jr_power)
from test_integration_jr_dba_rules import (  # noqa: F401
    CAPPED, CLOSED, FREE, JR, JR2, PROD, SUPER, world)
from test_integration_jr_dba_submit import READ, WRITE, _prep, ready  # noqa: F401

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.environ.get("QH_RUN_INTEGRATION"),
                       reason="set QH_RUN_INTEGRATION=1 (with a reachable control DB) to run"),
]
_spec = importlib.util.spec_from_file_location(
    "jr_dba_admin_power", Path(__file__).resolve().parents[1] / "scripts" / "jr_dba_admin.py")
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)

WHY = "works alone on the migration for three months"


def _wipe():
    db.execute("DELETE FROM jr_event_outbox WHERE principal_id = ANY(%s)", ([JR, JR2, CAPPED],))
    db.execute("DELETE FROM jr_power_grant WHERE principal_id = ANY(%s)", ([JR, JR2, CAPPED],))


@pytest.fixture
def clean(ready):  # noqa: F811
    _wipe()
    yield ready
    _wipe()


def _give(who=JR, days=90, reason=WHY):
    with db.transaction() as cur:
        return jr_power.give(cur, who, "IT Jr One", reason=reason, days=days, by=SUPER)


def _close(who=JR):
    with db.transaction() as cur:
        return jr_power.close(cur, who, SUPER)


def _send(target, sql, **over):
    prep = _prep(target, sql, **over)
    assert isinstance(prep, core_submit.Prepared), prep
    row = core_submit.create_request(prep).row
    return db.fetch_one("SELECT id, status, jr_basis, unmasked FROM requests WHERE id = %s",
                        (row["id"],))


def _kinds():
    return [r["kind"] for r in db.fetch_all(
        "SELECT kind FROM jr_event_outbox WHERE principal_id = %s ORDER BY id", (JR,))]


def _code(**kw):
    with pytest.raises(emergency.Refused) as e:
        _give(**kw)
    return e.value.code


# ---- what it lets through ---------------------------------------------------

@pytest.mark.parametrize("sql", [WRITE, "CREATE TABLE it_jr_x (a int)"])
def test_a_production_write_runs_at_once(clean, sql):
    assert _send(clean[PROD], "DELETE FROM it_jr_t WHERE a = 9")["status"] == "pending"
    _give()
    got = _send(clean[PROD], sql)
    assert (got["status"], got["jr_basis"]) == ("approved", "power")


def test_an_unmasked_read_runs_at_once_and_a_masked_read_has_no_basis(clean):
    _give()
    got = _send(clean[PROD], READ, unmasked=True, own_session=True)
    assert (got["status"], got["jr_basis"], got["unmasked"]) == ("approved", "power", True)
    plain = _send(clean[PROD], "SELECT 2 AS it_jr_probe")
    assert (plain["status"], plain["jr_basis"]) == ("approved", None)


def test_an_unmasked_result_still_needs_a_reason_and_a_session_of_the_person(clean):
    _give()
    assert _prep(clean[PROD], READ, unmasked=True).reason == "unmasked_own_session"
    assert _prep(clean[PROD], READ, unmasked=True, own_session=True,
                 justification=" ").field == "justification"


def test_it_gives_nothing_on_a_closed_target_and_to_another_account(clean):
    _give()
    # The level does not reach a closed target, and the grant adds nothing.
    assert _prep(clean[CLOSED], WRITE).field == "server"
    assert auto_approve.decision(JR, "rw", clean[CLOSED], "d") is None
    assert _send(clean[PROD], WRITE, who=JR2)["status"] == "pending"


def test_a_close_stops_it_and_cancels_what_waits(clean):
    _give()
    waits = _send(clean[PROD], WRITE)
    assert _close()["principal_id"] == JR and _close() is None
    assert db.fetch_one("SELECT status FROM requests WHERE id = %s",
                        (waits["id"],))["status"] == "cancelled"
    assert _send(clean[PROD], WRITE)["status"] == "pending"
    assert jr_dba.power(JR) is None
    assert _kinds() == ["power_given", "power_closed"]


# ---- who gets one -----------------------------------------------------------

def test_who_gets_a_grant_and_for_how_long(clean):
    assert _code(who=CAPPED) == "not_jr_dba"
    assert _code(days=0) == "bad_days" and _code(days=91) == "bad_days"
    assert _code(reason="short") == "reason_too_short"
    row = _give(days=90)
    assert timedelta(days=89) < row["ends_at"] - datetime.now(UTC) <= timedelta(days=90)
    assert _code() == "already_open"
    assert jr_dba.power(JR)["id"] == row["id"]
    assert jr_dba.power(JR, datetime.now(UTC) + timedelta(days=91)) is None
    assert jr_dba.view(JR).power is True and jr_dba.view(JR2).power is False


def test_the_claim_holds_an_open_grant_only(clean):
    _give()
    with db.transaction() as cur:
        assert jr_dba.hold_power(cur, JR)["principal_id"] == JR
        assert jr_dba.hold_power(cur, JR2) is None
    db.execute("UPDATE jr_power_grant SET granted_at = NOW() - interval '2 days', "
               " ends_at = NOW() - interval '1 minute' WHERE principal_id = %s", (JR,))
    with db.transaction() as cur:
        assert jr_dba.hold_power(cur, JR) is None
    assert jr_dba.power(JR) is None


# ---- the notices ------------------------------------------------------------

def test_the_sweep_ends_a_grant_and_reports_each_run_once(clean):
    _give()
    run = _send(clean[PROD], WRITE)
    db.execute("UPDATE requests SET status = 'completed', row_count = 3, executed_at = NOW() "
               " WHERE id = %s", (run["id"],))
    emergency.sweep()
    emergency.sweep()
    assert _kinds() == ["power_given", "run_finished"]
    db.execute("UPDATE jr_power_grant SET granted_at = NOW() - interval '2 days', "
               " ends_at = NOW() - interval '1 minute' WHERE principal_id = %s", (JR,))
    jr_power.sweep()
    jr_power.sweep()
    assert _kinds() == ["power_given", "run_finished", "power_closed"]
    # A new grant can follow one that ended.
    assert _give()["principal_id"] == JR


def test_the_text_of_each_notice(clean):
    _give()
    run = _send(clean[PROD], WRITE)
    db.execute("UPDATE requests SET status = 'completed', row_count = 3, executed_at = NOW() "
               " WHERE id = %s", (run["id"],))
    with db.transaction() as cur:
        emergency.note(cur, "run_started", JR, request_id=run["id"],
                       payload={"target": PROD, "database": "d", "tier": "rw",
                                "statements": 1, "basis": "power", "unmasked": True,
                                "why": "a written reason"})
    emergency.sweep()
    _close()
    texts = {e["kind"]: emergency_notices.text_of(e, {"query": WRITE}) for e in db.fetch_all(
        "SELECT kind, principal_id, session_id, request_id, payload FROM jr_event_outbox "
        " WHERE principal_id = %s ORDER BY id", (JR,))}
    assert "Power grant " in texts["power_given"] and WHY in texts["power_given"]
    assert f"<@{SUPER}>" in texts["power_given"] and f"<@{JR}>" in texts["power_given"]
    assert "runs with no approval" in texts["run_started"] and WRITE not in texts["run_started"]
    assert "power grant" in texts["run_started"] and "*State:* running" in texts["run_started"]
    assert "Unmasked data" in texts["run_started"] and "a written reason" in texts["run_started"]
    assert "executed with no approval" in texts["run_finished"] and "Rows: 3" in texts["run_finished"]
    assert "is closed" in texts["power_closed"] and f"<@{SUPER}> closed it" in texts["power_closed"]
    assert "Emergency" not in "".join(texts.values())


def test_an_account_without_slack_is_named_plainly():
    event = {"kind": "power_closed", "principal_id": "local:it_jr", "session_id": None,
             "request_id": None, "payload": {"grant": 4, "why": "ended", "cancelled": 0}}
    text = emergency_notices.text_of(event)
    assert "`local:it_jr`" in text and "<@" not in text and "The time ended." in text


# ---- one message for each run -----------------------------------------------

class _Slack:
    """A Slack client that records what it gets. `down` holds channels that fail."""

    def __init__(self):
        self.posts, self.updates, self.files, self.down = [], [], [], set()

    def conversations_open(self, users):
        return {"channel": {"id": "D" + users[1:]}}

    def chat_postMessage(self, **k):
        if k["channel"] in self.down:
            raise ConnectionError("down")
        self.posts.append(k)
        return {"channel": k["channel"], "ts": f"{len(self.posts)}.0"}

    def chat_update(self, **k):
        self.updates.append(k)
        return {"ok": True}

    def files_upload_v2(self, **k):
        self.files.append(k)


@pytest.fixture
def slack(clean, monkeypatch):
    """A run of the Jr DBA that started, and a Slack with two super-admins."""
    from queryhub import config as cfg
    monkeypatch.setattr(cfg, "ENV", type("E", (), {"slack_enabled": True})())
    monkeypatch.setattr(emergency_notices, "super_admins", lambda: ["U0ONE", "U0TWO"])
    _give()
    run = _send(clean[PROD], WRITE)
    db.execute("DELETE FROM jr_event_outbox WHERE principal_id = %s", (JR,))
    with db.transaction() as cur:
        emergency.note(cur, "run_started", JR, request_id=run["id"],
                       payload={"target": PROD, "database": "d", "tier": "rw",
                                "statements": 1, "basis": "power", "unmasked": False,
                                "why": "a written reason"})
    return _Slack(), run["id"]


def _finish(rid):
    db.execute("UPDATE requests SET status = 'completed', row_count = 3, executed_at = NOW() "
               " WHERE id = %s", (rid,))


def test_the_end_of_a_run_changes_the_message_of_its_start(slack):
    client, rid = slack
    emergency_notices.tick(client)
    assert [p["channel"] for p in client.posts] == ["D0ONE", "D0TWO"]
    assert "runs with no approval" in client.posts[0]["text"]
    assert WRITE not in str(client.posts[0])
    assert [(f["channel"], f["thread_ts"], f["content"]) for f in client.files] == [
        ("D0ONE", "1.0", WRITE), ("D0TWO", "2.0", WRITE)]
    _finish(rid)
    emergency_notices.tick(client)
    emergency_notices.tick(client)
    assert len(client.posts) == 2 and len(client.files) == 2      # no new message
    assert [(u["channel"], u["ts"]) for u in client.updates] == [("D0ONE", "1.0"),
                                                                 ("D0TWO", "2.0")]
    assert "executed with no approval" in client.updates[0]["text"]
    assert "Rows: 3" in client.updates[0]["text"] and "a written reason" in client.updates[0]["text"]


def test_a_receiver_who_missed_the_start_gets_one_message_at_the_end(slack):
    client, rid = slack
    client.down.add("D0TWO")
    emergency_notices.tick(client)
    assert [p["channel"] for p in client.posts] == ["D0ONE"]
    _finish(rid)
    client.down.clear()
    for _ in range(3):
        emergency_notices.tick(client)
    assert [p["channel"] for p in client.posts] == ["D0ONE", "D0TWO"]
    assert "executed with no approval" in client.posts[1]["text"]
    assert [u["channel"] for u in client.updates] == ["D0ONE"]
    assert db.fetch_one("SELECT count(*) AS n FROM jr_event_outbox "
                        " WHERE principal_id = %s AND sent_at IS NULL", (JR,))["n"] == 0


# ---- the operator script ----------------------------------------------------

def test_the_script_gives_lists_and_closes(clean, capsys):
    give = ["power", "give", JR, "--days", "30", "--reason", WHY, "--actor", SUPER]
    assert script.main(give) == 0
    assert "Dry run" in capsys.readouterr().out and jr_dba.power(JR) is None
    assert script.main([*give, "--apply"]) == 0
    assert "power grant #" in capsys.readouterr().out and jr_dba.power(JR) is not None
    assert script.main(["power", "list"]) == 0
    out = capsys.readouterr().out
    assert JR in out and WHY in out and "Dry run" not in out
    assert script.main([*give, "--apply"]) == 1
    assert "Close it first" in capsys.readouterr().err
    assert script.main(["power", "give", CAPPED, "--reason", WHY, "--actor", SUPER]) == 1
    assert script.main(["power", "close", JR, "--actor", SUPER, "--apply"]) == 0
    assert jr_dba.power(JR) is None
    assert script.main(["power", "close", JR, "--actor", SUPER, "--apply"]) == 0
    assert "no open power grant" in capsys.readouterr().out


def test_the_grant_ends_with_the_level(clean):
    _give()
    assert script.main(["level", "clear", JR, "--actor", SUPER, "--apply"]) == 0
    assert jr_dba.power(JR) is None and not jr_dba.is_jr(JR)
    assert "power_closed" in _kinds()


def test_a_request_that_a_super_admin_approved_is_not_a_run_with_no_approval(clean):
    _give()
    waits = _send(clean[PROD], WRITE, origin="mcp")
    assert (waits["status"], waits["jr_basis"]) == ("pending", None)
    facts = {**jr_dba.run_facts(waits["id"]), "decided_by_slack_id": SUPER}
    assert jr_dba.at_run(facts, clean[PROD]).basis == "approved"
    assert jr_dba.at_run({**facts, "decided_by_slack_id": CAPPED}, clean[PROD]).basis == "power"


def test_the_role_list_shows_the_level_and_the_grant(clean, monkeypatch):
    from queryhub.web import routes_admin as ra
    monkeypatch.setattr(ra.admin, "require_admin", lambda c, need: SUPER)

    def mine():
        return next(r for r in ra.admin_roles(claims={"sub": SUPER})["roles"]
                    if r["subject"] == JR and r["role"] == "admin")
    assert (mine()["level"], mine()["powerUntil"]) == ("jr_dba", None)
    _give()
    assert mine()["powerUntil"] == jr_dba.power(JR)["ends_at"]
