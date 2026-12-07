"""A masking exemption for specific people (migration 230).

The row names one or more readers by user id. It unmasks for them and for
nobody else, and every lookup stays fail-closed.
"""
from __future__ import annotations

import pytest
from fastapi import HTTPException

from queryhub import admins, auth_events, pii
from queryhub import db as db_mod
from queryhub.web import routes_admin as ra

ADA = "U0PEOPLE001"
BOB = "U0PEOPLE002"


def _row(**kw):
    base = {"database_name": "app", "schema_name": None, "table_name": None,
            "column_name": "email", "apply_in_joins": False,
            "keep_value_scan": False, "super_admin_only": False,
            "audience": "people", "audience_team_id": None,
            "audience_user_ids": [ADA]}
    base.update(kw)
    return base


@pytest.fixture
def rows(monkeypatch):
    st = {"rows": [], "supers": {"U0SUPER001"}}
    monkeypatch.setattr(db_mod, "fetch_all", lambda *a, **k: [dict(r) for r in st["rows"]])
    monkeypatch.setattr(admins, "is_super_admin", lambda uid: uid in st["supers"])
    monkeypatch.setattr(admins, "is_admin", lambda uid: uid in st["supers"])
    monkeypatch.setattr(pii, "_reader_team_ids", lambda uid: set())
    return st


def _sees(reader):
    return [r["column_name"] for r in pii._load_exemptions(7, "app", reader)]


@pytest.mark.parametrize("reader,expected", [
    (ADA, ["email"]), (BOB, ["email"]), ("U0PLAIN001", []),
    ("U0SUPER001", []), (None, [])])
def test_a_people_row_applies_to_the_people_it_names_only(rows, reader, expected):
    rows["rows"] = [_row(audience_user_ids=[ADA, BOB])]
    assert _sees(reader) == expected


def test_a_people_row_with_no_ids_applies_to_nobody(rows):
    rows["rows"] = [_row(audience_user_ids=None)]
    assert _sees(ADA) == []


def test_a_people_row_with_the_old_flag_needs_both(rows):
    rows["supers"].add(BOB)
    rows["rows"] = [_row(audience_user_ids=[ADA, BOB], super_admin_only=True)]
    assert _sees(ADA) == [] and _sees(BOB) == ["email"]


def test_the_loader_reads_the_people_column():
    import inspect
    assert "audience_user_ids" in inspect.getsource(pii._load_exemptions)


# --- what the admin API writes ----------------------------------------------

@pytest.fixture
def writes(monkeypatch):
    st = {"known": {ADA, BOB}}
    monkeypatch.setattr(ra, "_target_id_of", lambda alias: 7 if alias == "prod-main" else None)
    monkeypatch.setattr(ra.db, "fetch_all",
                        lambda sql, params=None: [{"slack_user_id": u} for u in params[0]
                                                  if u in st["known"]])
    return st


def _body(**kw):
    base = {"connectionId": "prod-main", "databaseId": "app", "schema": "public",
            "table": "users", "column": "email", "reason": "a support ticket"}
    base.update(kw)
    return ra.MaskExemptionIn(**base)


def _err(fn, *a):
    with pytest.raises(HTTPException) as e:
        fn(*a)
    return e.value.status_code


def test_a_people_audience_is_written_with_its_ids(writes):
    _t, f = ra._mask_fields(_body(audience={"kind": "people", "userIds": [ADA, " " + BOB, ADA]}))
    assert (f["audience"], f["audience_user_ids"], f["audience_team_id"],
            f["super_admin_only"]) == ("people", [ADA, BOB], None, False)


def test_other_audiences_write_no_people(writes):
    _t, f = ra._mask_fields(_body(audience="dba"))
    assert f["audience_user_ids"] is None


@pytest.mark.parametrize("audience,status", [
    ({"kind": "people"}, 400), ({"kind": "people", "userIds": []}, 400),
    ("people", 400), ({"kind": "people", "userIds": ["not an id"]}, 400),
    ({"kind": "dba", "userIds": [ADA]}, 400),
    ({"kind": "team", "teamId": 14, "userIds": [ADA]}, 400),
    ({"kind": "people", "userIds": [ADA, "U0UNKNOWN01"]}, 404)])
def test_a_people_audience_that_names_nobody_known_is_refused(writes, audience, status):
    assert _err(ra._mask_fields, _body(audience=audience)) == status


def test_an_edit_maps_people_to_the_columns():
    got = ra._mask_edit_fields(ra.MaskPatchIn(audience={"kind": "people", "userIds": [BOB]}))
    assert got == {"super_admin_only": False, "audience": "people",
                   "audience_team_id": None, "audience_user_ids": [BOB]}


class _PatchCur:
    def __init__(self, before):
        self.before = before
        self._row = None

    def execute(self, sql, params=None):
        if sql.lstrip().startswith("SELECT"):
            self._row = dict(self.before)
        else:
            self._row = {**self.before, **{k: v for k, v in (params or {}).items()
                                            if k in self.before}}

    def fetchone(self):
        return self._row


