"""scripts/jr_dba_admin.py against a real database, with the mirror trigger on."""
import importlib.util
import os
from pathlib import Path

import pytest

from queryhub import access, db, jr_dba
from test_integration_jr_dba_rules import FREE, PROD, world  # noqa: F401

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.environ.get("QH_RUN_INTEGRATION"),
                       reason="set QH_RUN_INTEGRATION=1 (with a reachable control DB) to run"),
]
_spec = importlib.util.spec_from_file_location(
    "jr_dba_admin", Path(__file__).resolve().parents[1] / "scripts" / "jr_dba_admin.py")
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)

WHO = "U0ITJRS001"


def _wipe():
    with db.transaction() as cur:
        cur.execute("SET LOCAL app.auth_dm_suppress = 'on'")
        cur.execute("DELETE FROM admins WHERE slack_user_id = %s", (WHO,))
        cur.execute("SELECT principal_id AS id FROM principal_identity WHERE external_id = %s",
                    (WHO,))
        ids = [r["id"] for r in cur.fetchall()]
        for table, col in (("role_assignment", "principal_id"),
                           ("principal_identity", "principal_id"), ("principal", "id")):
            cur.execute(f"DELETE FROM {table} WHERE {col} = ANY(%s)", (ids,))
        cur.execute("DELETE FROM jr_event_outbox WHERE principal_id = 'SYSTEM'")


@pytest.fixture
def person(world):  # noqa: F811
    _wipe()
    db.execute("INSERT INTO admins (slack_user_id, name, enabled, can_grant) "
               "VALUES (%s, 'IT Script', TRUE, TRUE)", (WHO,))
    assert access.is_super_admin(WHO), "the mirror did not write a super-admin"
    yield WHO
    _wipe()


def _run(*a):
    return script.main([*a, "--actor", "U0ITACTOR1"])


def test_a_super_admin_becomes_a_jr_dba_and_stays_one(person):
    assert _run("level", "set", person) == 0
    assert access.is_super_admin(person), "a dry run changed the role"
    assert _run("level", "set", person, "--apply") == 0
    assert jr_dba.is_jr(person) and not access.is_super_admin(person)
    assert [r["role"] for r in access.roles(person)] == ["admin"]
    # A later change of the legacy row keeps the level.
    db.execute("UPDATE admins SET name = 'IT Script 2' WHERE slack_user_id = %s", (person,))
    assert jr_dba.is_jr(person)
    # A revoked role never comes back as a super-admin.
    db.execute("UPDATE admins SET enabled = FALSE WHERE slack_user_id = %s", (person,))
    db.execute("UPDATE admins SET enabled = TRUE WHERE slack_user_id = %s", (person,))
    assert not access.is_super_admin(person)


def test_the_level_and_the_role_end_together(person):
    _run("level", "set", person, "--apply")
    assert _run("level", "clear", person, "--apply") == 0
    assert not jr_dba.is_jr(person) and not access.is_admin(person)


def test_clear_can_keep_the_admin_role(person):
    _run("level", "set", person, "--apply")
    assert _run("level", "clear", person, "--keep-admin", "--apply") == 0
    assert not jr_dba.is_jr(person)
    assert access.is_admin(person) and not access.is_super_admin(person)


def test_a_second_account_is_not_forgotten(person, capsys):
    other = "local:it.script"
    db.execute("INSERT INTO admins (slack_user_id, name, enabled) VALUES (%s, 'it script', TRUE)",
               (other,))
    try:
        assert _run("level", "set", person, "--apply") == 1
        assert other in capsys.readouterr().err and access.is_super_admin(person)
        assert _run("level", "set", person, other, "--apply") == 0
        assert jr_dba.is_jr(person) and jr_dba.is_jr(other)
    finally:
        db.execute("DELETE FROM admins WHERE slack_user_id = %s", (other,))


