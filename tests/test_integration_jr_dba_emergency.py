"""The claim-time check of an emergency session, against a real database."""
import os

import pytest

from queryhub import db, emergency
from test_integration_jr_dba_rules import JR, JR2, world  # noqa: F401

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.environ.get("QH_RUN_INTEGRATION"),
                       reason="set QH_RUN_INTEGRATION=1 (with a reachable control DB) to run"),
]


def _switch(value):
    db.execute("UPDATE bot_config SET value = %s WHERE key = %s", (value, emergency.SWITCH))


@pytest.fixture
def session(world):  # noqa: F811
    _switch("on")
    with db.transaction() as cur:
        cur.execute("INSERT INTO emergency_session (principal_id, reason, ends_at) "
                    "VALUES (%s, 'integration test of the claim', NOW() + interval '1 hour') "
                    "RETURNING id", (JR,))
        sid = cur.fetchone()["id"]
    yield sid
    _switch("off")
    with db.transaction() as cur:
        cur.execute("DELETE FROM jr_event_outbox WHERE session_id = %s", (sid,))
        cur.execute("DELETE FROM emergency_session WHERE id = %s", (sid,))


def _held(sid, who=JR):
    with db.transaction() as cur:
        return emergency.hold(cur, sid, who) is not None


def test_only_the_open_session_of_the_same_person_gives_power(session):
    assert _held(session)
    assert not _held(session, JR2)
    assert not _held(session + 1000000)


def test_the_switch_ends_the_power_at_once(session):
    _switch("off")
    assert not _held(session)


def test_the_end_of_the_hour_ends_the_power(session):
    db.execute("UPDATE emergency_session SET opened_at = NOW() - interval '61 minutes', "
               " ends_at = NOW() - interval '1 minute' WHERE id = %s", (session,))
    assert not _held(session)


def test_a_closed_session_gives_no_power(session):
    db.execute("UPDATE emergency_session SET closed_at = NOW(), close_reason = 'person' "
               " WHERE id = %s", (session,))
    assert not _held(session)


def test_a_close_waits_for_a_claim_that_holds_the_session(session):
    import psycopg
    with db.transaction() as cur:
        assert emergency.hold(cur, session, JR)
        with pytest.raises(psycopg.errors.LockNotAvailable), db.transaction() as other:
            other.execute("SET LOCAL lock_timeout = '200ms'")
            other.execute("UPDATE emergency_session SET closed_at = NOW(), "
                          " close_reason = 'person' WHERE id = %s", (session,))


def test_a_notice_is_part_of_the_transaction(session):
    with pytest.raises(RuntimeError), db.transaction() as cur:
        emergency.note(cur, "run_started", JR, session_id=session)
        raise RuntimeError
    count = "SELECT count(*) AS n FROM jr_event_outbox WHERE session_id = %s"
    assert db.fetch_one(count, (session,))["n"] == 0
    with db.transaction() as cur:
        emergency.note(cur, "run_started", JR, session_id=session, payload={"tier": "rw"})
    assert db.fetch_one(count, (session,))["n"] == 1
