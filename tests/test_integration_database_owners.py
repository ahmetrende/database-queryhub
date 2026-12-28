"""Owners per database (migration 229), run against a real database.

The rules live in SQL (two triggers, the unique index, the CHECKs) and in
ownership.py. This file runs both through the route functions:

* the triggers refuse a second owner and an override to the owner team, and
  a target that had two owners before the migration keeps its rows;
* PUT owner, PUT and DELETE of an override, and the approver rows after each;
* rule 5: a new owner deletes only its own team's override;
* rule 4: an override to the owner team is a 409;
* the DM list for a request on an override database names only that lead;
* a fleet plan with no overrides plans nothing.

Every row uses names and ids that no real target, team or person has. Only
those rows are removed. The audit log is append-only, so its rows stay.
"""
import os

import psycopg
import pytest
from fastapi import HTTPException

from queryhub import admins, db, owner_approvers, ownership, teams
from queryhub.web import routes_admin as ra

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.environ.get("QH_RUN_INTEGRATION"),
                       reason="set QH_RUN_INTEGRATION=1 (with a reachable control DB) to run"),
]

ALIASES = ("it-dbown-one", "it-dbown-two", "it-dbown-ath")
TEAMS = ("it-dbown-alpha", "it-dbown-beta", "it-dbown-gamma")
PEOPLE = (("IT DbOwn Lead A", "U0DBOWNA1"), ("IT DbOwn Lead B", "U0DBOWNB1"),
          ("IT DbOwn Admin", "U0DBOWNZ1"), ("IT DbOwn Requester", "U0DBOWNR1"))
CLAIMS = {"sub": "U0DBOWNZ1", "name": "IT DbOwn Admin"}
DATABASES = ("it_app", "it_kyc", "it_aml")


def _wipe():
    t = [r["id"] for r in db.fetch_all(
        "SELECT id FROM target_servers WHERE alias = ANY(%s)", (list(ALIASES),))]
    tm = [r["id"] for r in db.fetch_all(
        "SELECT id FROM team WHERE name = ANY(%s)", (list(TEAMS),))]
    p = [r["id"] for r in db.fetch_all(
        "SELECT id FROM principal WHERE display_name = ANY(%s)",
        ([n for n, _ in PEOPLE],))]
    db.execute("DELETE FROM role_assignment WHERE principal_id = ANY(%s) "
               "   OR scope_target_id = ANY(%s)", (p, t))
    db.execute("DELETE FROM target_database_team WHERE target_id = ANY(%s) "
               "   OR team_id = ANY(%s)", (t, tm))
    db.execute("DELETE FROM target_team WHERE target_id = ANY(%s) "
               "   OR team_id = ANY(%s)", (t, tm))
    # Ownership gives the team an RO grant (migration 236). Its revoked row
    # still points at the team and the target, so remove it too.
    db.execute("DELETE FROM access_grant WHERE owner_derived "
               "  AND (target_id = ANY(%s) OR team_id = ANY(%s))", (t, tm))
    db.execute("DELETE FROM schema_tables WHERE target_server_id = ANY(%s)", (t,))
    db.execute("DELETE FROM team_member WHERE team_id = ANY(%s)", (tm,))
    db.execute("DELETE FROM principal_identity WHERE principal_id = ANY(%s)", (p,))
    db.execute("DELETE FROM principal WHERE id = ANY(%s)", (p,))
    db.execute("DELETE FROM team WHERE id = ANY(%s)", (tm,))
    db.execute("DELETE FROM target_servers WHERE id = ANY(%s)", (t,))


