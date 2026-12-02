"""The audit log as a standard table: column filters, the Action pick and the sort.

The list is paged, so every filter and every sort runs on the server. These
tests hold what the server builds from the request and the contract with the
screen. `test_integration_audit_standard_table.py` runs the same requests on a
real PostgreSQL.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from queryhub.web import admin
from queryhub.web import routes_admin as ra

ROOT = Path(__file__).resolve().parents[1]
SCREEN = (ROOT / "QueryHubWeb" / "qh-admin-audit.jsx").read_text(encoding="utf-8")


# ---------- the request body ----------

def test_an_unknown_column_filter_is_refused():
    """A filter the server does not apply must not look applied on the screen."""
    with pytest.raises(ValidationError):
        ra.AuditSearchIn(cols={"nosuch": "x"})


def test_a_column_filter_has_a_length_limit():
    with pytest.raises(ValidationError):
        ra.AuditColsIn(details="x" * 201)
    with pytest.raises(ValidationError):
        ra.AuditColsIn(request="1" * 41)


def test_the_offset_cannot_be_negative():
    with pytest.raises(ValidationError):
        ra.AuditSearchIn(offset=-1)


@pytest.mark.parametrize(("typed", "want"), [
    ("abc", "%abc%"),
    ("  abc ", "%abc%"),
    ("50%", "%50\\%%"),
    ("user_id", "%user\\_id%"),
    ("a\\b", "%a\\\\b%"),
])
def test_a_typed_wildcard_matches_itself(typed, want):
    assert ra._like_contains(typed) == want


# ---------- the WHERE clause ----------

def test_no_column_filter_adds_no_predicate():
    where, params = ra._audit_where(ra.AuditSearchIn())
    assert not any(k.startswith("c_") for k in params)
    for sql in ra._AUDIT_COL_SQL.values():
        assert sql not in where


@pytest.mark.parametrize("key", sorted(ra._AUDIT_COL_SQL))
def test_each_column_filter_adds_its_own_predicate(key):
    where, params = ra._audit_where(ra.AuditSearchIn(cols={key: "Abc"}))
    assert ra._AUDIT_COL_SQL[key] in where
    assert params["c_" + key] == "%Abc%"
    # Only that column: one filter never switches on another.
    others = [k for k in ra._AUDIT_COL_SQL if k != key]
    assert not any("c_" + k in params for k in others)


def test_a_blank_column_filter_is_no_filter():
    where, params = ra._audit_where(ra.AuditSearchIn(cols={"who": "   ", "request": "#"}))
    assert "c_who" not in params and "c_request" not in params
    assert ra._AUDIT_COL_SQL["who"] not in where


def test_the_request_filter_drops_the_hash_the_row_shows():
    _, params = ra._audit_where(ra.AuditSearchIn(cols={"request": " #7745 "}))
    assert params["c_request"] == "%7745%"


def test_the_action_filter_also_reads_the_label():
    """The row shows "Auto approved" for `auto_approved`, so typing what the
    row shows must find it."""
    assert "replace(al.action, '_', ' ')" in ra._AUDIT_COL_SQL["action"]


def test_the_who_filter_reads_the_requester_and_the_actor():
    sql = ra._AUDIT_COL_SQL["who"]
    for part in ("rw.requester_name", "rwq.name", "rwa.name", "al.actor_name",
                 "'auto-approver'", "'system'"):
        assert part in sql, part


# ---------- the endpoint, on a fake database ----------

class _FakeDb:
    """Answers the grid, the page and the trail count. Records each query."""

    def __init__(self, grid, page):
        self.grid, self.page, self.calls = grid, page, []

    def fetch_all(self, sql, params=None):
        self.calls.append((sql, params))
        if "GROUP BY action" in sql:
            return self.grid
        if "ORDER BY" in sql and "FROM scoped s" in sql:
            return self.page
        return []

    def fetch_one(self, sql, params=None):
        self.calls.append((sql, params))
        return {"n": 99}

    def page_call(self):
        return next(c for c in self.calls if "FROM scoped s" in c[0])


def _g(action, n, category="config", effect="changed", kind="person"):
    return {"action": action, "category": category, "effect": effect,
            "actor_kind": kind, "is_life": False, "is_failed": False, "n": n}


def _row(i, action="target_disabled"):
    return {"id": i, "created_at": None, "action": action, "actor_slack_id": None,
            "actor_name": None, "details": {}, "actor_kind": "job",
            "category": "config", "effect": "changed", "is_failed": False,
            "request_id": None, "target_alias": None}


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setattr(admin, "require_admin", lambda claims, need="review", **kw: "TEST")

    def make(grid=(), page=()):
        f = _FakeDb(list(grid), list(page))
        monkeypatch.setattr(ra.db, "fetch_all", f.fetch_all)
        monkeypatch.setattr(ra.db, "fetch_one", f.fetch_one)
        return f
    return make


def _search(**kw):
    return ra.admin_audit_search(ra.AuditSearchIn(**kw), claims={"sub": "TEST"})


@pytest.mark.parametrize(("kw", "word"), [
    ({"sort": "nosuch"}, "sort column"),
    ({"sort": "details"}, "sort column"),
    ({"dir": "up"}, "direction"),
])
def test_a_bad_sort_is_refused_before_any_query(fake, kw, word):
    f = fake()
    with pytest.raises(HTTPException) as e:
        _search(**kw)
    assert e.value.status_code == 400
    assert word in e.value.detail["message"]
    assert f.calls == []


def test_the_default_order_is_newest_first_by_keyset(fake):
    f = fake(page=[_row(9), _row(8)])
    out = _search(limit=2, cursor=10)
    sql, params = f.page_call()
    assert "s.id < %(cursor)s" in sql
    assert "ORDER BY s.id DESC NULLS LAST LIMIT" in sql
    assert params["off"] == 0
    assert out["cursor"] == 8 and out["nextOffset"] is None
    assert out["sort"] == {"key": "time", "dir": "desc"}


def test_an_oldest_first_time_sort_pages_forward(fake):
    f = fake(page=[_row(11), _row(12)])
    out = _search(limit=2, cursor=10, sort="time", dir="asc")
    sql, _ = f.page_call()
    assert "s.id > %(cursor)s" in sql
    assert "ORDER BY s.id ASC NULLS LAST LIMIT" in sql
    assert out["cursor"] == 12 and out["nextOffset"] is None


@pytest.mark.parametrize("key", sorted(set(ra._AUDIT_SORTS) - {"time"}))
@pytest.mark.parametrize("direction", ["asc", "desc"])
def test_any_other_sort_pages_by_offset(fake, key, direction):
    """A keyset on id cannot page an order that is not by id, so these use an
    offset, and id breaks ties so that the order is total."""
    f = fake(page=[_row(5), _row(3)])
    out = _search(limit=2, offset=4, cursor=999, sort=key, dir=direction)
    sql, params = f.page_call()
    assert f"ORDER BY {ra._AUDIT_SORTS[key]} {direction.upper()} NULLS LAST, s.id DESC" in sql
    assert "%(cursor)s" not in sql, "a cursor must not cut an offset page"
    assert params["off"] == 4
    assert out["nextOffset"] == 6 and out["cursor"] is None
    assert out["sort"] == {"key": key, "dir": direction}


def test_a_short_page_is_the_last_page(fake):
    fake(page=[_row(5)])
    out = _search(limit=2, sort="action", dir="asc")
    assert out["nextOffset"] is None and out["cursor"] is None


def test_the_kind_sort_follows_the_chip_order(fake):
    f = fake(page=[])
    _search(sort="kind", dir="asc")
    _, params = f.page_call()
    assert params["kind_order"] == list(ra._AUDIT_CATEGORIES)


def test_picked_actions_narrow_the_page_and_the_count(fake):
    f = fake(grid=[_g("target_disabled", 3), _g("target_enabled", 5)], page=[])
    out = _search(actions=["target_enabled"])
    sql, params = f.page_call()
    assert "s.action = ANY(%(act_names)s)" in sql
    assert params["act_names"] == ["target_enabled"]
    assert out["matched"] == 5 and out["total"] == 8


def test_the_action_list_ignores_the_action_pick_but_not_the_chips(fake):
    """The list never drops the action just picked, and never offers an action
    that another chip already hides."""
    fake(grid=[_g("target_disabled", 3), _g("target_enabled", 5),
               _g("grant_added", 2, category="access", effect="added")])
    out = _search(actions=["target_enabled"], categories=["config"])
    assert out["facets"]["actions"] == [
        {"action": "target_disabled", "label": "Target disabled", "n": 3},
        {"action": "target_enabled", "label": "Target enabled", "n": 5},
    ]


def test_the_action_list_is_sorted_by_label(fake):
    fake(grid=[_g("zz_last", 1), _g("aa_first", 1), _g("pii_masking_set", 1)])
    labels = [a["label"] for a in _search()["facets"]["actions"]]
    assert labels == sorted(labels, key=str.lower)
    assert "PII masking set" in labels


# ---------- the contract with the screen ----------

def _screen_cols():
    block = SCREEN.split("function qhAuditCols", 1)[1].split("\n}\n", 1)[0]
    return re.findall(r"\{ key: '([a-z]+)'[^}]*?\}", block, re.S), block


def test_every_column_the_screen_sorts_is_a_server_sort():
    """A sortable header the server cannot sort would send a 400 on click."""
    _, block = _screen_cols()
    sortable = set(re.findall(r"key: '([a-z]+)'[^\n]*sort: '", block))
    assert sortable == set(ra._AUDIT_SORTS)


def test_every_text_filter_the_screen_sends_is_a_server_filter():
    """`extra=forbid` turns a column the server does not know into a 422, so
    the keys the screen sends and the keys the model takes must be the same."""
    sent = SCREEN.split("function qhAuditColText", 1)[1].split("\n}\n", 1)[0]
    keys = set(re.findall(r"'([a-z]+)'", sent.split("forEach", 1)[0]))
    assert keys == set(ra.AuditColsIn.model_fields) == set(ra._AUDIT_COL_SQL)


def test_the_screen_reads_the_new_fields_the_endpoint_sends():
    for field in ("res.nextOffset", "res.facets.actions"):
        assert field in SCREEN, field
