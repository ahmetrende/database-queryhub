"""Defects that a review of the two web apps found on 2026-12-25.

1. An approval of an access request granted on the stored connection, also when
   another admin had changed it after the card loaded.
2. A DBA scope with an end looked like a short grant from Slack, so the page
   offered no Remove.
3. The 51st saved query deleted the oldest one with no message.
4. A team name could find another team whose code is the same word.
5. A grant of a password account had an id that the routes refused.
6. A saved query lost the default schema of its tab.
7. The editor said "Run" for unmasked data that waits for a super-admin.
"""
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from queryhub import access_requests as ar
from queryhub import capped_admin, core_submit, favorites, jr_dba
from queryhub.web import mapping
from queryhub.web import routes_admin as ra
from queryhub.web import routes_data as rd

ADMIN = {"sub": "U0ADMINAAAA", "name": "Admin One"}


# ---- 1. the connection on the screen ----------------------------------------

@pytest.fixture
def pending(monkeypatch):
    """A pending request that names connection 9, and a transaction that records
    whether it committed."""
    seen = SimpleNamespace(granted=[], committed=None)

    class Conn:
        def execute(self, sql, params):
            return SimpleNamespace(fetchone=lambda: {"id": 28, "target_server_id": 9,
                                                     "status": params[0]})

    @contextmanager
    def txn():
        seen.committed = False
        yield Conn()
        seen.committed = True

    monkeypatch.setattr(ar.db, "transaction", txn)
    monkeypatch.setattr(ar.access_grant_default, "approval_end", lambda *a, **k: None)
    monkeypatch.setattr(ar, "_auto_grant",
                        lambda conn, row, *a, **k: seen.granted.append(row["target_server_id"]))
    monkeypatch.setattr(ar.idp_outbox, "enabled", lambda: False)
    return seen


def test_an_approval_of_another_connection_grants_nothing(pending):
    with pytest.raises(ar.MatchChanged):
        ar.decide(28, "approved", "U1", "one", None, seen_target_id=8)
    assert pending.granted == []
    assert pending.committed is False


@pytest.mark.parametrize("seen", [9, None])
def test_the_same_connection_or_an_old_client_is_approved(pending, seen):
    ar.decide(28, "approved", "U1", "one", None, seen_target_id=seen)
    assert pending.granted == [9]
    assert pending.committed is True


def test_a_reject_does_not_look_at_the_connection(pending):
    ar.decide(28, "rejected", "U1", "one", None, seen_target_id=8)
    assert pending.committed is True


def test_the_route_answers_409_with_its_own_code(monkeypatch):
    monkeypatch.setattr(ra.admin, "require_admin", lambda c, n, **k: c["sub"])
    monkeypatch.setattr(ra.admins, "is_super_admin", lambda uid: True)
    monkeypatch.setattr(ra.access_requests, "get", lambda rid: {"id": rid, "status": "pending"})
    asked = {}

    def decide(*a, **k):
        asked.update(k)
        raise ar.MatchChanged()
    monkeypatch.setattr(ra.access_requests, "decide", decide)
    with pytest.raises(HTTPException) as e:
        ra.admin_decide_endpoint(28, ra.EndpointDecisionIn(approve=True, targetId=8), ADMIN)
    assert e.value.status_code == 409
    assert e.value.detail["code"] == "match_changed"
    assert asked["seen_target_id"] == 8


# ---- 2. a scope with an end -------------------------------------------------

def test_only_a_stored_scope_is_editable(monkeypatch):
    monkeypatch.setattr(ra.admin, "require_admin", lambda c, n, **k: c["sub"])
    monkeypatch.setattr(ra.admins, "is_super_admin", lambda uid: True)
    monkeypatch.setattr(ra.admin, "admin_block", lambda uid: {})
    monkeypatch.setattr(ra.db, "fetch_all", lambda sql, *a: [{"slack_user_id": "U-SCOPE"}])
    monkeypatch.setattr(ra.admins, "list_active", lambda: [
        {"slack_user_id": "U-SCOPE", "name": "a", "source": "temp", "expires_at": None},
        {"slack_user_id": "U-SLACK", "name": "b", "source": "temp", "expires_at": None}])
    rows = ra.admin_scopes(ADMIN)["scopes"]
    assert {r["id"]: r["editable"] for r in rows} == {"U-SCOPE": True, "U-SLACK": False}


# ---- 3 and 6. saved queries -------------------------------------------------

@pytest.fixture
def table(monkeypatch):
    state = SimpleNamespace(count={"n": 0, "same": 0}, saved=[])
    monkeypatch.setattr(favorites.db, "fetch_one", lambda sql, p: state.count)
    monkeypatch.setattr(favorites.db, "insert_returning",
                        lambda sql, p: state.saved.append(p) or {"id": 1})
    return state


def _add(**kw):
    return favorites.add(principal_id="U1", query="select 1", target_server_id=None,
                         database_name=None, **kw)


