"""The People directory sync (`people_sync.py`, `scripts/sync_people_teams.py`).

The plan is pure, so most of the rules are pinned here on plain data: what is
added at once, what waits for a super-admin, and what is never touched. The SQL
of the hold and the decision runs in test_integration_people_sync.py.
"""
import json
from pathlib import Path

import pytest

from queryhub import people_sync as ps
from queryhub.slack_app import people_sync_card as card

ROOT = Path(__file__).resolve().parent.parent
SRC = (ROOT / "src" / "queryhub" / "people_sync.py").read_text(encoding="utf-8")


def member(email, name=None, role="pod_member"):
    return {"work_email": email, "full_name": name or email.split("@")[0],
            "pod_role": role}


def pod(pid, name, *members):
    return ps.parse_pod({"id": pid, "name": name}, members)


def person(pid, email, enabled=True, name=None):
    return {"id": pid, "email": email, "display_name": name or email.split("@")[0],
            "enabled": enabled, "slack_id": f"U{pid:08d}"}


def state(teams=(), members=None, people=(), ambiguous=(), codes=None):
    teams = [dict(t) for t in teams]
    for t in teams:
        t.setdefault("attributes", {})
    by_email = {p["email"]: p for p in people}
    mem = {t["id"]: {} for t in teams}
    for (tid, pid), (lead, source) in (members or {}).items():
        mem[tid][pid] = {"team_id": tid, "principal_id": pid, "is_lead": lead,
                         "source": source}
    return ps.State(teams, mem, by_email, set(ambiguous),
                    set(codes if codes is not None else (t["name"] for t in teams)))


TEAM_A = {"id": 10, "name": "a", "display_name": "Pod A"}
TEAM_B = {"id": 20, "name": "b", "display_name": "Pod B"}
ADA = person(1, "ada@x.test")
BOB = person(2, "bob@x.test")


# --- the pull ----------------------------------------------------------------


def test_a_role_maps_to_a_lead_flag_and_a_missing_role_to_none():
    p = pod("p1", "Pod A", member("ada@x.test", role="pod_lead"),
            member("bob@x.test"), member("cy@x.test", role=None))
    leads = {m.email: m.lead for m in p.members}
    assert leads == {"ada@x.test": True, "bob@x.test": False, "cy@x.test": None}


def test_an_address_is_compared_in_lower_case_and_trimmed():
    p = pod("p1", "Pod A", member("  Ada@X.Test "))
    assert p.members[0].email == "ada@x.test"


def test_a_saved_pull_reads_in_the_shape_the_fetch_writes(tmp_path):
    raw = {"p1": {"pod": {"id": "p1", "name": "Pod A", "member_count": 1},
                  "detail": {}, "members": [member("ada@x.test", "Ada", "pod_lead")]}}
    (tmp_path / "people_pod_details.json").write_text(json.dumps(raw), encoding="utf-8")
    pods = ps.load_json(tmp_path)
    assert [(p.id, p.name, p.members[0].lead) for p in pods] == [("p1", "Pod A", True)]


def test_the_fetch_follows_every_page(monkeypatch):
    pages = {
        ("/api/people_api/idp/pods", 0): {"items": [{"id": "p1", "name": "Pod A"}], "total": 2},
        ("/api/people_api/idp/pods", 1): {"items": [{"id": "p2", "name": "Pod B"}], "total": 2},
        ("/api/people_api/idp/pods/p1", 0): {"pod": {"id": "p1", "name": "Pod A"},
                                             "items": [member("ada@x.test")], "total": 1},
        ("/api/people_api/idp/pods/p2", 0): {"pod": {"id": "p2", "name": "Pod B"},
                                             "items": [], "total": 0},
    }
    calls = []

    def fake_get(base, key, path, params, timeout):
        calls.append((path, params["offset"]))
        return {"data": pages[(path, params["offset"])]}

    monkeypatch.setattr(ps, "_get", fake_get)
    pods = ps.fetch("https://people.test", "k")
    assert [p.name for p in pods] == ["Pod A", "Pod B"]
    assert ("/api/people_api/idp/pods", 1) in calls


def test_the_fetch_needs_the_url_and_the_key():
    with pytest.raises(ValueError):
        ps.fetch("", "k")


@pytest.mark.parametrize("pods, last, words", [
    ([], 0, "no pods"),
    ([pod("p1", "Pod A")], 0, "no members"),
    ([pod("p1", "Pod A", member("ada@x.test"))], 10, "Less than half"),
])
def test_a_thin_pull_is_refused(pods, last, words):
    problems = ps.check_pull(pods, last)
    assert problems and words in problems[0]


def test_a_normal_pull_passes():
    assert ps.check_pull([pod("p1", "Pod A", member("a@x.test"), member("b@x.test"))], 4) == []


# --- the plan: what applies at once ------------------------------------------


