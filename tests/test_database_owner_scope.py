"""Owners per database (migration 229): the approval check and the reconcile.

A team that owns a target owns every database on it. A database can belong
to another team (an override). The lead of the target owner then approves
the whole target except that database, and the lead of the override team
approves that one database. A request with no database on such a target
goes to an admin.

No database here: the role rows and the cursor are fakes.
"""
import pytest

from queryhub import access, admins, owner_approvers, ownership

T = 13           # the target in these tests
LEAD_A = "U0EXAMPLE01"
REQUESTER = "U0EXAMPLE02"


def _approver(target_id=T, database=None, excluded=(), max_tier="ro"):
    return {"role": "approver", "scope_team_id": None, "all_teams": True,
            "scope_target_id": target_id, "all_targets": False,
            "max_tier": max_tier, "any_tier": False, "valid_until": None,
            "all_databases": database is None,
            "scope_database_name": database,
            "excluded_databases": list(excluded)}


def _admin_row():
    return {"role": "admin", "scope_team_id": None, "all_teams": True,
            "scope_target_id": None, "all_targets": True,
            "max_tier": None, "any_tier": True, "valid_until": None,
            "all_databases": True, "scope_database_name": None,
            "excluded_databases": []}


def _request(database="kyc", tier="ro", target_id=T, requester=REQUESTER):
    return {"requester_slack_id": requester, "target_server_id": target_id,
            "database_name": database, "required_tier": tier}


@pytest.fixture
def holds(monkeypatch):
    """Give LEAD_A these role rows. A team lookup is a failure: every row
    here admits any requester."""
    def _set(*rows):
        monkeypatch.setattr(access, "roles", lambda pid: list(rows))

    def _no_team_lookup(*a, **k):
        raise AssertionError("an any-requester row must not look up teams")
    monkeypatch.setattr(access.db, "fetch_all", _no_team_lookup)
    return _set


# --- the helper --------------------------------------------------------------


def test_a_database_row_admits_only_its_database():
    r = _approver(database="kyc")
    assert access.row_admits_database(r, "kyc")
    assert not access.row_admits_database(r, "billing")


def test_case_takes_the_narrow_side():
    """SQL Server ignores case by default: a request for xhcp reaches XHCP.
    The exclusion list folds case, so it excludes more. The database row
    compares exactly, so it admits less."""
    assert not access.row_admits_database(_approver(excluded=["XHCP"]), "xhcp")
    assert not access.row_admits_database(_approver(excluded=["xhcp"]), "XHCP")
    assert access.row_admits_database(_approver(excluded=["XHCP"]), "billing")
    assert not access.row_admits_database(_approver(database="XHCP"), "xhcp")
    assert access.row_admits_database(_approver(database="XHCP"), "XHCP")
    assert access.row_admits_database(_approver(), "xhcp")
    assert access.row_admits_database(_approver(), "XHCP")


def test_an_excluding_row_admits_every_other_database():
    r = _approver(excluded=["kyc"])
    assert access.row_admits_database(r, "billing")
    assert not access.row_admits_database(r, "kyc")


def test_no_database_fails_closed_for_both_kinds():
    for r in (_approver(database="kyc"), _approver(excluded=["kyc"])):
        assert not access.row_admits_database(r, None)
        assert not access.row_admits_database(r, "")


def test_a_plain_row_is_unchanged():
    r = _approver()
    assert access.row_admits_database(r, None)
    assert access.row_admits_database(r, "anything")


def test_a_row_without_the_columns_fails_loudly():
    """A default of TRUE would read a database row as a whole-target row."""
    r = _approver()
    del r["all_databases"]
    with pytest.raises(KeyError):
        access.row_admits_database(r, "kyc")


# --- can_approve -------------------------------------------------------------


def test_the_override_lead_approves_their_database(holds):
    holds(_approver(database="kyc"))
    assert access.can_approve(LEAD_A, _request("kyc"))


def test_the_override_lead_does_not_approve_another_database(holds):
    holds(_approver(database="kyc"))
    assert not access.can_approve(LEAD_A, _request("billing"))


def test_the_owner_lead_does_not_approve_an_excluded_database(holds):
    holds(_approver(excluded=["kyc"]))
    assert not access.can_approve(LEAD_A, _request("kyc"))
    assert access.can_approve(LEAD_A, _request("billing"))


def test_a_request_without_a_database_goes_to_an_admin(holds):
    holds(_approver(excluded=["kyc"]), _approver(database="kyc"))
    assert not access.can_approve(LEAD_A, _request(None))
    holds(_admin_row())
    assert access.can_approve(LEAD_A, _request(None))


def test_a_plain_owner_row_approves_with_or_without_a_database(holds):
    holds(_approver())
    assert access.can_approve(LEAD_A, _request(None))
    assert access.can_approve(LEAD_A, _request("kyc"))


def test_the_ceiling_still_holds_on_a_database_row(holds):
    holds(_approver(database="kyc"))
    assert not access.can_approve(LEAD_A, _request("kyc", tier="rw"))


