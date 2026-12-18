"""Ownership gives read access (migration 236), run against a real database.

* a new connection owner gets one RO team grant on every database, and an
  audit row;
* "set the owner" (delete and insert in one transaction) keeps that grant;
* removing the owner revokes only the grant that ownership gave;
* a hand-made RO grant that is the same is not doubled and is not revoked;
* a database owner gets RO on that one database;
* a member of the owner team resolves to RO.

Every row uses names and ids that no real target, team or person has. Only
those rows are removed. The audit log is append-only, so its rows stay.
"""
import os

import pytest

from queryhub import access, db

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.environ.get("QH_RUN_INTEGRATION"),
                       reason="set QH_RUN_INTEGRATION=1 (with a reachable control DB) to run"),
]

ALIAS = "it-ownro-one"
TEAMS = ("it-ownro-alpha", "it-ownro-beta")
PERSON = ("IT OwnRo Member", "U0OWNROM1")


def _wipe():
    t = [r["id"] for r in db.fetch_all(
        "SELECT id FROM target_servers WHERE alias = %s", (ALIAS,))]
    tm = [r["id"] for r in db.fetch_all(
        "SELECT id FROM team WHERE name = ANY(%s)", (list(TEAMS),))]
    p = [r["id"] for r in db.fetch_all(
        "SELECT id FROM principal WHERE display_name = %s", (PERSON[0],))]
    db.execute("DELETE FROM target_database_team WHERE target_id = ANY(%s) "
               "   OR team_id = ANY(%s)", (t, tm))
    db.execute("DELETE FROM target_team WHERE target_id = ANY(%s) "
               "   OR team_id = ANY(%s)", (t, tm))
    db.execute("DELETE FROM access_grant WHERE target_id = ANY(%s) "
               "   OR team_id = ANY(%s)", (t, tm))
    db.execute("DELETE FROM team_member WHERE team_id = ANY(%s)", (tm,))
    db.execute("DELETE FROM principal_identity WHERE principal_id = ANY(%s)", (p,))
    db.execute("DELETE FROM principal WHERE id = ANY(%s)", (p,))
    db.execute("DELETE FROM team WHERE id = ANY(%s)", (tm,))
    db.execute("DELETE FROM target_servers WHERE id = ANY(%s)", (t,))


@pytest.fixture
def world():
    _wipe()
    with db.transaction() as cur:
        cur.execute(
            "INSERT INTO target_servers (alias, host, default_database, engine, "
            "  username, password_encrypted, enabled) "
            "VALUES (%s,'ownro1.example.internal','app','postgres',"
            "        'it_placeholder','it-not-a-ciphertext',true) RETURNING id",
            (ALIAS,))
        tid = cur.fetchone()["id"]
        cur.execute("INSERT INTO team (name, display_name) VALUES "
                    "(%s,'IT OwnRo Alpha'),(%s,'IT OwnRo Beta') RETURNING id, name", TEAMS)
        tm = {r["name"]: r["id"] for r in cur.fetchall()}
        cur.execute("INSERT INTO principal (kind, display_name, enabled) "
                    "VALUES ('person', %s, true) RETURNING id", (PERSON[0],))
        pid = cur.fetchone()["id"]
        cur.execute("INSERT INTO principal_identity (principal_id, provider, external_id) "
                    "VALUES (%s, 'slack', %s)", (pid, PERSON[1]))
        cur.execute("INSERT INTO team_member (team_id, principal_id) VALUES (%s, %s)",
                    (tm["it-ownro-alpha"], pid))
    yield {"tid": tid, "a": tm["it-ownro-alpha"], "b": tm["it-ownro-beta"]}
    _wipe()


def _grants(tid, team, live=True):
    return db.fetch_all(
        "SELECT id, database_name, all_databases, tier, auto_approve, owner_derived "
        "  FROM access_grant WHERE target_id = %s AND team_id = %s AND NOT is_deleted "
        + ("AND revoked_at IS NULL " if live else "AND revoked_at IS NOT NULL ")
        + "ORDER BY id", (tid, team))


def _audit(action, grant_id):
    return db.fetch_one(
        "SELECT count(*) AS n FROM audit_log WHERE action = %s "
        "   AND (details->>'grantId' = %s OR details->'grantIds' @> to_jsonb(%s::bigint))",
        (action, str(grant_id), grant_id))["n"]


def _own(tid, team):
    db.execute("INSERT INTO target_team (target_id, team_id) VALUES (%s, %s)", (tid, team))


def test_a_new_owner_gets_ro_on_every_database(world):
    _own(world["tid"], world["a"])
    rows = _grants(world["tid"], world["a"])
    assert len(rows) == 1
    g = rows[0]
    assert (g["tier"], g["all_databases"], g["database_name"], g["auto_approve"],
            g["owner_derived"]) == ("ro", True, None, False, True)
    assert _audit("owner_access_granted", g["id"]) == 1
    assert access.resolve(PERSON[1], world["tid"], "app")["tier"] == "ro"


def test_setting_the_same_owner_again_keeps_the_grant(world):
    _own(world["tid"], world["a"])
    before = _grants(world["tid"], world["a"])[0]["id"]
    with db.transaction() as cur:
        cur.execute("DELETE FROM target_team WHERE target_id = %s", (world["tid"],))
        cur.execute("INSERT INTO target_team (target_id, team_id) VALUES (%s, %s)",
                    (world["tid"], world["a"]))
    assert [r["id"] for r in _grants(world["tid"], world["a"])] == [before]
    assert _grants(world["tid"], world["a"], live=False) == []


def test_a_new_owner_moves_the_grant(world):
    _own(world["tid"], world["a"])
    old = _grants(world["tid"], world["a"])[0]["id"]
    with db.transaction() as cur:
        cur.execute("DELETE FROM target_team WHERE target_id = %s", (world["tid"],))
        cur.execute("INSERT INTO target_team (target_id, team_id) VALUES (%s, %s)",
                    (world["tid"], world["b"]))
    assert _grants(world["tid"], world["a"]) == []
    assert [r["id"] for r in _grants(world["tid"], world["a"], live=False)] == [old]
    assert _audit("owner_access_revoked", old) == 1
    assert len(_grants(world["tid"], world["b"])) == 1
    assert access.resolve(PERSON[1], world["tid"], "app") is None


def test_a_hand_made_grant_is_not_doubled_or_revoked(world):
    db.execute("INSERT INTO access_grant (team_id, target_id, all_databases, tier) "
               "VALUES (%s, %s, true, 'ro')", (world["a"], world["tid"]))
    _own(world["tid"], world["a"])
    rows = _grants(world["tid"], world["a"])
    assert [r["owner_derived"] for r in rows] == [False]
    db.execute("DELETE FROM target_team WHERE target_id = %s", (world["tid"],))
    assert [r["owner_derived"] for r in _grants(world["tid"], world["a"])] == [False]


def test_a_database_owner_gets_ro_on_that_database_only(world):
    _own(world["tid"], world["a"])
    db.execute("INSERT INTO target_database_team (target_id, database_name, team_id) "
               "VALUES (%s, 'kyc', %s)", (world["tid"], world["b"]))
    rows = _grants(world["tid"], world["b"])
    assert [(r["database_name"], r["all_databases"], r["owner_derived"]) for r in rows] \
        == [("kyc", False, True)]
    db.execute("DELETE FROM target_database_team WHERE target_id = %s", (world["tid"],))
    assert _grants(world["tid"], world["b"]) == []
    assert len(_grants(world["tid"], world["a"])) == 1
