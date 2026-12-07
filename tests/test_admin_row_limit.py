"""A super-admin sets and removes a person's row limit from the web.

`PUT` and `DELETE /admin/people/{id}/row-limit` write
`user_row_limit_overrides` (migration 059). Before these routes, only SQL
could set the row. Pinned here:
  * only a super-admin passes. A DBA gets 403;
  * the value must be above the default and at most the ceiling, and the end
    must be ahead;
  * the override row and its audit row use one cursor, so they commit
    together;
  * an unknown person is a 404, and nothing is written.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from queryhub import row_limits
from queryhub.web import admin as web_admin
from queryhub.web import routes_admin as ra

SUPER = "U0EXAMPLE001"
DBA = "U0EXAMPLE003"
SUBJECT = "U0EXAMPLE002"
STRANGER = "U0EXAMPLE009"
AHEAD = datetime.now(timezone.utc) + timedelta(days=90)
PAST = datetime.now(timezone.utc) - timedelta(days=1)
DEFAULT = 5000


class Cur:
    def __init__(self):
        self.sql: list[tuple[str, tuple]] = []
        self.prev = None          # the stored override, before the write
        self._row = None

    def execute(self, sql, params=None):
        self.sql.append((sql, params))
        s = sql.lstrip()
        if s.startswith("SELECT") or s.startswith("DELETE"):
            self._row = self.prev
        else:
            self._row = None

    def fetchone(self):
        return self._row


class Txn:
    def __init__(self, st):
        self.st = st

    def __enter__(self):
        self.st["opened"] += 1
        return self.st["cur"]

    def __exit__(self, *exc):
        return False


@pytest.fixture
def env(monkeypatch):
    st = {"cur": Cur(), "audit": [], "opened": 0}
    monkeypatch.setattr(web_admin.admins, "is_admin", lambda uid: uid in (SUPER, DBA))
    monkeypatch.setattr(web_admin.admins, "is_super_admin", lambda uid: uid == SUPER)
    monkeypatch.setattr(web_admin.admins, "is_dba", lambda uid: uid in (SUPER, DBA))
    monkeypatch.setattr(ra.row_limits, "default_rows", lambda: DEFAULT)
    monkeypatch.setattr(ra.db, "fetch_one",
                        lambda sql, params=None:
                        None if STRANGER in (params or ()) else {"slack_user_id": params[0]})
    monkeypatch.setattr(ra.db, "transaction", lambda: Txn(st))
    monkeypatch.setattr(ra.audit, "log_in",
                        lambda cur, rid, uid, name, action, details=None:
                        st["audit"].append((cur, uid, action, details)))
    return st


def _claims(uid=SUPER):
    return {"sub": uid, "name": "Jordan Ray"}


def _body(**kw):
    kw.setdefault("maxRows", 50000)
    kw.setdefault("expiresAt", AHEAD.isoformat())
    return ra.RowLimitIn(**kw)


def _status(fn, *a, **kw):
    with pytest.raises(HTTPException) as e:
        fn(*a, **kw)
    return e.value.status_code


def _upserts(env):
    return [x for x in env["cur"].sql
            if x[0].lstrip().startswith("INSERT INTO user_row_limit_overrides")]


# --- the gate ----------------------------------------------------------------

def test_a_dba_is_refused_and_nothing_is_written(env):
    assert _status(ra.admin_set_row_limit, SUBJECT, _body(), claims=_claims(DBA)) == 403
    assert _status(ra.admin_clear_row_limit, SUBJECT, claims=_claims(DBA)) == 403
    assert env["opened"] == 0 and env["audit"] == []


def test_both_routes_are_on_the_person_path():
    methods = set()
    for r in ra.router.routes:
        if getattr(r, "path", None) == "/api/admin/people/{slack_id}/row-limit":
            methods |= set(r.methods)
    assert {"PUT", "DELETE"} <= methods


# --- the write ---------------------------------------------------------------

def test_a_super_admin_sets_it_and_the_audit_row_shares_the_cursor(env):
    out = ra.admin_set_row_limit(SUBJECT, _body(reason=" export for audit "),
                                 claims=_claims())
    [(sql, params)] = _upserts(env)
    assert "ON CONFLICT (slack_user_id) DO UPDATE" in sql
    assert params == (SUBJECT, 50000, AHEAD, "export for audit", SUPER)
    [(cur, uid, action, details)] = env["audit"]
    assert cur is env["cur"] and env["opened"] == 1
    assert (uid, action) == (SUPER, "row_limit_override_set")
    assert details == {"principal": SUBJECT, "max_rows": 50000,
                       "previous_max_rows": None, "previous_expires_at": None,
                       "expires_at": AHEAD.isoformat(),
                       "reason": "export for audit"}
    assert out["rowLimitOverride"]["maxRows"] == 50000
    assert out["rowLimitOverride"]["reason"] == "export for audit"
    assert out["rowLimitOverride"]["expiresAt"]
    assert out["rowLimitDefault"] == DEFAULT
    assert out["rowLimitMax"] == row_limits.OVERRIDE_MAX_ROWS


def test_a_change_records_the_previous_value(env):
    env["cur"].prev = {"max_rows": 20000, "expires_at": AHEAD}
    ra.admin_set_row_limit(SUBJECT, _body(maxRows=60000), claims=_claims())
    [(_cur, _uid, _action, details)] = env["audit"]
    assert details["previous_max_rows"] == 20000
    [(select, _p)] = [x for x in env["cur"].sql if x[0].lstrip().startswith("SELECT")]
    assert "FOR UPDATE" in select


def test_null_end_means_no_end(env):
    out = ra.admin_set_row_limit(SUBJECT, _body(expiresAt=None), claims=_claims())
    [(_sql, params)] = _upserts(env)
    assert params[2] is None
    assert out["rowLimitOverride"]["expiresAt"] is None


# --- validation --------------------------------------------------------------

@pytest.mark.parametrize("rows", [0, -5, 100, DEFAULT, row_limits.OVERRIDE_MAX_ROWS + 1])
def test_a_value_outside_the_range_is_refused(env, rows):
    assert _status(ra.admin_set_row_limit, SUBJECT, _body(maxRows=rows),
                   claims=_claims()) == 400
    assert env["opened"] == 0


def test_the_ceiling_itself_is_accepted(env):
    ra.admin_set_row_limit(SUBJECT, _body(maxRows=row_limits.OVERRIDE_MAX_ROWS),
                           claims=_claims())
    assert len(_upserts(env)) == 1


def test_a_past_end_is_refused(env):
    assert _status(ra.admin_set_row_limit, SUBJECT,
                   _body(expiresAt=PAST.isoformat()), claims=_claims()) == 400
    assert env["opened"] == 0


def test_a_bad_date_is_refused(env):
    assert _status(ra.admin_set_row_limit, SUBJECT,
                   _body(expiresAt="next friday"), claims=_claims()) == 400


def test_a_long_reason_is_refused(env):
    assert _status(ra.admin_set_row_limit, SUBJECT,
                   _body(reason="x" * 501), claims=_claims()) == 400


def test_a_non_number_is_refused_by_the_body_model():
    with pytest.raises(ValidationError):
        ra.RowLimitIn(maxRows="many")


def test_a_bad_principal_is_refused(env):
    assert _status(ra.admin_set_row_limit, "not an id", _body(), claims=_claims()) == 400


def test_an_unknown_person_is_a_404(env):
    assert _status(ra.admin_set_row_limit, STRANGER, _body(), claims=_claims()) == 404
    assert env["opened"] == 0 and env["audit"] == []


# --- remove ------------------------------------------------------------------

def test_remove_deletes_and_audits_in_one_transaction(env):
    env["cur"].prev = {"max_rows": 50000, "expires_at": AHEAD, "reason": "export"}
    out = ra.admin_clear_row_limit(SUBJECT, claims=_claims())
    [(sql, params)] = [x for x in env["cur"].sql if x[0].lstrip().startswith("DELETE")]
    assert "RETURNING" in sql and params == (SUBJECT,)
    [(cur, uid, action, details)] = env["audit"]
    assert cur is env["cur"] and env["opened"] == 1
    assert (uid, action) == (SUPER, "row_limit_override_removed")
    assert details["principal"] == SUBJECT and details["previous_max_rows"] == 50000
    assert out["rowLimitOverride"] is None and out["rowLimitDefault"] == DEFAULT


def test_remove_without_an_override_is_a_404_and_writes_no_audit(env):
    assert _status(ra.admin_clear_row_limit, SUBJECT, claims=_claims()) == 404
    assert env["audit"] == []


# --- the helper keeps its old callers working ---------------------------------

def test_set_override_without_a_cursor_still_commits_on_its_own(monkeypatch):
    seen = []
    monkeypatch.setattr(row_limits.db, "execute", lambda sql, params=None: seen.append(params))
    row_limits.set_override(principal_id=SUBJECT, max_rows=9000, expires_at=None,
                            reason=None, granted_by=SUPER)
    assert seen == [(SUBJECT, 9000, None, None, SUPER)]