def test_another_target_stays_out_of_scope(holds):
    holds(_approver(database="kyc"))
    assert not access.can_approve(LEAD_A, _request("kyc", target_id=T + 1))


def test_approves_target_and_archive_role_read_the_database(holds):
    holds(_approver(database="kyc"))
    assert access.approves_target(LEAD_A, T, "kyc")
    assert not access.approves_target(LEAD_A, T, "billing")
    assert not access.approves_target(LEAD_A, T)
    assert access.archive_role(LEAD_A, T, "kyc") == "owner lead"
    assert access.archive_role(LEAD_A, T) is None
    holds(_approver(excluded=["kyc"]))
    assert access.archive_role(LEAD_A, T, "billing") == "owner lead"
    assert access.archive_role(LEAD_A, T, "kyc") is None


# --- the callers carry the database ----------------------------------------


def test_a_batch_item_carries_its_database():
    from queryhub.slack_app import notifications
    item = notifications._bundle_scope_item(
        {"requester_slack_id": REQUESTER},
        {"id": 1, "query": "select 1", "target_server_id": T,
         "database_name": "kyc", "required_tier": "ro", "engine": "postgres"})
    assert item["database_name"] == "kyc"


@pytest.fixture
def window(monkeypatch, holds):
    from queryhub import auto_approve_requests as aar
    monkeypatch.setattr(admins, "_v2", lambda: True)
    monkeypatch.setattr(admins, "flagged_target_needs_super_admin",
                        lambda pid, req: False)
    return aar


def _window(database):
    return {"max_tier": "ro", "target_server_id": T, "database_name": database,
            "requester_slack_id": REQUESTER}


def test_a_whole_target_window_is_not_for_the_owner_lead(window, holds):
    holds(_approver(excluded=["kyc"]))
    assert not window.can_decide(LEAD_A, _window(None), "example-db")
    assert window.can_decide(LEAD_A, _window("billing"), "example-db")


def test_a_whole_target_window_is_for_an_admin(window, holds):
    holds(_admin_row())
    assert window.can_decide(LEAD_A, _window(None), "example-db")


def test_a_database_window_is_for_its_lead(window, holds):
    holds(_approver(database="kyc"))
    assert window.can_decide(LEAD_A, _window("kyc"), "example-db")
    assert not window.can_decide(LEAD_A, _window(None), "example-db")


# --- owner_approvers.resolve / plan with a fake cursor -----------------------


class WarnCur:
    """Answers the two queries of ownership.warnings: every team has a lead,
    and one hand-made whole-target row is live."""

    def __init__(self):
        self.calls = []
        self._rows = []

    def execute(self, sql, args=()):
        self.calls.append((sql, args))
        if "role_assignment" in sql:
            self._rows = [{"display_name": "Hand Person", "alias": "exc-one"}]
        else:
            self._rows = [{"database_name": None, "display_name": "Owner Team",
                           "alias": "exc-one", "has_lead": True}]

    def fetchall(self):
        return self._rows


def test_a_hand_made_whole_target_row_is_warned():
    cur = WarnCur()
    out = ownership.warnings(cur, T)
    assert out == ["Hand Person approves every database on exc-one through a "
                   "role made on the Roles screen. The database owners do not "
                   "apply to that role."]
    sql, args = cur.calls[-1]
    # Only live, hand-made, whole-target rows with no exclusions, and only
    # on a target that has overrides.
    assert owner_approvers.SOURCE in args and T in args
    for part in ("IS DISTINCT FROM", "ra.all_databases",
                 "cardinality(ra.excluded_databases) = 0",
                 "target_database_team", "revoked_at IS NULL"):
        assert part in sql


class FakeCur:
    """Answers the reads of owner_approvers by the text of the SQL."""

    def __init__(self, owners=(), overrides=(), leads=None, live=()):
        self.owners = list(owners)
        self.overrides = list(overrides)
        self.leads = leads or {}
        self.live = list(live)
        self._rows: list = []

    def execute(self, sql, args=()):
        args = list(args or ())
        if "FROM target_team tt" in sql:
            rows = self.owners
        elif "FROM target_database_team d" in sql and "d.team_id" in sql:
            rows = self.overrides
        elif "FROM target_database_team d" in sql:
            rows = [{"target_id": o["target_id"],
                     "database_name": o["database_name"]}
                    for o in self.overrides]
        elif "FROM team_member m" in sql:
            rows = self.leads.get(args[0], [])
            self._rows = rows
            return
        elif "unnest(" in sql:
            rows = []
        elif "FROM role_assignment" in sql:
            rows = self.live
        else:
            raise AssertionError(f"unexpected SQL: {sql}")
        if args and "target_id = %s" in sql.replace("scope_target_id", "x"):
            rows = [r for r in rows if r["target_id"] == args[-1]]
        self._rows = rows

    def fetchall(self):
        return self._rows


def _owner(team_id, name):
    return {"target_id": T, "team_id": team_id, "alias": "example-db",
            "team_name": name}


def _override(db_name, team_id, name):
    return {"target_id": T, "database_name": db_name, "team_id": team_id,
            "alias": "example-db", "team_name": name}