def test_an_account_with_a_role_and_no_legacy_row(person, capsys):
    """A local account got its role in the new model only."""
    other = "local:it.role.only"
    with db.transaction() as cur:
        cur.execute("INSERT INTO principal (kind, display_name, enabled) "
                    "VALUES ('person', 'IT SCRIPT', TRUE) RETURNING id")
        pid = cur.fetchone()["id"]
        cur.execute("INSERT INTO principal_identity (principal_id, provider, external_id) "
                    "VALUES (%s, 'slack', %s)", (pid, other))
        for role, tier in (("admin", "ddl"), ("granter", None)):
            cur.execute("INSERT INTO role_assignment (principal_id, role, all_teams, "
                        " all_targets, max_tier, any_tier) VALUES (%s, %s, TRUE, TRUE, %s, %s)",
                        (pid, role, tier, tier is None))
    try:
        assert _run("level", "set", person, "--apply") == 1
        assert other in capsys.readouterr().err and not jr_dba.is_jr(person)
        assert _run("level", "set", person, other, "--apply") == 0
        assert jr_dba.is_jr(person) and jr_dba.is_jr(other)
        assert [r["role"] for r in access.roles(other)] == ["admin"]
        assert _run("level", "clear", person, other, "--apply") == 0
        assert access.roles(other) == []
    finally:
        with db.transaction() as cur:
            for table, col in (("role_assignment", "principal_id"),
                               ("principal_identity", "principal_id"), ("principal", "id")):
                cur.execute(f"DELETE FROM {table} WHERE {col} = %s", (pid,))


def test_the_level_needs_an_admin(world):  # noqa: F811
    assert _run("level", "set", "U0ITNOBODY", "--apply") == 1




@pytest.fixture
def target(world, monkeypatch):  # noqa: F811
    import psycopg

    def connect(row):
        conn = psycopg.connect(os.environ["QH_DDL_PG_DSN"])
        conn.read_only = True
        return conn
    monkeypatch.setattr(script, "_connect", connect)
    yield world
    with psycopg.connect(os.environ["QH_DDL_PG_DSN"], autocommit=True) as c:
        for r in ("it_jr_elevated", "it_jr_new_login"):
            c.execute(f"DROP ROLE IF EXISTS {r}")
    db.execute("DELETE FROM jr_event_outbox WHERE principal_id = 'SYSTEM'")


def _role(sql):
    import psycopg
    with psycopg.connect(os.environ["QH_DDL_PG_DSN"], autocommit=True) as c:
        c.execute(sql)


def _flag(alias):
    return db.fetch_one("SELECT free_for_jr FROM target_servers WHERE alias = %s",
                        (alias,))["free_for_jr"]


def test_a_dangerous_server_is_refused(target, capsys):
    db.execute("UPDATE target_servers SET super_ddl_role = 'postgres' WHERE alias = %s", (PROD,))
    assert _run("free", "on", PROD, "--apply") == 1
    assert "superuser" in capsys.readouterr().err and _flag(PROD) is False
    _role("CREATE ROLE it_jr_elevated; GRANT pg_execute_server_program TO it_jr_elevated")
    db.execute("UPDATE target_servers SET super_ddl_role = 'it_jr_elevated' "
               " WHERE alias = %s", (PROD,))
    assert _run("free", "on", PROD, "--apply") == 1
    assert "pg_execute_server_program" in capsys.readouterr().err and _flag(PROD) is False


def test_a_member_of_a_superuser_and_a_later_grant_are_found(target, capsys):
    _role("CREATE ROLE it_jr_elevated; CREATE ROLE it_jr_new_login SUPERUSER")
    db.execute("UPDATE target_servers SET super_ddl_role = 'it_jr_elevated' "
               " WHERE alias = %s", (PROD,))
    assert _run("free", "on", PROD, "--apply") == 0
    _role("GRANT it_jr_new_login TO it_jr_elevated")
    capsys.readouterr()
    script.main(["check-logins"])
    assert "NOT FREE ANY MORE" in capsys.readouterr().out and _flag(PROD) is False
    assert _run("free", "on", PROD, "--apply") == 1
    assert "it_jr_new_login" in capsys.readouterr().err


def test_a_safe_server_becomes_free_and_its_logins_are_watched(target, capsys):
    _role("CREATE ROLE it_jr_elevated")
    db.execute("UPDATE target_servers SET super_ddl_role = 'it_jr_elevated' "
               " WHERE alias = %s", (PROD,))
    assert _run("free", "on", PROD) == 0 and _flag(PROD) is False
    assert _run("free", "on", PROD, "--apply") == 0 and _flag(PROD) is True
    db.execute("UPDATE target_servers SET free_for_jr = FALSE WHERE alias = %s", (FREE,))
    capsys.readouterr()
    assert script.main(["check-logins"]) == 0
    assert "no change" in capsys.readouterr().out
    _role("CREATE ROLE it_jr_new_login LOGIN")
    script.main(["check-logins"])
    script.main(["check-logins"])
    assert capsys.readouterr().out.count("NEW it_jr_new_login") == 1
    got = db.fetch_all("SELECT payload FROM jr_event_outbox WHERE kind = 'new_login_role'")
    assert [g["payload"]["roles"] for g in got] == [["it_jr_new_login"]]
    assert _run("free", "off", PROD, "--apply") == 0 and _flag(PROD) is False
