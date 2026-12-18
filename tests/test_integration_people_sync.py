"""The People sync's SQL, run against a real database (migration 225).

test_people_sync.py pins the plan on plain data. What it cannot show is that
the writes mean what the plan assumes: the partial unique index on
`team_member`, the new `source` value, the adoption that changes nothing but
the source, the hold that finds the same list again, and the lead-approver row
that follows a lead flag.

Every row is keyed to names and ids that no real team, target or person has,
and only those rows are removed. The snapshot test runs inside a transaction
that is rolled back. The audit log is append-only, so its rows stay behind.
"""
import os

import psycopg
import pytest

from queryhub import db
from queryhub import people_sync as ps

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.environ.get("QH_RUN_INTEGRATION"),
                       reason="set QH_RUN_INTEGRATION=1 (with a reachable control DB) to run"),
]

ALIAS = "it-people-target"
TEAM = "it-people-pod"
POD = "IT People Pod"
PEOPLE = {"lead": ("IT People Lead", "U0PPLLEAD", "it.lead@people.test"),
          "new": ("IT People New", "U0PPLNEW", "it.new@people.test"),
          "kept": ("IT People Kept", "U0PPLKEPT", "it.kept@people.test"),
          "left": ("IT People Left", "U0PPLLEFT", "it.left@people.test")}
SUPER = "U0PPLSUPER"


def _wipe():
    t = [r["id"] for r in db.fetch_all(
        "SELECT id FROM target_servers WHERE alias = %s", (ALIAS,))]
    tm = [r["id"] for r in db.fetch_all("SELECT id FROM team WHERE name = %s", (TEAM,))]
    p = [r["id"] for r in db.fetch_all(
        "SELECT id FROM principal WHERE display_name = ANY(%s)",
        ([v[0] for v in PEOPLE.values()],))]
    db.execute("DELETE FROM people_sync_hold WHERE key && "
               "  (SELECT array_agg(t || ':' || p) FROM unnest(%s::bigint[]) t, "
               "          unnest(%s::bigint[]) p)", (tm, p))
    db.execute("DELETE FROM role_assignment WHERE principal_id = ANY(%s) "
               "   OR scope_target_id = ANY(%s)", (p, t))
    db.execute("DELETE FROM target_team WHERE target_id = ANY(%s) OR team_id = ANY(%s)",
               (t, tm))
    # Ownership gives the team an RO grant (migration 236). Its revoked row
    # still points at the team and the target, so remove it too.
    db.execute("DELETE FROM access_grant WHERE owner_derived "
               "  AND (target_id = ANY(%s) OR team_id = ANY(%s))", (t, tm))
    db.execute("DELETE FROM team_member WHERE team_id = ANY(%s) OR principal_id = ANY(%s)",
               (tm, p))
    db.execute("DELETE FROM web_sessions WHERE slack_user_id = ANY(%s)",
               ([v[1] for v in PEOPLE.values()],))
    db.execute("DELETE FROM principal_identity WHERE principal_id = ANY(%s)", (p,))
    db.execute("DELETE FROM principal WHERE id = ANY(%s)", (p,))
    db.execute("DELETE FROM team WHERE id = ANY(%s)", (tm,))
    db.execute("DELETE FROM target_servers WHERE id = ANY(%s)", (t,))


