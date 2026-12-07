"""A grant never enables a person.

A person that an admin disabled, or that the People sync closed as a leaver,
used to be enabled again by any grant path, because the requesters upsert had
`SET enabled = TRUE` in its ON CONFLICT list. Now every grant path refuses a
disabled person, and only the People screen "Enable" turns a person on.

Disabled = a requesters row with enabled = FALSE AND not an admin (the rule of
`service_writes.person_state`). A person with no row is new: the grant creates
the row, as before.

No database and no Slack: fake cursors and monkeypatching.
"""
import contextlib
import inspect
import re
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from queryhub import access_requests as ar
from queryhub import admins, grants
from queryhub.slack_app import access as slack_access
from queryhub.slack_app import admin_grant as ag
from queryhub.slack_app import handlers
from queryhub.web import routes_admin as ra


@pytest.fixture(autouse=True)
def _no_team_grant(monkeypatch):
    """`_auto_grant` asks whether a team grant already covers the request,
    which reads the database. These tests have none."""
    monkeypatch.setattr("queryhub.teams.effective_grant_for_user",
                        lambda uid, tid: None)



def _flat(text: str) -> str:
    """Source or SQL with the quotes and the extra spaces removed."""
    return re.sub(r'["\s]+', " ", text)


# ---- a fake cursor for grants.py ---------------------------------------------

class _Cur:
    def __init__(self, disabled=()):
        # (principal, name) pairs that the requesters SELECT returns.
        self.disabled = list(disabled)
        self.executed = []
        self._row = None
        self._rows = []

    def execute(self, sql, params=()):
        sql = " ".join(sql.split())
        self.executed.append((sql, params))
        self._row, self._rows = None, []
        if sql.startswith("SELECT slack_user_id, name FROM requesters"):
            ids = set(params[0])
            self._rows = [{"slack_user_id": p, "name": n}
                          for p, n in self.disabled if p in ids]
        elif "INSERT INTO requesters" in sql:
            self._row = {"inserted": True}
        elif "INSERT INTO user_target_grants" in sql:
            self._row = {"mode": params[3], "allowed_databases": params[2],
                         "expires_at": params[5]}

    def fetchone(self):
        return self._row

    def fetchall(self):
        return self._rows

    def writes(self):
        return [s for s, _ in self.executed if s.startswith("INSERT")]

    def sql_with(self, text):
        return [s for s, _ in self.executed if text in s]


@pytest.fixture
def cur(monkeypatch):
    c = _Cur()

    @contextlib.contextmanager
    def txn():
        yield c

    monkeypatch.setattr(grants.db, "transaction", txn)
    monkeypatch.setattr(grants, "control_plane_target_ids", lambda: {99})
    monkeypatch.setattr(grants, "notify_grantee", lambda *a, **k: None)
    monkeypatch.setattr(admins, "is_admin", lambda pid: False)
    return c


def _grant(grantee="U0DIS", **kw):
    args = dict(granter_id="U0ADMIN", granter_name="Admin", grantee_id=grantee,
                grantee_profile={"name": "Dev"}, target_id=7, mode="ro",
                databases=None, reason=None, notify=False)
    args.update(kw)
    return grants.grant(**args)


def _people(*ids):
    return [(i, {"name": i, "email": None, "tz": None}) for i in ids]


# ---- grants.grant / _write_grant ---------------------------------------------

def test_grant_refuses_a_disabled_person_and_writes_nothing(cur):
    cur.disabled = [("U0DIS", "Dina Off")]
    with pytest.raises(grants.PersonDisabled) as e:
        _grant("U0DIS")
    assert e.value.people == [{"principal": "U0DIS", "name": "Dina Off"}]
    assert e.value.message == ("This person is disabled. Enable the person "
                               "first, then grant access.")
    assert cur.writes() == []


def test_the_requesters_upsert_no_longer_enables(cur):
    _grant("U0NEW")
    [sql] = cur.sql_with("INSERT INTO requesters")
    assert "SET enabled" not in sql
    assert "enabled = TRUE" not in sql.split("DO UPDATE")[1]
    assert "COALESCE(requesters.email" in sql          # the profile fill stays
    assert "RETURNING (xmax = 0) AS inserted" in sql


def test_a_new_or_enabled_person_is_still_granted(cur):
    out = _grant("U0NEW")                  # no disabled row: new or enabled
    assert out["mode"] == "ro" and out["whitelisted_now"] is True
    assert len(cur.sql_with("INSERT INTO user_target_grants")) == 1


