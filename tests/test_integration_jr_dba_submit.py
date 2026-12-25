"""What a Jr DBA's submit does, against a real database.

validate_submission and create_request run as they are, with
`preflight=False`, so nothing connects to the made-up targets.
"""
import os

import pytest

from queryhub import admins, auto_approve, core_submit, db, executor, jr_dba, targets
# The fixture and the people of the rules test.
from test_integration_jr_dba_rules import (  # noqa: F401
    CAPPED, CLOSED, FREE, JR, PROD, SUPER, world)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.environ.get("QH_RUN_INTEGRATION"),
                       reason="set QH_RUN_INTEGRATION=1 (with a reachable control DB) to run"),
]

WRITE = "UPDATE it_jr_t SET a = 1 WHERE a = 2"
READ = "SELECT 1 AS it_jr_probe"


@pytest.fixture
def ready(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(targets, "configured_tiers",
                        lambda ids: {i: {"ro", "rw", "ddl"} for i in ids})
    yield world
    with db.transaction() as cur:
        cur.execute("SET LOCAL app.auth_dm_suppress = 'on'")
        cur.execute("SELECT id FROM target_servers WHERE alias IN (%s, %s, %s)",
                    (FREE, PROD, CLOSED))
        tids = [r["id"] for r in cur.fetchall()]
        cur.execute("DELETE FROM auto_approve_grants WHERE slack_user_id = %s", (JR,))
        cur.execute("DELETE FROM access_grant WHERE principal_id IN "
                    "(SELECT principal_id FROM principal_identity WHERE external_id = %s)",
                    (JR,))
        cur.execute("DELETE FROM requests WHERE target_server_id = ANY(%s)", (tids,))


def _prep(target, sql, who=JR, **over):
    kw = dict(target_server_id=target.id, database_name=None, query=sql,
              justification="a written reason", origin="web", preflight=False,
              confirmed=True)
    kw.update(over)
    return core_submit.validate_submission(who, "IT Jr One", **kw)


def _send(target, sql, **over):
    prep = _prep(target, sql, **over)
    assert isinstance(prep, core_submit.Prepared), prep
    row = core_submit.create_request(prep).row
    return db.fetch_one("SELECT status, jr_basis, required_tier, unmasked, "
                        " decided_by_name FROM requests WHERE id = %s", (row["id"],))


@pytest.mark.parametrize("sql, tier", [
    (READ, "ro"), (WRITE, "rw"), ("CREATE TABLE it_jr_x (a int)", "ddl"),
    ("DO $$ BEGIN PERFORM 1; END $$", "ddl")])
def test_a_free_server_runs_everything_at_once(ready, sql, tier):
    got = _send(ready[FREE], sql, justification=None)
    assert (got["status"], got["jr_basis"], got["required_tier"]) == ("approved", "test", tier)


def test_production_runs_a_read_at_once_and_a_write_waits(ready):
    read = _send(ready[PROD], READ)
    assert (read["status"], read["jr_basis"]) == ("approved", None)
    write = _send(ready[PROD], WRITE)
    assert (write["status"], write["jr_basis"]) == ("pending", None)


def test_no_waiver_approves_a_production_write(ready):
    db.execute("INSERT INTO auto_approve_grants (slack_user_id, max_tier, granted_by, "
               " reason, expires_at) VALUES (%s, 'ddl', 'it', 'it', NOW() + interval '1 day')",
               (JR,))
    # The mirror of the old tables disables a person with no `requesters` row.
    db.execute("UPDATE principal SET enabled = TRUE WHERE display_name = 'IT Jr One'")
    assert auto_approve.active_grants(JR), "the waiver does not reach the person"
    assert _send(ready[PROD], WRITE)["status"] == "pending"


def test_a_procedural_block_reaches_an_approver_in_production(ready):
    got = _send(ready[PROD], "DO $$ BEGIN PERFORM 1; END $$")
    assert (got["status"], got["required_tier"]) == ("pending", "ddl")


def test_a_repeated_unmasked_read_is_not_approved_by_the_cache(ready, monkeypatch):
    monkeypatch.setattr(auto_approve, "fingerprint_cache_hit",
                        lambda *a, **k: {"id": 1, "layer": "exact"})
    assert _send(ready[PROD], READ, unmasked=True, own_session=True)["status"] == "pending"


def test_who_may_ask_for_an_unmasked_result(ready):
    assert _prep(ready[PROD], READ, unmasked=True).reason == "unmasked_own_session"
    # SSO is not asked: a password session of the person can ask too.
    assert isinstance(_prep(ready[PROD], READ, unmasked=True, own_session=True),
                      core_submit.Prepared)
    assert _prep(ready[PROD], READ, unmasked=True, own_session=True,
                 justification=" ").field == "justification"
    # An admin with a DDL ceiling may ask too (capped_admin.py), with a reason.
    assert isinstance(_prep(ready[PROD], READ, who=CAPPED, unmasked=True,
                            own_session=True), core_submit.Prepared)
    assert _prep(ready[PROD], READ, who=CAPPED,
                 unmasked=True).reason == "unmasked_own_session"
    assert _prep(ready[FREE], READ, who=CAPPED, unmasked=True, own_session=True,
                 justification=" ").field == "justification"
    free = _send(ready[FREE], READ, unmasked=True, own_session=True, justification=None)
    assert (free["status"], free["unmasked"]) == ("approved", True)


@pytest.mark.parametrize("where", [FREE, PROD])
def test_a_shared_login_is_refused_at_submit(ready, where):
    got = _prep(ready[where], "ALTER ROLE it_ddl PASSWORD 'x'")
    assert got.reason == "shared_login" and got.message == jr_dba.LOGIN_MESSAGE


def test_other_people_do_not_get_the_wide_analysis(ready):
    got = _prep(ready[FREE], "DO $$ BEGIN PERFORM 1; END $$", who=CAPPED)
    assert isinstance(got, core_submit.Rejection)


def test_the_executor_reads_what_submit_stored(ready):
    row = core_submit.create_request(_prep(ready[FREE], WRITE)).row
    assert row["jr_basis"] == "test"
    facts = jr_dba.run_facts(row["id"])
    assert jr_dba.at_run(facts, ready[FREE]).basis == "test"
    assert jr_dba.at_run(facts, ready[PROD]) == jr_dba.NONE
    assert executor._jr_role_for(jr_dba.at_run(facts, ready[PROD]),
                                 ready[PROD].id, "ddl") is None
    assert admins.is_super_admin(SUPER)


def test_the_editor_hears_about_a_shared_login_before_the_submit(ready, monkeypatch):
    from queryhub.web import routes_queries
    monkeypatch.setattr(routes_queries.deps, "require_whitelisted", lambda c: None)
    got = routes_queries.classify_query(
        routes_queries.ClassifyIn(connectionId=FREE, databaseId="d",
                                  sql="ALTER ROLE it_ddl PASSWORD 'x'"),
        claims={"sub": JR, "provider": "local"})
    assert got["blocked"] and jr_dba.LOGIN_MESSAGE in got["blockers"]
    assert got["willAutoApprove"] is False and got["freeServer"] is True


@pytest.mark.parametrize("where, sql, status", [
    (PROD, READ, "approved"), (PROD, WRITE, "pending"),
    (FREE, WRITE, "approved"), (FREE, "CREATE TABLE it_cap_x (a int)", "pending"),
    (CLOSED, READ, None)])
def test_an_admin_with_a_ddl_ceiling(ready, where, sql, status):
    """capped_admin.py: a read runs at once, and a write only in test."""
    prep = _prep(ready[where], sql, who=CAPPED)
    if status is None:
        assert (isinstance(prep, core_submit.Rejection)
                or core_submit.create_request(prep).row["status"] == "pending")
        return
    row = core_submit.create_request(prep).row
    assert row["status"] == status
    assert row.get("jr_basis") is None


@pytest.mark.parametrize("where", [FREE, PROD])
def test_an_unmasked_ask_of_that_admin_waits_everywhere(ready, where, monkeypatch):
    monkeypatch.setattr(auto_approve, "fingerprint_cache_hit",
                        lambda *a, **k: {"id": 1, "layer": "exact"})
    row = core_submit.create_request(
        _prep(ready[where], READ, who=CAPPED, unmasked=True, own_session=True)).row
    assert (row["status"], row["unmasked"]) == ("pending", True)
    assert not admins.can_approve(CAPPED, row)
    assert admins.can_approve(SUPER, row)