def test_a_new_member_is_added_with_the_lead_flag_from_people():
    p = ps.plan([pod("p1", "Pod A", member("ada@x.test", role="pod_lead"))],
                state([TEAM_A], people=[ADA]))
    assert [(a["team"], a["principal_id"], a["is_lead"]) for a in p.adds] == [(10, 1, True)]
    assert not p.removals


def test_a_manual_row_that_people_confirms_is_adopted_not_added():
    p = ps.plan([pod("p1", "Pod A", member("ada@x.test"))],
                state([TEAM_A], {(10, 1): (False, "manual")}, [ADA]))
    assert not p.adds
    assert [(r["team_id"], r["principal_id"]) for r in p.adopt] == [(10, 1)]


def test_a_lead_change_follows_people():
    p = ps.plan([pod("p1", "Pod A", member("ada@x.test", role="pod_lead"),
                     member("bob@x.test"))],
                state([TEAM_A], {(10, 1): (False, "people"), (10, 2): (True, "people")},
                      [ADA, BOB]))
    assert sorted((r["principal_id"], r["is_lead"]) for r in p.leads) == [(1, True), (2, False)]


def test_a_missing_role_never_clears_a_lead_flag():
    p = ps.plan([pod("p1", "Pod A", member("ada@x.test", role=None))],
                state([TEAM_A], {(10, 1): (True, "people")}, [ADA]))
    assert not p.leads


def test_a_pod_with_members_here_and_no_team_gets_one():
    p = ps.plan([pod("p9", "QA - CUS", member("ada@x.test"))], state([], people=[ADA]))
    assert p.new_teams == [{"code": "qa---cus", "display_name": "QA - CUS", "pod_id": "p9"}]
    assert [(a["team"], a["principal_id"]) for a in p.adds] == [("qa---cus", 1)]


def test_a_pod_with_nobody_here_gets_no_team():
    p = ps.plan([pod("p9", "QA - CUS", member("zed@x.test"))], state([], people=[ADA]))
    assert not p.new_teams and not p.adds
    assert p.unresolved[0]["why"] == "no QueryHub account"


def test_a_taken_team_code_is_reported_and_skipped():
    p = ps.plan([pod("p9", "QA - CUS", member("ada@x.test"))],
                state([], people=[ADA], codes={"qa---cus"}))
    assert not p.new_teams and not p.adds
    assert "taken" in p.notes[0]


def test_a_team_follows_its_pod_through_a_rename():
    team = {**TEAM_A, "attributes": {"people_pod_id": "p1"}}
    p = ps.plan([pod("p1", "Pod A2", member("ada@x.test"))],
                state([team], {(10, 1): (False, "people")}, [ADA]))
    assert p.renames == [{"team_id": 10, "old": "Pod A", "new": "Pod A2"}]
    assert not p.adds and not p.removals and not p.pod_ids


def test_a_team_matched_by_name_records_the_pod_id():
    p = ps.plan([pod("p1", "Pod A")], state([TEAM_A]))
    assert p.pod_ids == [{"team_id": 10, "pod_id": "p1"}]


def test_a_shared_address_is_not_guessed():
    p = ps.plan([pod("p1", "Pod A", member("ada@x.test"))],
                state([TEAM_A], ambiguous={"ada@x.test"}))
    assert not p.adds
    assert p.unresolved[0]["why"] == "two accounts share this address"


# --- the plan: what waits, and what is never touched -------------------------


def test_a_people_row_that_people_drops_waits_for_approval():
    p = ps.plan([pod("p1", "Pod A")],
                state([TEAM_A], {(10, 1): (True, "people")}, [ADA]))
    assert [(r["team_id"], r["principal_id"], r["was_lead"]) for r in p.removals] \
        == [(10, 1, True)]


def test_a_move_adds_the_new_pod_now_and_holds_the_old_one():
    p = ps.plan([pod("p1", "Pod A"), pod("p2", "Pod B", member("ada@x.test"))],
                state([TEAM_A, TEAM_B], {(10, 1): (False, "people")}, [ADA]))
    assert [(a["team"], a["principal_id"]) for a in p.adds] == [(20, 1)]
    assert p.removals[0]["move_to"] == ["Pod B"]


def test_a_manual_row_that_people_does_not_list_stays():
    """The people kept in an old team on purpose. Nothing is planned for them."""
    p = ps.plan([pod("p1", "Pod A")],
                state([TEAM_A], {(10, 1): (False, "manual")}, [ADA]))
    assert not p.removals and not p.adopt and not p.leads


def test_an_sso_row_is_never_touched():
    p = ps.plan([pod("p1", "Pod A", member("ada@x.test", role="pod_lead"))],
                state([TEAM_A], {(10, 1): (False, "idp")}, [ADA]))
    assert not p.adds and not p.adopt and not p.leads and not p.removals


def test_a_disabled_person_keeps_the_membership():
    gone = person(1, "ada@x.test", enabled=False)
    p = ps.plan([pod("p1", "Pod A")],
                state([TEAM_A], {(10, 1): (False, "people")}, [gone]))
    assert not p.removals
    assert "disabled" in p.notes[0]