@pytest.fixture
def world(monkeypatch):
    """One pod team that owns one target. Its rows: the lead as a manual non-lead
    member, a kept manual member People does not list, and a People member that
    People dropped. A fourth person is in People and not in the team yet."""
    _wipe()
    monkeypatch.setattr(ps.admins, "is_super_admin", lambda uid: uid == SUPER)
    with db.transaction() as cur:
        cur.execute("INSERT INTO target_servers (alias, host, default_database, engine, enabled) "
                    "VALUES (%s,'hp.example.internal','d','athena',true) RETURNING id", (ALIAS,))
        target = cur.fetchone()["id"]
        cur.execute("INSERT INTO team (name, display_name, source, external_id) "
                    "VALUES (%s,%s,'pod-sync',%s) RETURNING id", (TEAM, POD, TEAM))
        team = cur.fetchone()["id"]
        cur.execute("INSERT INTO target_team (target_id, team_id) VALUES (%s,%s)",
                    (target, team))
        p = {}
        for key, (name, sid, email) in PEOPLE.items():
            cur.execute("INSERT INTO principal (kind, display_name, email, enabled) "
                        "VALUES ('person', %s, %s, true) RETURNING id", (name, email))
            p[key] = cur.fetchone()["id"]
            cur.execute("INSERT INTO principal_identity (principal_id, provider, external_id) "
                        "VALUES (%s, 'slack', %s)", (p[key], sid))
        cur.execute("INSERT INTO team_member (team_id, principal_id, is_lead, source) VALUES "
                    "(%s,%s,false,'manual'),(%s,%s,false,'manual'),(%s,%s,false,'people')",
                    (team, p["lead"], team, p["kept"], team, p["left"]))
    yield {"target": target, "team": team, "p": p}
    _wipe()


def _pull(lead_role="pod_lead"):
    return [ps.parse_pod({"id": "it-pod-1", "name": POD}, [
        {"work_email": PEOPLE["lead"][2], "full_name": PEOPLE["lead"][0], "pod_role": lead_role},
        {"work_email": PEOPLE["new"][2], "full_name": PEOPLE["new"][0], "pod_role": "pod_member"},
    ])]


def _members(team):
    return {r["principal_id"]: (r["is_lead"], r["source"]) for r in db.fetch_all(
        "SELECT principal_id, is_lead, source FROM team_member "
        " WHERE team_id = %s AND NOT is_deleted", (team,))}


def _approver(pid, target):
    return db.fetch_all(
        "SELECT id FROM role_assignment WHERE role = 'approver' AND principal_id = %s "
        "   AND scope_target_id = %s AND revoked_at IS NULL AND NOT is_deleted",
        (pid, target))


def _plan(pods):
    with db.transaction() as cur:
        state = ps.load_state(cur)
    # Only this test's team: a shared database holds other pod teams too.
    state.teams = [t for t in state.teams if t["name"] == TEAM]
    return ps.plan(pods, state)


def test_the_source_check_takes_people_and_nothing_else(world):
    with pytest.raises(psycopg.errors.CheckViolation):
        with db.transaction() as cur:
            cur.execute("UPDATE team_member SET source = 'bogus' WHERE team_id = %s",
                        (world["team"],))


def test_a_run_adds_adopts_sets_the_lead_and_holds_the_rest(world):
    p, team, target = world["p"], world["team"], world["target"]
    plan = _plan(_pull())
    with db.transaction() as cur:
        result = ps.apply(cur, plan)

    assert _members(team) == {p["lead"]: (True, "people"), p["new"]: (False, "people"),
                              p["kept"]: (False, "manual"), p["left"]: (False, "people")}
    assert len(_approver(p["lead"], target)) == 1
    assert "IT People Lead" in result["approvers"]["added"]
    assert [r["principal_id"] for r in plan.removals] == [p["left"]]

    # The removal waits: the same list twice is one hold and one card.
    hid, new = ps.hold(plan.removals)
    again, new_again = ps.hold(plan.removals)
    assert new and not new_again and again == hid

    with pytest.raises(ps.HoldDecisionRefused):
        ps.decide(hid, approve=True, actor_id="U0NOTSUPER", actor_name="x")
    row = ps.decide(hid, approve=True, actor_id=SUPER, actor_name="Sam")
    assert row["applied_count"] == 1
    assert p["left"] not in _members(team)
    assert p["kept"] in _members(team)
    with pytest.raises(ps.HoldDecisionRefused, match="Already approved"):
        ps.decide(hid, approve=False, actor_id=SUPER, actor_name="Sam")

    # A second run with nothing new changes nothing.
    assert _plan(_pull()).changes == 0