@pytest.fixture
def patching(monkeypatch):
    before = {"id": 31, "target_server_id": 7, "database_name": "app",
              "schema_name": "public", "table_name": "users", "column_name": "email",
              "reason": "r", "enabled": True, "created_by": "U0EXAMPLE001",
              "created_at": None, "updated_by": None, "updated_at": None,
              "apply_in_joins": False, "keep_value_scan": False,
              "super_admin_only": False, "audience": "people", "audience_team_id": None,
              "audience_user_ids": [ADA], "expires_at": None, "expired": False}
    st = {"cur": _PatchCur(before), "audit": [], "checked": []}

    class Txn:
        def __enter__(self):
            return st["cur"]

        def __exit__(self, *exc):
            return False
    monkeypatch.setattr(ra.admin, "require_admin", lambda claims, need: claims["sub"])
    monkeypatch.setattr(ra.db, "transaction", lambda: Txn())
    monkeypatch.setattr(ra.db, "fetch_all", lambda *a, **k: [])
    monkeypatch.setattr(ra.audit, "log_in",
                        lambda cur, rid, uid, name, action, details=None:
                        st["audit"].append((action, details)))
    monkeypatch.setattr(ra, "_mask_people_check", lambda ids: st["checked"].append(ids))
    return st


def _edit(**kw):
    return ra.admin_set_mask_exemption(31, ra.MaskPatchIn(**kw),
                                       claims={"sub": "U0EXAMPLE001", "name": "Jordan Ray"})


def test_echoing_people_back_without_ids_changes_nothing(patching):
    out = _edit(audience={"kind": "people"}, reason="r")
    assert out["changed"] is False and patching["audit"] == []
    assert out["audience"] == "people" and out["audienceUserIds"] == [ADA]


def test_people_without_ids_on_a_row_with_no_people_is_refused(patching):
    patching["cur"].before.update(audience="everyone", audience_user_ids=None)
    with pytest.raises(HTTPException) as e:
        _edit(audience={"kind": "people"})
    assert e.value.status_code == 400


def test_new_people_are_checked_and_audited(patching):
    out = _edit(audience={"kind": "people", "userIds": [ADA, BOB]})
    assert patching["checked"] == [[ADA, BOB]] and out["changed"] is True
    [(action, d)] = patching["audit"]
    assert action == "pii_exemption_changed"
    assert d["changed"]["audience_user_ids"] == {"from": [ADA], "to": [ADA, BOB]}


def test_moving_from_people_to_dba_clears_the_people(patching):
    out = _edit(audience="dba")
    assert out["audience"] == "dba" and out["audienceUserIds"] is None
    assert patching["checked"] == []


# --- what the admin API reads back ------------------------------------------

def test_a_row_names_its_people():
    base = {"id": 3, "target_server_id": 7, "database_name": "app",
            "schema_name": None, "table_name": None, "column_name": "email",
            "reason": "r", "enabled": True, "created_by": None, "created_at": None,
            "apply_in_joins": False, "keep_value_scan": False, "alias": "prod-main",
            "super_admin_only": False, "audience": "people", "audience_team_id": None,
            "audience_user_ids": [ADA, BOB], "audience_user_names": ["Ada", None],
            "expires_at": None, "expired": False}
    row = ra._mask_row_core(base)
    assert (row["audience"], row["audienceUserIds"], row["audienceUserNames"]) == \
        ("people", [ADA, BOB], ["Ada", None])


def test_people_names_are_read_once(monkeypatch):
    asked = []
    monkeypatch.setattr(ra.db, "fetch_all",
                        lambda sql, params=None: asked.append(params) or
                        [{"slack_user_id": ADA, "name": "Ada"}])
    rows = [{"audience_user_ids": [ADA, BOB]}, {"audience_user_ids": None},
            {"audience_user_ids": [ADA]}]
    ra._mask_people_names(rows)
    assert asked == [([ADA, BOB], [ADA, BOB])]
    assert [r.get("audience_user_names") for r in rows] == [["Ada", None], None, ["Ada"]]


# --- the admins are told -----------------------------------------------------

def _mask_ev(op, old=None, new=None):
    return {"table_name": "pii_masking_exemptions", "op": op, "old_row": old,
            "new_row": new, "slack_user_id": None, "team_id": None}


def test_a_new_people_row_names_the_people():
    row = {"enabled": True, "target_server_id": 7, "database_name": "app",
           "table_name": "users", "column_name": "email", "audience": "people",
           "audience_user_ids": [ADA, BOB], "reason": "r"}
    [(_u, text)] = auth_events.build_notifications(
        _mask_ev("INSERT", new=row), alias_of=lambda t: "prod-main",
        team_info=lambda tid, table=None: (None, []),
        admin_ids=lambda: ["U0EXAMPLE001"])
    assert f"for <@{ADA}>, <@{BOB}> only" in text


def test_a_change_of_people_is_a_change():
    base = {"enabled": True, "target_server_id": 7, "column_name": "email",
            "audience": "people"}
    notes = auth_events.build_notifications(
        _mask_ev("UPDATE", old={**base, "audience_user_ids": [ADA]},
                 new={**base, "audience_user_ids": [ADA, BOB]}),
        alias_of=lambda t: "prod-main", team_info=lambda tid, table=None: (None, []),
        admin_ids=lambda: ["U0EXAMPLE001"])
    assert len(notes) == 1 and "live masking exemption changed" in notes[0][1]