@pytest.fixture
def world(monkeypatch):
    """Three targets with three catalog databases each, three teams (gamma
    has no lead), two leads, a requester and the admin who makes the changes.

    The first two targets are PostgreSQL, because an override needs an
    engine where a database is an isolation boundary. Their credentials are
    placeholders: nothing connects to them. The third is Athena, where an
    override is refused."""
    _wipe()
    monkeypatch.setattr(ra.admin, "require_admin",
                        lambda claims, scope, **kw: claims["sub"])
    with db.transaction() as cur:
        cur.execute(
            "INSERT INTO target_servers (alias, host, default_database, engine, "
            "  username, password_encrypted, enabled) "
            "VALUES (%s,'dbown1.example.internal','d','postgres',"
            "        'it_placeholder','it-not-a-ciphertext',true),"
            "       (%s,'dbown2.example.internal','d','postgres',"
            "        'it_placeholder','it-not-a-ciphertext',true),"
            "       (%s,'dbown3.example.internal','d','athena',NULL,NULL,true) "
            "RETURNING id, alias",
            ALIASES)
        t = {r["alias"]: r["id"] for r in cur.fetchall()}
        for tid in t.values():
            for d in DATABASES:
                cur.execute("INSERT INTO schema_tables (target_server_id, database_name, "
                            "  schema_name, table_name, relkind) "
                            "VALUES (%s, %s, 'public', 'it_t', 'table')", (tid, d))
        cur.execute("INSERT INTO team (name, display_name) VALUES "
                    "(%s,'IT DbOwn Alpha'),(%s,'IT DbOwn Beta'),(%s,'IT DbOwn Gamma') "
                    "RETURNING id, name", TEAMS)
        tm = {r["name"]: r["id"] for r in cur.fetchall()}
        p = {}
        for name, sid in PEOPLE:
            cur.execute("INSERT INTO principal (kind, display_name, enabled) "
                        "VALUES ('person', %s, true) RETURNING id", (name,))
            p[name] = cur.fetchone()["id"]
            cur.execute("INSERT INTO principal_identity (principal_id, provider, external_id) "
                        "VALUES (%s, 'slack', %s)", (p[name], sid))
        cur.execute("INSERT INTO team_member (team_id, principal_id, is_lead) "
                    "VALUES (%s,%s,true),(%s,%s,true)",
                    (tm["it-dbown-alpha"], p["IT DbOwn Lead A"],
                     tm["it-dbown-beta"], p["IT DbOwn Lead B"]))
    yield {"t": t, "tm": tm, "p": p}
    _wipe()


def _status(fn, *args):
    with pytest.raises(HTTPException) as e:
        fn(*args)
    return e.value.status_code, str(e.value.detail)


def _rows(target_id):
    return db.fetch_all(
        "SELECT p.display_name AS name, ra.scope_database_name AS db, "
        "       ra.excluded_databases AS excl "
        "  FROM role_assignment ra JOIN principal p ON p.id = ra.principal_id "
        " WHERE ra.role = 'approver' AND ra.scope_target_id = %s "
        "   AND ra.revoked_at IS NULL AND NOT ra.is_deleted "
        " ORDER BY p.display_name, ra.scope_database_name NULLS FIRST",
        (target_id,))


def _shape(target_id):
    return [(r["name"], r["db"], sorted(r["excl"] or [])) for r in _rows(target_id)]


def _owner(team_id):
    return ra.admin_connection_owner_set("it-dbown-one", ra.OwnerSetIn(teamId=team_id),
                                         CLAIMS)


def _override(db_name, team_id):
    return ra.admin_database_owner_set("it-dbown-one", db_name,
                                       ra.OwnerIn(teamId=team_id), CLAIMS)


# --- the triggers --------------------------------------------------------------


def test_the_trigger_refuses_a_second_owner(world):
    t, tm = world["t"], world["tm"]
    db.execute("INSERT INTO target_team (target_id, team_id) VALUES (%s,%s)",
               (t["it-dbown-two"], tm["it-dbown-alpha"]))
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute("INSERT INTO target_team (target_id, team_id) VALUES (%s,%s)",
                   (t["it-dbown-two"], tm["it-dbown-beta"]))


def test_the_trigger_refuses_an_override_to_the_owner_team(world):
    t, tm = world["t"], world["tm"]
    db.execute("INSERT INTO target_team (target_id, team_id) VALUES (%s,%s)",
               (t["it-dbown-two"], tm["it-dbown-alpha"]))
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute("INSERT INTO target_database_team (target_id, database_name, team_id) "
                   "VALUES (%s,'it_kyc',%s)", (t["it-dbown-two"], tm["it-dbown-alpha"]))


def test_the_trigger_refuses_an_owner_that_has_an_override(world):
    t, tm = world["t"], world["tm"]
    db.execute("INSERT INTO target_database_team (target_id, database_name, team_id) "
               "VALUES (%s,'it_kyc',%s)", (t["it-dbown-two"], tm["it-dbown-beta"]))
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute("INSERT INTO target_team (target_id, team_id) VALUES (%s,%s)",
                   (t["it-dbown-two"], tm["it-dbown-beta"]))


