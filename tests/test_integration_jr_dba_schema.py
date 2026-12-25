"""The schema of the Jr DBA level (migration 240), against a real database.

The database keeps the rules that no code path may break:

- the level sits only on a permanent, DDL-capped admin row, so code that does
  not know the column sees a capped admin
- `free_for_jr` never sits on a super-admin-only target or on an engine other
  than PostgreSQL, and it does not follow an alias to another host
- one person has at most one open emergency session, for at most two hours

Every row uses names that no real person or target has.
"""
import os

import psycopg
import pytest

from queryhub import db

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.environ.get("QH_RUN_INTEGRATION"),
                       reason="set QH_RUN_INTEGRATION=1 (with a reachable control DB) to run"),
]

ALIAS = "it-jr-schema-target"
SID = "U0ITJRSCH1"
NAME = "IT Jr Schema"


def _wipe():
    with db.transaction() as cur:
        cur.execute("SET LOCAL app.auth_dm_suppress = 'on'")
        cur.execute("DELETE FROM jr_event_outbox WHERE principal_id = %s", (SID,))
        cur.execute("DELETE FROM emergency_session WHERE principal_id = %s", (SID,))
        cur.execute("SELECT id FROM principal WHERE display_name = %s", (NAME,))
        pids = [r["id"] for r in cur.fetchall()]
        for table, col in (("role_assignment", "principal_id"),
                           ("principal_identity", "principal_id"),
                           ("principal", "id")):
            cur.execute(f"DELETE FROM {table} WHERE {col} = ANY(%s)", (pids,))
        cur.execute("DELETE FROM target_servers WHERE alias = %s", (ALIAS,))


@pytest.fixture
def world():
    _wipe()
    with db.transaction() as cur:
        cur.execute("SET LOCAL app.auth_dm_suppress = 'on'")
        cur.execute("INSERT INTO principal (kind, display_name, enabled) "
                    "VALUES ('person', %s, true) RETURNING id", (NAME,))
        pid = cur.fetchone()["id"]
        cur.execute("INSERT INTO target_servers (alias, host, port, default_database, "
                    " username, password_encrypted, engine, enabled) "
                    "VALUES (%s, 'a.example.internal', 5432, 'd', 'u', 'unused', "
                    " 'postgres', true) RETURNING id", (ALIAS,))
        tid = cur.fetchone()["id"]
    yield {"pid": pid, "tid": tid}
    _wipe()


def _role(pid, **over):
    row = {"role": "admin", "max_tier": "ddl", "any_tier": False,
           "valid_until": None, "level": "jr_dba", **over}
    with db.transaction() as cur:
        cur.execute("SET LOCAL app.auth_dm_suppress = 'on'")
        cur.execute(
            "INSERT INTO role_assignment (principal_id, role, all_teams, all_targets, "
            " max_tier, any_tier, valid_until, level) "
            "VALUES (%s, %s, TRUE, TRUE, %s, %s, %s, %s)",
            (pid, row["role"], row["max_tier"], row["any_tier"],
             row["valid_until"], row["level"]))


def test_the_level_sits_on_a_ddl_capped_admin(world):
    _role(world["pid"])


@pytest.mark.parametrize("over", [
    {"max_tier": None, "any_tier": True},      # a super-admin row
    {"max_tier": "rw"},
    {"max_tier": "ro"},
    {"role": "approver"},
    {"valid_until": "2099-01-01T00:00:00Z"},   # a temporary admin
    {"level": "sr_dba"},
])
def test_the_level_is_refused_on_every_other_row(world, over):
    with pytest.raises(psycopg.errors.CheckViolation):
        _role(world["pid"], **over)


def test_a_jr_row_cannot_become_a_super_admin_row_with_the_level(world):
    _role(world["pid"])
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute("UPDATE role_assignment SET any_tier = TRUE, max_tier = NULL "
                   " WHERE principal_id = %s", (world["pid"],))


