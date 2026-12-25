"""Who holds the Jr DBA level and where it works, against a real database.

tests/test_jr_dba.py holds the rules. Here the real SQL answers: the role
row, the flag on the target, and the approval check from end to end.
"""
import os

import pytest

from queryhub import access, admins, auto_approve, db, jr_dba, targets

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.environ.get("QH_RUN_INTEGRATION"),
                       reason="set QH_RUN_INTEGRATION=1 (with a reachable control DB) to run"),
]

PEOPLE = {  # slack id -> (name, max_tier, level)
    "U0ITJRR001": ("IT Jr One", "ddl", "jr_dba"),
    "U0ITJRR002": ("IT Jr Two", "ddl", "jr_dba"),
    "U0ITJRR003": ("IT Jr Super", None, None),
    "U0ITJRR004": ("IT Jr Capped", "ddl", None),
}
JR, JR2, SUPER, CAPPED = PEOPLE
FREE, PROD, CLOSED = "it-jr-free", "it-jr-prod", "it-jr-closed"


def _wipe():
    with db.transaction() as cur:
        cur.execute("SET LOCAL app.auth_dm_suppress = 'on'")
        cur.execute("SELECT id FROM principal WHERE display_name = ANY(%s)",
                    ([p[0] for p in PEOPLE.values()],))
        pids = [r["id"] for r in cur.fetchall()]
        for table, col in (("role_assignment", "principal_id"),
                           ("principal_identity", "principal_id"), ("principal", "id")):
            cur.execute(f"DELETE FROM {table} WHERE {col} = ANY(%s)", (pids,))
        cur.execute("DELETE FROM target_servers WHERE alias = ANY(%s)",
                    ([FREE, PROD, CLOSED],))


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setattr(admins, "_v2", lambda: True)
    _wipe()
    with db.transaction() as cur:
        cur.execute("SET LOCAL app.auth_dm_suppress = 'on'")
        for alias, free, closed in ((FREE, True, False), (PROD, False, False),
                                    (CLOSED, False, True)):
            cur.execute(
                "INSERT INTO target_servers (alias, host, default_database, username, "
                " password_encrypted, username_ddl, engine, enabled, free_for_jr, "
                " super_admin_only) VALUES (%s, 'jr.example.internal', 'd', 'it_ro', "
                " 'unused', 'it_ddl', 'postgres', true, %s, %s)", (alias, free, closed))
        for sid, (name, tier, level) in PEOPLE.items():
            cur.execute("INSERT INTO principal (kind, display_name, enabled) "
                        "VALUES ('person', %s, true) RETURNING id", (name,))
            pid = cur.fetchone()["id"]
            cur.execute("INSERT INTO principal_identity (principal_id, provider, external_id) "
                        "VALUES (%s, 'slack', %s)", (pid, sid))
            cur.execute("INSERT INTO role_assignment (principal_id, role, all_teams, "
                        " all_targets, max_tier, any_tier, level) "
                        "VALUES (%s, 'admin', TRUE, TRUE, %s, %s, %s)",
                        (pid, tier, tier is None, level))
    yield {a: targets.by_alias(a) for a in (FREE, PROD, CLOSED)}
    _wipe()


def test_the_role_row_decides_who_holds_the_level(world):
    assert [jr_dba.is_jr(p) for p in PEOPLE] == [True, True, False, False]
    assert jr_dba.is_jr(None) is False and jr_dba.is_jr("U0ITNOBODY") is False


def test_a_jr_is_an_admin_and_not_a_super_admin(world):
    assert access.is_admin(JR) and not access.is_super_admin(JR)


def test_a_revoked_role_and_a_disabled_person_lose_the_level(world):
    db.execute("UPDATE role_assignment SET revoked_at = NOW() WHERE principal_id = "
               "(SELECT id FROM principal WHERE display_name = 'IT Jr One')")
    db.execute("UPDATE principal SET enabled = FALSE WHERE display_name = 'IT Jr Two'")
    assert not jr_dba.is_jr(JR) and not jr_dba.is_jr(JR2)


def test_the_flag_decides_where_it_is_free(world):
    assert jr_dba.is_free(world[FREE])
    assert not jr_dba.is_free(world[PROD]) and not jr_dba.is_free(world[CLOSED])
    assert jr_dba.is_closed(world[CLOSED]) and not jr_dba.is_closed(world[PROD])


def test_the_fleet_view_gives_the_same_answers(world):
    seen = jr_dba.view(JR)
    for t in world.values():
        assert seen.is_free(t) == jr_dba.is_free(t)
        assert seen.is_closed(t) == jr_dba.is_closed(t)
        for tier in ("ro", "rw", "ddl"):
            assert (auto_approve.decision(JR, tier, t, "d", jr=seen)
                    == auto_approve.decision(JR, tier, t, "d"))
    assert jr_dba.view(CAPPED) is None and jr_dba.view(SUPER) is None


def test_the_control_plane_is_closed_even_with_the_flag(world, monkeypatch):
    from queryhub import grants
    monkeypatch.setattr(grants, "control_plane_target_ids", lambda: {world[FREE].id})
    assert not jr_dba.is_free(world[FREE])
    assert not jr_dba.view(JR).is_free(world[FREE])


def test_the_two_accounts_of_a_jr_cannot_approve_each_other(world):
    def ask(requester, tier):
        return {"id": 1, "requester_slack_id": requester, "required_tier": tier,
                "target_server_id": world[PROD].id, "database_name": "d", "origin": "web"}
    for tier in ("rw", "ddl"):
        assert not admins.can_approve(JR2, ask(JR, tier))
        assert not admins.can_approve(CAPPED, ask(JR, tier))
        assert admins.can_approve(SUPER, ask(JR, tier))
        assert not admins.can_approve(JR, ask(CAPPED, tier))
    assert admins.can_approve(JR, ask("U0ITSOMEBODY", "ro"))


def test_the_login_names_come_from_the_target(world):
    assert jr_dba.login_names(world[PROD].id) == {"it_ro", "it_ddl"}