def _stage_two_owners(cur, t, tm):
    """Insert two owner teams for one target with the guard trigger off. The
    trigger is turned back on even when the insert fails.

    The owner-access trigger (migration 236) is deferred, and ALTER TABLE
    refuses a table with pending trigger events. IMMEDIATE runs it at the
    end of the INSERT instead."""
    cur.execute("SET CONSTRAINTS target_team_owner_access IMMEDIATE")
    cur.execute("ALTER TABLE target_team DISABLE TRIGGER target_team_guard")
    try:
        cur.execute("INSERT INTO target_team (target_id, team_id, source) "
                    "VALUES (%s,%s,'it-sync'),(%s,%s,'it-sync')",
                    (t["it-dbown-two"], tm["it-dbown-alpha"],
                     t["it-dbown-two"], tm["it-dbown-beta"]))
    finally:
        cur.execute("ALTER TABLE target_team ENABLE TRIGGER target_team_guard")


def _stage_as_table_owner(t, tm):
    """ALTER TABLE needs the table owner. CI runs this suite a second time as
    a runtime login that does not own the table, so the rows are staged
    through the superuser in QH_TARGET_ADMIN_DSN when it is set. Without it,
    the control login is the superuser (the first CI pass, local runs)."""
    dsn = os.environ.get("QH_TARGET_ADMIN_DSN")
    if dsn:
        with psycopg.connect(dsn, autocommit=True, connect_timeout=10) as conn:
            _stage_two_owners(conn.cursor(), t, tm)
    else:
        with db.transaction() as cur:
            _stage_two_owners(cur, t, tm)


def test_a_two_owner_target_from_before_keeps_its_rows(world):
    """Rows written before the trigger stay. Here the trigger is skipped for
    one insert, as the migration found three such targets live."""
    t, tm = world["t"], world["tm"]
    _stage_as_table_owner(t, tm)
    # An update that keeps the target and the team still works.
    db.execute("UPDATE target_team SET source = 'it-sync-2' WHERE target_id = %s",
               (t["it-dbown-two"],))
    n = db.fetch_one("SELECT count(*) AS n FROM target_team WHERE target_id = %s",
                     (t["it-dbown-two"],))["n"]
    assert n == 2


# --- the routes -----------------------------------------------------------------


def test_put_owner_then_an_override_splits_the_approvers(world):
    t, tm = world["t"], world["tm"]
    r = _owner(tm["it-dbown-alpha"])
    assert r["changed"]["approversAdded"] == ["IT DbOwn Lead A"]
    assert _shape(t["it-dbown-one"]) == [("IT DbOwn Lead A", None, [])]

    r = _override("it_kyc", tm["it-dbown-beta"])
    assert r["changed"]["approversAdded"] == ["IT DbOwn Lead B"]
    assert r["changed"]["approversChanged"] == ["IT DbOwn Lead A"]
    assert r["databaseOwners"][0]["database"] == "it_kyc"
    assert r["databaseOwners"][0]["team"]["leads"] == ["IT DbOwn Lead B"]
    assert _shape(t["it-dbown-one"]) == [("IT DbOwn Lead A", None, ["it_kyc"]),
                                         ("IT DbOwn Lead B", "it_kyc", [])]
    audit = db.fetch_one("SELECT details FROM audit_log WHERE action = 'database_owner_set' "
                         " AND details->>'target' = 'it-dbown-one' ORDER BY id DESC LIMIT 1")
    assert audit["details"]["database"] == "it_kyc"

    r = ra.admin_database_owner_remove("it-dbown-one", "it_kyc", CLAIMS)
    assert r["changed"]["approversRevoked"] == ["IT DbOwn Lead B"]
    assert _shape(t["it-dbown-one"]) == [("IT DbOwn Lead A", None, [])]


def test_the_owner_names_that_a_service_reads(world):
    """A team name and no lead. Two hand-made owners from before the
    migration give no owner, because a reader must not pick one."""
    t, tm = world["t"], world["tm"]
    _owner(tm["it-dbown-alpha"])
    _override("it_kyc", tm["it-dbown-beta"])
    _stage_as_table_owner(t, tm)
    got = ownership.owner_names()
    assert got[t["it-dbown-one"]] == {
        "owner": {"name": "it-dbown-alpha", "displayName": "IT DbOwn Alpha"},
        "databases": [{"database": "it_kyc", "team": {
            "name": "it-dbown-beta", "displayName": "IT DbOwn Beta"}}]}
    assert got[t["it-dbown-two"]]["owner"] is None