def test_a_disabled_requester_who_is_an_admin_is_still_granted(cur, monkeypatch):
    cur.disabled = [("U0ADM", "Ada Admin")]
    monkeypatch.setattr(admins, "is_admin", lambda pid: pid == "U0ADM")
    out = _grant("U0ADM")
    assert out["mode"] == "ro"
    assert len(cur.sql_with("INSERT INTO user_target_grants")) == 1


def test_the_disabled_check_locks_the_row(cur):
    _grant("U0NEW")
    [sql] = cur.sql_with("FROM requesters")
    assert sql.endswith("FOR UPDATE") and "NOT enabled" in sql


def test_grant_in_refuses_a_disabled_person_too(cur):
    cur.disabled = [("U0DIS", None)]
    with pytest.raises(grants.PersonDisabled):
        grants.grant_in(cur, granter_id="U0ADMIN", granter_name=None,
                        grantee_id="U0DIS", grantee_profile={}, target_id=7,
                        mode="ro", databases=None, reason=None, expires_at=None)
    assert cur.writes() == []


# ---- grants.grant_many -------------------------------------------------------

def test_grant_many_names_every_disabled_person_and_writes_nothing(cur):
    cur.disabled = [("U2", "Bea Two"), ("U3", None)]
    with pytest.raises(grants.PersonDisabled) as e:
        grants.grant_many(granter_id="U0ADMIN", granter_name=None,
                          grantees=_people("U1", "U2", "U3"), target_id=7,
                          mode="ro", databases=None, reason=None)
    assert [p["principal"] for p in e.value.people] == ["U2", "U3"]
    assert e.value.message == ("These people are disabled: Bea Two, U3. "
                               "Enable them first, then grant access.")
    assert cur.writes() == []            # not even the enabled person U1


# ---- access request approval -------------------------------------------------

_ROW = {"id": 13, "requester_slack_id": "U0DIS", "requester_name": "Dina Off",
        "target_server_id": 21, "database_name": "shipping_service",
        "attempted_query": None, "requested_tier": "ro", "status": "approved",
        "decided_by_slack_id": "U0ADMIN", "decided_by_name": "admin",
        "decision_reason": None, "created_at": None, "decided_at": None}


class _Conn:
    def __init__(self, requester):
        self.requester = requester
        self.executed = []

    def execute(self, sql, params=None):
        self.executed.append(" ".join(sql.split()))
        return self

    def fetchone(self):
        if "FROM requesters" in self.executed[-1]:
            return self.requester
        return None                       # no existing grant


@pytest.fixture
def ar_env(monkeypatch):
    monkeypatch.setattr(grants, "control_plane_target_ids", lambda: set())
    monkeypatch.setattr(admins, "is_admin", lambda pid: False)
    monkeypatch.setattr(ar.audit, "log_in", lambda *a, **k: None)


def test_auto_grant_refuses_a_disabled_person_with_a_reason(ar_env):
    conn = _Conn({"enabled": False})
    out = ar._auto_grant(conn, dict(_ROW), "U0ADMIN", "admin")
    assert out == {"applied": False, "reason": "person_disabled",
                   "mode": None, "databases": None}
    assert not [s for s in conn.executed if s.startswith("INSERT")]


def test_auto_grant_still_grants_an_enabled_person(ar_env):
    conn = _Conn({"enabled": True})
    out = ar._auto_grant(conn, dict(_ROW), "U0ADMIN", "admin")
    assert out["applied"] is True
    [up] = [s for s in conn.executed if "INSERT INTO requesters" in s]
    assert "SET enabled" not in up


def test_approval_texts_render_person_disabled():
    status, dm = slack_access.approval_texts(
        {"id": 13, "auto_grant": {"applied": False, "reason": "person_disabled"}},
        "<@U0ADMIN>")
    assert "this person is disabled in QueryHub" in status
    assert "Enable the person first" in status
    assert "QueryHub granted no access. A DBA will contact you." in dm
    assert "You can now run" not in dm


# ---- the web grant route -----------------------------------------------------