def test_a_new_query_past_the_limit_is_refused_and_nothing_is_deleted(table):
    table.count = {"n": favorites.MAX_PER_USER, "same": 0}
    with pytest.raises(favorites.FavoritesFull, match="Delete one"):
        _add()
    assert table.saved == []


def test_a_repeat_save_at_the_limit_still_works(table):
    table.count = {"n": favorites.MAX_PER_USER, "same": 1}
    _add()
    assert len(table.saved) == 1


def test_the_route_says_that_the_list_is_full(monkeypatch):
    monkeypatch.setattr(rd.deps, "require_whitelisted", lambda c: None)
    monkeypatch.setattr(rd, "_target_by_alias", lambda a: None)

    def full(**kw):
        raise favorites.FavoritesFull(favorites.FULL_MESSAGE)
    monkeypatch.setattr(rd.favorites, "add", full)
    with pytest.raises(HTTPException) as e:
        rd.saved_create(rd.SavedIn(sql="select 1"), {"sub": "U1"})
    assert e.value.status_code == 409
    assert e.value.detail["code"] == "saved_full"


def test_a_saved_query_keeps_the_schema(table):
    _add(default_schema="sales")
    assert "sales" in table.saved[0]
    row = {"id": 1, "query": "select 1", "default_schema": "sales"}
    assert mapping.saved_entry(row, lambda tid: None)["defaultSchema"] == "sales"


# ---- 4. a team name ---------------------------------------------------------

def test_the_team_with_the_shown_name_comes_first(monkeypatch):
    asked = []
    monkeypatch.setattr(ra.teams_mod, "use_v2", lambda: True)
    monkeypatch.setattr(ra.db, "fetch_one", lambda sql, p: asked.append((sql, p)))
    ra._resolve_team(" Payments ")
    sql, params = asked[0]
    order = sql[sql.index("ORDER BY"):]
    assert "COALESCE(display_name, name)" in order and "DESC, id" in order
    assert params == ("Payments",) * 3


# ---- 5. a grant id ----------------------------------------------------------

@pytest.mark.parametrize("gid,want", [
    ("u:U0AAA:12", ("u", "U0AAA", 12)),
    ("t:7:12", ("t", "7", 12)),
    ("u:local:bob:12", ("u", "local:bob", 12)),
])
def test_a_grant_id_reads_back(gid, want):
    got = ra._parse_grant_id(gid)
    assert (got["kind"], got["subject"], got["target_id"]) == want


@pytest.mark.parametrize("gid", [
    "", "u:U0AAA", "u::12", "u:local::12", "x:U0AAA:12", "u:U0AAA:abc",
    "t:local:bob:12", "u:a:b:12", "u:local:a:b:12"])
def test_any_other_grant_id_is_refused(gid):
    assert ra._parse_grant_id(gid) is None


# ---- 7. unmasked data -------------------------------------------------------

@pytest.mark.parametrize("jr,capped,free,closed,power,waits", [
    (True, False, False, False, None, True),
    (True, False, True, False, None, False),
    (True, False, False, False, {"id": 1}, False),
    (True, False, False, True, {"id": 1}, True),
    (False, True, True, False, None, True),
    (False, False, False, False, None, False),
])
def test_who_waits_for_unmasked_data(monkeypatch, jr, capped, free, closed, power, waits):
    monkeypatch.setattr(jr_dba, "is_free", lambda t: free)
    monkeypatch.setattr(jr_dba, "is_closed", lambda t: closed)
    monkeypatch.setattr(jr_dba, "power", lambda uid: power)
    assert core_submit.unmask_waits("U1", object(), jr=jr, capped=capped) is waits


@pytest.mark.parametrize("unmasked,runs", [(False, True), (True, False)])
def test_the_editor_verdict_knows_the_mask_choice(monkeypatch, unmasked, runs):
    from queryhub import auto_approve, teams
    from queryhub.web import routes_queries as rq
    target = SimpleNamespace(id=7, alias="demo", engine="postgres", enabled=True,
                             default_database="d")
    monkeypatch.setattr(rq.deps, "require_whitelisted", lambda c: None)
    monkeypatch.setattr(rq, "_target_by_alias", lambda a: target)
    monkeypatch.setattr(rq.admins, "is_super_admin", lambda uid: False)
    monkeypatch.setattr(jr_dba, "is_jr", lambda uid: False)
    monkeypatch.setattr(capped_admin, "is_capped", lambda uid: True)
    monkeypatch.setattr(teams, "effective_grant_for_user",
                        lambda uid, tid: {"allowed_databases": None, "mode": "ddl"})
    monkeypatch.setattr(teams, "effective_mode_for_database", lambda *a: "ddl")
    monkeypatch.setattr(auto_approve, "decision", lambda *a, **k: {"id": None})
    out = rq.classify_query(rq.ClassifyIn(connectionId="demo", sql="select 1",
                                          unmasked=unmasked), {"sub": "U1"})
    assert out["willAutoApprove"] is runs