def _flag(tid):
    return db.fetch_one("SELECT free_for_jr FROM target_servers WHERE id = %s",
                        (tid,))["free_for_jr"]


def test_the_flag_is_off_by_default(world):
    assert _flag(world["tid"]) is False


def test_the_flag_needs_a_postgres_target(world):
    db.execute("UPDATE target_servers SET engine = 'mssql' WHERE id = %s", (world["tid"],))
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute("UPDATE target_servers SET free_for_jr = TRUE WHERE id = %s",
                   (world["tid"],))


def test_the_flag_is_refused_on_a_super_admin_only_target(world):
    db.execute("UPDATE target_servers SET super_admin_only = TRUE WHERE id = %s",
               (world["tid"],))
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute("UPDATE target_servers SET free_for_jr = TRUE WHERE id = %s",
                   (world["tid"],))


@pytest.mark.parametrize("change", [
    "host = 'b.example.internal'",
    "port = 6432",
    "engine = 'mssql'",
    "super_admin_only = TRUE",
    "super_ddl_role = 'it_other_role'",
])
def test_the_flag_clears_itself_when_the_server_changes(world, change):
    db.execute("UPDATE target_servers SET free_for_jr = TRUE WHERE id = %s", (world["tid"],))
    assert _flag(world["tid"]) is True
    db.execute(f"UPDATE target_servers SET {change} WHERE id = %s", (world["tid"],))
    assert _flag(world["tid"]) is False


def test_the_flag_cannot_ride_on_a_host_change(world):
    db.execute("UPDATE target_servers SET host = 'c.example.internal', free_for_jr = TRUE "
               " WHERE id = %s", (world["tid"],))
    assert _flag(world["tid"]) is False


def test_the_flag_stays_when_something_else_changes(world):
    db.execute("UPDATE target_servers SET free_for_jr = TRUE WHERE id = %s", (world["tid"],))
    db.execute("UPDATE target_servers SET notes = 'x', host = host WHERE id = %s",
               (world["tid"],))
    assert _flag(world["tid"]) is True


def _open(reason="the primary is down and nobody answers", hours=1, extended=False):
    return db.fetch_one(
        "INSERT INTO emergency_session (principal_id, reason, ends_at, extended_at, "
        " extension_reason) VALUES (%s, %s, NOW() + make_interval(hours => %s), "
        " CASE WHEN %s THEN NOW() END, CASE WHEN %s THEN %s END) RETURNING id",
        (SID, reason, hours, extended, extended, reason))["id"]


def test_one_open_emergency_session_per_person(world):
    first = _open()
    with pytest.raises(psycopg.errors.UniqueViolation):
        _open()
    db.execute("UPDATE emergency_session SET closed_at = NOW(), close_reason = 'person' "
               " WHERE id = %s", (first,))
    _open()


@pytest.mark.parametrize("kw", [
    {"reason": "short"},
    {"reason": " " * 30},
    {"hours": 2},                       # two hours need an extension
    {"hours": 3, "extended": True},     # and never more than two
])
def test_an_emergency_session_has_a_reason_and_a_short_life(world, kw):
    with pytest.raises(psycopg.errors.CheckViolation):
        _open(**kw)


def test_an_extended_session_lives_two_hours(world):
    _open(hours=2, extended=True)


def test_a_request_records_its_basis(world):
    cols = {r["column_name"] for r in db.fetch_all(
        "SELECT column_name FROM information_schema.columns "
        " WHERE table_name = 'requests' AND column_name IN "
        " ('emergency_id', 'jr_basis', 'unmask_approved_by')")}
    assert cols == {"emergency_id", "jr_basis", "unmask_approved_by"}


def test_emergency_mode_ships_off():
    row = db.fetch_one("SELECT value FROM bot_config WHERE key = 'emergency_mode_enabled'")
    assert row and row["value"] == "off"