def _lead(pid, name="Lead"):
    return [{"principal_id": pid, "display_name": name, "enabled": True}]


def _live(rid, pid, database=None, excluded=(), tier="ro"):
    return {"id": rid, "principal_id": pid, "scope_team_id": None,
            "scope_target_id": T, "scope_database_name": database,
            "excluded_databases": list(excluded), "max_tier": tier}


def test_resolve_with_no_override_keeps_the_old_shape():
    cur = FakeCur(owners=[_owner(1, "Alpha")], leads={1: _lead(10)})
    wanted, _, _ = owner_approvers.resolve(cur, T)
    assert wanted == {(10, None, T, None): ()}


def test_resolve_gives_the_override_lead_one_database():
    cur = FakeCur(owners=[_owner(1, "Alpha")],
                  overrides=[_override("kyc", 2, "Beta")],
                  leads={1: _lead(10), 2: _lead(20)})
    wanted, label, _ = owner_approvers.resolve(cur, T)
    assert wanted == {(10, None, T, None): ("kyc",), (20, None, T, "kyc"): ()}
    assert "except kyc" in label[(10, None, T, None)]


def test_an_override_team_without_a_lead_leaves_the_database_to_admins():
    cur = FakeCur(owners=[_owner(1, "Alpha")],
                  overrides=[_override("kyc", 3, "Gamma")],
                  leads={1: _lead(10)})
    wanted, _, notes = owner_approvers.resolve(cur, T)
    # The owner lead still does not get kyc: no fall back to the owner.
    assert wanted == {(10, None, T, None): ("kyc",)}
    assert any("only admins" in n for n in notes)


def test_one_person_leading_both_teams_gets_both_rows():
    cur = FakeCur(owners=[_owner(1, "Alpha")],
                  overrides=[_override("kyc", 2, "Beta"),
                             _override("aml", 2, "Beta")],
                  leads={1: _lead(10), 2: _lead(10)})
    wanted, _, _ = owner_approvers.resolve(cur, T)
    assert wanted == {(10, None, T, None): ("aml", "kyc"),
                      (10, None, T, "aml"): (), (10, None, T, "kyc"): ()}


def test_a_second_run_plans_nothing():
    cur = FakeCur(owners=[_owner(1, "Alpha")],
                  overrides=[_override("kyc", 2, "Beta")],
                  leads={1: _lead(10), 2: _lead(20)},
                  live=[_live(1, 10, excluded=["kyc"]), _live(2, 20, "kyc")])
    p = owner_approvers.plan(cur, owner_approvers.SOURCE, "ro", target_id=T)
    assert (p["add"], p["drop"], p["retier"]) == ([], [], [])


def test_today_rows_with_no_override_plan_nothing():
    """The behaviour-neutral deploy: the live rows have no database and no
    exclusions, and no override exists."""
    cur = FakeCur(owners=[_owner(1, "Alpha")], leads={1: _lead(10)},
                  live=[_live(1, 10)])
    p = owner_approvers.plan(cur, owner_approvers.SOURCE, "ro", target_id=T)
    assert (p["add"], p["drop"], p["retier"]) == ([], [], [])


def test_a_new_override_recreates_the_owner_row_and_adds_one():
    cur = FakeCur(owners=[_owner(1, "Alpha")],
                  overrides=[_override("kyc", 2, "Beta")],
                  leads={1: _lead(10), 2: _lead(20)},
                  live=[_live(1, 10)])
    p = owner_approvers.plan(cur, owner_approvers.SOURCE, "ro", target_id=T)
    assert p["add"] == [(20, None, T, "kyc")]
    assert p["retier"] == [(10, None, T, None)]
    assert p["drop"] == []
    assert p["wanted"][(10, None, T, None)] == ("kyc",)


def test_a_removed_override_drops_its_row_and_recreates_the_owner_row():
    cur = FakeCur(owners=[_owner(1, "Alpha")], leads={1: _lead(10)},
                  live=[_live(1, 10, excluded=["kyc"]), _live(2, 20, "kyc")])
    p = owner_approvers.plan(cur, owner_approvers.SOURCE, "ro", target_id=T)
    assert p["drop"] == [(20, None, T, "kyc")]
    assert p["retier"] == [(10, None, T, None)]
    assert p["add"] == []


class RecordingCur:
    def __init__(self):
        self.calls = []

    def execute(self, sql, args=()):
        self.calls.append((sql, args))


def test_apply_writes_the_database_scope_and_the_exclusions():
    cur = RecordingCur()
    p = {"add": [(20, None, T, "kyc"), (10, None, T, None)], "drop": [],
         "retier": [], "live": {},
         "wanted": {(20, None, T, "kyc"): (), (10, None, T, None): ("kyc",)}}
    owner_approvers.apply(cur, owner_approvers.SOURCE, p, "ro", "")
    inserts = [a for s, a in cur.calls if "INSERT INTO role_assignment" in s]
    # (pid, team, all_teams, target, all_databases, database, excluded, ...)
    assert inserts[0][:7] == (20, None, True, T, False, "kyc", [])
    assert inserts[1][:7] == (10, None, True, T, True, None, ["kyc"])