def test_the_same_owner_again_changes_nothing(world):
    tm = world["tm"]
    _owner(tm["it-dbown-alpha"])
    r = _owner(tm["it-dbown-alpha"])
    assert r["changed"]["approversAdded"] == [] and r["changed"]["approversRevoked"] == []


def test_an_override_to_the_owner_team_is_409(world):
    tm = world["tm"]
    _owner(tm["it-dbown-alpha"])
    code, msg = _status(ra.admin_database_owner_set, "it-dbown-one", "it_kyc",
                        ra.OwnerIn(teamId=tm["it-dbown-alpha"]), CLAIMS)
    assert code == 409 and "already belongs to the owner" in msg


def test_an_override_outside_the_catalog_is_404(world):
    code, _ = _status(ra.admin_database_owner_set, "it-dbown-one", "it_nope",
                      ra.OwnerIn(teamId=world["tm"]["it-dbown-beta"]), CLAIMS)
    assert code == 404
    code, _ = _status(ra.admin_database_owner_remove, "it-dbown-one", "it_kyc", CLAIMS)
    assert code == 404


def test_a_new_owner_deletes_only_its_own_override(world):
    t, tm = world["t"], world["tm"]
    _owner(tm["it-dbown-alpha"])
    _override("it_kyc", tm["it-dbown-beta"])
    _override("it_aml", tm["it-dbown-gamma"])
    r = _owner(tm["it-dbown-beta"])
    assert r["changed"]["overridesRemoved"] == ["it_kyc"]
    assert [o["database"] for o in r["databaseOwners"]] == ["it_aml"]
    # Beta owns the target now. aml stays Gamma's, and Gamma has no lead, so
    # only admins approve it: it is excluded, and nobody has a row for it.
    assert _shape(t["it-dbown-one"]) == [("IT DbOwn Lead B", None, ["it_aml"])]
    assert any("IT DbOwn Gamma has no lead" in w for w in r["changed"]["warnings"])


def test_clearing_the_owner_keeps_the_overrides(world):
    t, tm = world["t"], world["tm"]
    _owner(tm["it-dbown-alpha"])
    _override("it_kyc", tm["it-dbown-beta"])
    r = _owner(None)
    assert r["owners"] == []
    assert [o["database"] for o in r["databaseOwners"]] == ["it_kyc"]
    assert _shape(t["it-dbown-one"]) == [("IT DbOwn Lead B", "it_kyc", [])]


def test_the_legacy_post_refuses_a_second_owner(world):
    tm = world["tm"]
    _owner(tm["it-dbown-alpha"])
    code, msg = _status(ra.admin_connection_owner_add, "it-dbown-one",
                        ra.OwnerIn(teamId=tm["it-dbown-beta"]), CLAIMS)
    assert code == 409 and "one owner team" in msg


def test_a_synced_owner_is_409_on_put(world):
    t, tm = world["t"], world["tm"]
    db.execute("INSERT INTO target_team (target_id, team_id, source) "
               "VALUES (%s,%s,'it-sync')", (t["it-dbown-one"], tm["it-dbown-alpha"]))
    code, msg = _status(ra.admin_connection_owner_set, "it-dbown-one",
                        ra.OwnerSetIn(teamId=tm["it-dbown-beta"]), CLAIMS)
    assert code == 409 and "it-sync" in msg


def test_a_synced_same_team_override_blocks_the_new_owner(world):
    """Rule 5 deletes same-team overrides. A synced one is not deleted: the
    owner change is refused, and nothing changes."""
    t, tm = world["t"], world["tm"]
    _owner(tm["it-dbown-alpha"])
    db.execute("INSERT INTO target_database_team (target_id, database_name, team_id, source) "
               "VALUES (%s,'it_kyc',%s,'it-sync')", (t["it-dbown-one"], tm["it-dbown-beta"]))
    code, msg = _status(ra.admin_connection_owner_set, "it-dbown-one",
                        ra.OwnerSetIn(teamId=tm["it-dbown-beta"]), CLAIMS)
    assert code == 409 and "it-sync" in msg and "it_kyc" in msg
    owners = db.fetch_all("SELECT team_id FROM target_team WHERE target_id = %s",
                          (t["it-dbown-one"],))
    assert [r["team_id"] for r in owners] == [tm["it-dbown-alpha"]]
    left = db.fetch_all("SELECT database_name, source FROM target_database_team "
                        " WHERE target_id = %s", (t["it-dbown-one"],))
    assert [(r["database_name"], r["source"]) for r in left] == [("it_kyc", "it-sync")]