def test_a_team_whose_pod_is_gone_holds_its_people_rows():
    p = ps.plan([], state([TEAM_A], {(10, 1): (False, "people"), (10, 2): (False, "manual")},
                          [ADA, BOB]))
    assert [(r["team_id"], r["principal_id"]) for r in p.removals] == [(10, 1)]
    assert "no pod in People" in p.notes[0]


def test_the_module_never_writes_a_grant_or_creates_a_person():
    lowered = SRC.lower()
    for table in ("access_grant", "user_target_grants", "team_target_grants"):
        assert f"insert into {table}" not in lowered
    assert "insert into principal " not in lowered
    assert "insert into requesters" not in lowered


def test_a_removal_touches_only_people_rows():
    remove = SRC[SRC.index("def _remove("):SRC.index("# Slack")]
    assert "source = %s" in remove and "NOT is_deleted" in remove


# --- leavers -----------------------------------------------------------------


class FakeSlack:
    def __init__(self, answers):
        self.answers = answers

    def users_info(self, user):
        a = self.answers[user]
        if isinstance(a, Exception):
            raise a
        return {"user": a}


def test_only_a_deleted_account_counts_as_a_leaver():
    slack = FakeSlack({"U1": {"deleted": True}, "U2": {"deleted": False},
                       "U3": RuntimeError("timeout")})
    people = [{"slack_id": u, "id": i, "display_name": u}
              for i, u in enumerate(["U1", "U2", "U3"])]
    deleted, unknown = ps.find_leavers(people, slack)
    assert [d["slack_id"] for d in deleted] == ["U1"]
    assert [u["slack_id"] for u in unknown] == ["U3"]


def test_a_not_found_answer_is_not_proof(monkeypatch):
    class NotFound(Exception):
        response = {"error": "user_not_found"}

    assert ps.slack_state(FakeSlack({"U1": NotFound()}), "U1") == "unknown"


@pytest.mark.parametrize("value, want", [("3", 3), ("0", 0), ("-1", 3), ("x", 3)])
def test_the_disable_limit_falls_back_on_a_bad_value(monkeypatch, value, want):
    def fake_get_int(key, default):
        return int(value)
    monkeypatch.setattr(ps.cfg, "get_int", fake_get_int)
    assert ps.max_disable() == want


def test_disable_keeps_grants_and_ends_sessions():
    body = SRC[SRC.index("def disable("):SRC.index("# Removals wait")]
    assert "revoke_user_in" in body
    assert "requesters SET enabled = FALSE" in body
    for word in ("access_grant", "role_assignment", "team_member"):
        assert word not in body


# --- the card ----------------------------------------------------------------


HOLD = {"id": 7, "removals": [
    {"team_id": 10, "team": "Pod A", "principal_id": 1, "person": "Ada",
     "slack_id": "U1", "was_lead": True, "move_to": ["Pod B"]},
    {"team_id": 10, "team": "Pod A", "principal_id": 2, "person": "Bob",
     "slack_id": None, "was_lead": False, "move_to": []},
]}


def test_the_card_carries_the_hold_id_on_both_buttons():
    actions = [b for b in card.blocks(HOLD) if b["type"] == "actions"][0]
    assert {e["action_id"] for e in actions["elements"]} == {card.ACTION_APPROVE,
                                                             card.ACTION_REJECT}
    assert {e["value"] for e in actions["elements"]} == {"7"}


def test_the_card_names_each_person_and_the_new_pod():
    text = card.blocks(HOLD)[1]["text"]["text"]
    assert "<@U1> (lead): Pod A → Pod B" in text
    assert "Bob: leaves Pod A" in text


def test_the_decided_text_says_how_many_went():
    assert "removed 2 of 2" in card.decided_text({**HOLD, "applied_count": 2},
                                                approved=True, actor_id="U9")
    partial = card.decided_text({**HOLD, "applied_count": 1}, approved=True, actor_id="U9")
    assert "changed already" in partial
    assert "Rejected" in card.decided_text(HOLD, approved=False, actor_id="U9")


def test_a_long_list_is_cut():
    many = {"id": 1, "removals": [dict(HOLD["removals"][1], principal_id=i)
                                  for i in range(30)]}
    assert "and 10 more" in card.blocks(many)[1]["text"]["text"]


def test_the_handlers_are_registered():
    handlers = (ROOT / "src" / "queryhub" / "slack_app" / "handlers.py").read_text()
    assert "app.action(people_sync_card.ACTION_APPROVE)(handle_people_sync_approve)" in handlers
    assert "app.action(people_sync_card.ACTION_REJECT)(handle_people_sync_reject)" in handlers


def test_team_code_matches_the_pod_sync_import():
    assert ps.team_code("EXC 4 - EXP") == "exc-4---exp"
    assert ps.team_code("DATA 2") == "data-2"