def test_a_lead_who_loses_the_flag_stops_approving(world):
    p, target = world["p"], world["target"]
    with db.transaction() as cur:
        ps.apply(cur, _plan(_pull()))
    assert _approver(p["lead"], target)
    with db.transaction() as cur:
        result = ps.apply(cur, _plan(_pull(lead_role="pod_member")))
    assert not _approver(p["lead"], target)
    assert "IT People Lead" in result["approvers"]["revoked"]


def test_a_removed_lead_stops_approving_when_the_removal_is_approved(world):
    p, team, target = world["p"], world["team"], world["target"]
    with db.transaction() as cur:
        ps.apply(cur, _plan(_pull()))
    pods = [ps.parse_pod({"id": "it-pod-1", "name": POD}, [
        {"work_email": PEOPLE["new"][2], "full_name": PEOPLE["new"][0],
         "pod_role": "pod_lead"}])]
    plan = _plan(pods)
    with db.transaction() as cur:
        ps.apply(cur, plan)
    assert _approver(p["lead"], target)                  # still waits for a yes
    hid, _ = ps.hold(plan.removals)
    ps.decide(hid, approve=True, actor_id=SUPER, actor_name="Sam")
    assert not _approver(p["lead"], target)
    assert _approver(p["new"], target)
    assert _members(team)[p["new"]] == (True, "people")


def test_a_rejected_list_is_not_asked_again(world):
    plan = _plan(_pull())
    hid, _ = ps.hold(plan.removals)
    ps.decide(hid, approve=False, actor_id=SUPER, actor_name="Sam")
    assert ps.hold(plan.removals) == (hid, False)
    assert world["p"]["left"] in _members(world["team"])


def test_disable_stops_sign_in_and_keeps_the_memberships(world):
    p = world["p"]
    sid = PEOPLE["left"][1]
    leaver = {"id": p["left"], "slack_id": sid, "display_name": PEOPLE["left"][0]}
    with db.transaction() as cur:
        cur.execute("SET LOCAL app.auth_dm_suppress = 'on'")
        ps.disable(cur, [leaver])
    row = db.fetch_one("SELECT enabled FROM principal WHERE id = %s", (p["left"],))
    assert row["enabled"] is False
    assert p["left"] in _members(world["team"])
    assert db.fetch_one(
        "SELECT 1 AS ok FROM audit_log WHERE action = %s AND details->>'slack_id' = %s",
        (ps.ACTION_DISABLED, sid))


def test_the_snapshot_is_replaced_and_keeps_the_other_sources_fields():
    pods = [ps.parse_pod({"id": "it-pod-1", "name": POD}, [
        {"work_email": "a@people.test", "full_name": "A", "pod_role": "pod_lead"},
        {"work_email": "b@people.test", "full_name": "B", "pod_role": None}])]
    with db.connection() as conn:
        cur = conn.cursor()
        try:
            cur.execute("DELETE FROM pod_detail")
            cur.execute("DELETE FROM pod")
            cur.execute("INSERT INTO pod (slug, name, org, lead_name) "
                        "VALUES ('it-slug', %s, 'it-org', 'Old')", (POD,))
            cur.execute("INSERT INTO pod_detail (pod_name, person_name, email, lead_status) "
                        "VALUES (%s, 'B', 'b@people.test', 'yes')", (POD,))
            out = ps.refresh_snapshot(cur, pods)
            cur.execute("SELECT slug, org, member_count, lead_name FROM pod")
            assert cur.fetchall() == [{"slug": "it-slug", "org": "it-org",
                                       "member_count": 2, "lead_name": "A"}]
            cur.execute("SELECT email, lead_status FROM pod_detail ORDER BY email")
            assert [tuple(r.values()) for r in cur.fetchall()] == [
                ("a@people.test", "yes"), ("b@people.test", "yes")]
            assert out == {"pods_before": 1, "pods_after": 1, "people_after": 2}
        finally:
            conn.rollback()