def test_the_grant_route_answers_409_person_disabled(monkeypatch):
    monkeypatch.setattr(ra.admin, "require_admin", lambda c, s: "UADMIN")
    monkeypatch.setattr(ra, "_target_id_of", lambda alias: 7)
    monkeypatch.setattr(ra.grants, "control_plane_target_ids", lambda: {99})
    monkeypatch.setattr(ra, "_refuse_flagged_unless_super", lambda uid, tid: None)
    monkeypatch.setattr(ra, "_slack_profile", lambda pid: {})
    people = [{"principal": "U0DISABLED1", "name": "Dina Off"}]

    def refuse(**kw):
        raise grants.PersonDisabled(people)

    monkeypatch.setattr(ra.grants, "grant_many", refuse)
    with pytest.raises(HTTPException) as e:
        ra.admin_create_grant(
            ra.GrantIn(subject="U0DISABLED1", connectionId="prod-main", tier="ro"),
            {"sub": "UADMIN", "name": "Admin"})
    assert e.value.status_code == 409
    assert e.value.detail["code"] == "person_disabled"
    assert e.value.detail["disabled"] == people
    assert "Enable the person first" in e.value.detail["message"]


# ---- the Slack grant modal ---------------------------------------------------

@pytest.fixture
def slack(monkeypatch):
    st = SimpleNamespace(calls=[], dms=[], acks=[], disabled=[("U0DIS", "Dina")],
                         raise_for=set())
    c = _Cur()

    @contextlib.contextmanager
    def txn():
        c.disabled = st.disabled
        yield c

    def grant(**kw):
        if kw["grantee_id"] in st.raise_for:
            raise grants.PersonDisabled(
                [{"principal": kw["grantee_id"], "name": None}])
        st.calls.append(kw)
        return {"mode": kw["mode"], "databases": None, "whitelisted_now": False,
                "auto_approve": None}

    monkeypatch.setattr(handlers.grants.db, "transaction", txn)
    monkeypatch.setattr(admins, "is_admin", lambda pid: False)
    monkeypatch.setattr(handlers.grants, "authz",
                        lambda uid: {"super": True, "max_tier": None})
    monkeypatch.setattr(handlers.grants, "control_plane_target_ids", lambda: {99})
    monkeypatch.setattr(handlers.grants, "grant", grant)
    monkeypatch.setattr(handlers.grants, "notify_grantee", lambda *a, **k: None)
    monkeypatch.setattr(handlers, "_granter_scope_target_ids", lambda uid: None)
    monkeypatch.setattr(handlers, "_slack_profile", lambda client, uid: {})
    monkeypatch.setattr(handlers.targets, "get",
                        lambda tid: SimpleNamespace(alias="prod-orders"))
    monkeypatch.setattr(handlers.notifications, "dm_requester",
                        lambda client, uid, text: st.dms.append(text))
    st.ack = lambda payload=None: st.acks.append(payload)
    return st


def _submit(st, users):
    values = {
        ag.B_USER: {ag.A_USER: {"selected_users": list(users)}},
        ag.B_TARGET: {ag.A_TARGET: {"selected_options": [{"value": "7"}]}},
        ag.B_TIER: {ag.A_TIER: {"selected_option": {"value": "ro"}}},
        ag.B_DBS: {ag.A_DBS: {"selected_options": []}},
        ag.B_REASON: {ag.A_REASON: {"value": "onboarding"}},
        ag.B_ENDS: {ag.A_ENDS: {"selected_option": {"value": "none"}}},
        ag.B_AUTO: {ag.A_AUTO: {"selected_options": []}},
    }
    body = {"user": {"id": "U0ADMIN", "name": "admin"},
            "view": {"state": {"values": values}}}
    handlers.handle_grant_submission(st.ack, body, object())


def test_the_modal_shows_an_error_beside_a_disabled_grantee(slack):
    _submit(slack, ["U0DIS", "U0OK"])
    [payload] = slack.acks
    assert payload["response_action"] == "errors"
    assert payload["errors"][ag.B_USER] == (
        "<@U0DIS> is disabled. Enable the person first, then grant access.")
    assert slack.calls == [] and slack.dms == []


def test_a_person_disabled_after_the_modal_check_is_named_in_the_dm(slack):
    slack.disabled = []                       # the modal check sees nobody
    slack.raise_for = {"U0DIS"}               # then the grant itself refuses
    _submit(slack, ["U0DIS", "U0OK"])
    assert slack.acks == [None]
    assert [c["grantee_id"] for c in slack.calls] == ["U0OK"]
    [dm] = slack.dms
    assert (":no_entry: Not granted, the person is disabled: <@U0DIS>. "
            "Enable the person first.") in dm
    assert "See the bot logs" not in dm


# ---- the other requesters upserts --------------------------------------------

@pytest.mark.parametrize("fn", [grants._write_grant, ar._auto_grant,
                                ra._copy_access_core, ra.admin_add_person])
def test_no_requesters_upsert_sets_enabled(fn):
    assert "SET enabled = TRUE" not in _flat(inspect.getsource(fn))