def test_an_override_on_athena_is_refused(world):
    """On Athena a two-part name reaches another database, so an override
    there could be bypassed. The route says 409 and the trigger refuses it."""
    t, tm = world["t"], world["tm"]
    code, msg = _status(ra.admin_database_owner_set, "it-dbown-ath", "it_kyc",
                        ra.OwnerIn(teamId=tm["it-dbown-beta"]), CLAIMS)
    assert code == 409 and "runs on athena" in msg
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute("INSERT INTO target_database_team (target_id, database_name, team_id) "
                   "VALUES (%s,'it_kyc',%s)", (t["it-dbown-ath"], tm["it-dbown-beta"]))
    n = db.fetch_one("SELECT count(*) AS n FROM target_database_team WHERE target_id = %s",
                     (t["it-dbown-ath"],))["n"]
    assert n == 0


def test_a_hand_made_whole_target_row_is_warned(world):
    """A role made on the Roles screen for the whole target keeps every
    database. The reconcile leaves it, so the owner change warns about it."""
    t, tm, p = world["t"], world["tm"], world["p"]
    _owner(tm["it-dbown-alpha"])
    db.execute(
        "INSERT INTO role_assignment (principal_id, role, scope_team_id, all_teams, "
        "  scope_target_id, all_targets, max_tier, any_tier, reason) "
        "VALUES (%s,'approver',NULL,TRUE,%s,FALSE,'ro',FALSE,'it hand-made role')",
        (p["IT DbOwn Requester"], t["it-dbown-one"]))
    r = _override("it_kyc", tm["it-dbown-beta"])
    want = ("IT DbOwn Requester approves every database on it-dbown-one through "
            "a role made on the Roles screen. The database owners do not apply "
            "to that role.")
    assert want in r["changed"]["warnings"]
    # The lead rows still follow the model. The hand-made row is left as is.
    assert ("IT DbOwn Requester", None, []) in _shape(t["it-dbown-one"])
    assert ("IT DbOwn Lead A", None, ["it_kyc"]) in _shape(t["it-dbown-one"])
    # Without an override there is nothing to warn about.
    ra.admin_database_owner_remove("it-dbown-one", "it_kyc", CLAIMS)
    with db.transaction() as cur:
        assert not [w for w in ownership.warnings(cur, t["it-dbown-one"])
                    if "Roles screen" in w]


# --- routing ----------------------------------------------------------------------


def test_notify_list_follows_the_database(world, monkeypatch):
    t, tm = world["t"], world["tm"]
    monkeypatch.setattr(teams, "use_v2", lambda: True)
    _owner(tm["it-dbown-alpha"])
    _override("it_kyc", tm["it-dbown-beta"])

    def ids(database):
        return {p["slack_user_id"] for p in admins.notify_list({
            "requester_slack_id": "U0DBOWNR1", "target_server_id": t["it-dbown-one"],
            "database_name": database, "required_tier": "ro", "query": "select 1"})}

    kyc, app, whole = ids("it_kyc"), ids("it_app"), ids(None)
    assert "U0DBOWNB1" in kyc and "U0DBOWNA1" not in kyc
    assert "U0DBOWNA1" in app and "U0DBOWNB1" not in app
    # A request for the whole target: no lead. Admins only.
    assert "U0DBOWNA1" not in whole and "U0DBOWNB1" not in whole


def test_a_fleet_plan_with_no_overrides_plans_nothing_new(world):
    tm = world["tm"]
    _owner(tm["it-dbown-alpha"])
    mine = set(world["t"].values())
    with db.transaction() as cur:
        tier = owner_approvers.ceiling(cur)
        p = owner_approvers.plan(cur, owner_approvers.SOURCE, tier)
        assert not [k for k in p["add"] + p["drop"] + p["retier"] if k[2] in mine]
        cur.connection.rollback()
