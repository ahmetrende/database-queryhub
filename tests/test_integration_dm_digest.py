"""The catalog summary and the restart notice on a real database.

tests/test_schema_refresh_digest.py and tests/test_service_restart.py hold the
rules with no database. Only a database shows that the SQL keeps them: a
problem goes New, Continuing, Fixed and then leaves the summary, a problem
that no summary showed recovers with no word, and two processes never
announce the same restart.
"""
from __future__ import annotations

import os

import pytest

from queryhub import db, schema_catalog, service_restart
from queryhub import schema_refresh_digest as digest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.environ.get("QH_RUN_INTEGRATION"),
                       reason="set QH_RUN_INTEGRATION=1 (with a reachable control DB) to run"),
]

ALIASES = ["digest-fixture-a", "digest-fixture-b"]
ERROR = "*: unreachable: OperationalError"


def _wipe() -> None:
    db.execute("DELETE FROM target_servers WHERE alias = ANY(%s)", (ALIASES,))
    db.execute("DELETE FROM service_restart_notice")


@pytest.fixture
def targets():
    db.init_pool()
    _wipe()
    ids = [db.insert_returning(
        "INSERT INTO target_servers (alias, host, default_database, username, "
        "  password_encrypted, enabled) "
        "VALUES (%s, 'fixture.example.test', 'postgres', 'unused', 'unused', true) "
        "RETURNING id", (alias,))["id"] for alias in ALIASES]
    yield ids
    _wipe()


def _groups() -> tuple[list[str], list[str], list[str]]:
    mine = [r for r in digest.rows() if r["alias"] in ALIASES]
    return tuple([r["alias"] for r in g] for g in digest.split(mine))  # type: ignore[return-value]


def _fail(target_id: int, times: int) -> None:
    for _ in range(times):
        schema_catalog.record_refresh(target_id, False, ERROR, 3)


def test_a_problem_goes_new_continuing_fixed_and_then_leaves(targets):
    a, _ = targets
    _fail(a, 2)
    assert _groups() == ([], [], []), "below the threshold nothing shows"
    _fail(a, 1)
    assert _groups() == (["digest-fixture-a"], [], [])

    digest.mark([a])
    _fail(a, 1)
    assert _groups() == ([], ["digest-fixture-a"], [])

    schema_catalog.record_refresh(a, True, None, 3)
    assert _groups() == ([], [], ["digest-fixture-a"])

    digest.mark([a])
    assert _groups() == ([], [], [])
    assert digest.last_sent() is not None


def test_a_problem_that_no_summary_showed_recovers_with_no_word(targets):
    _, b = targets
    _fail(b, 3)
    assert _groups()[0] == ["digest-fixture-b"]
    schema_catalog.record_refresh(b, True, None, 3)
    assert _groups() == ([], [], [])


def test_a_problem_that_opens_again_is_new_again(targets):
    a, _ = targets
    _fail(a, 3)
    digest.mark([a])
    schema_catalog.record_refresh(a, True, None, 3)
    digest.mark([a])
    _fail(a, 3)
    assert _groups() == (["digest-fixture-a"], [], [])


def test_one_process_takes_both_restarts(targets):
    service_restart.record("bot", "r1200")
    service_restart.record("web", "r1200")
    first = service_restart.take()
    assert sorted(r["service"] for r in first) == ["bot", "web"]
    assert service_restart.take() == []
    assert service_restart.line(first).endswith("are online. Build `r1200`.")


def test_a_second_restart_before_the_dm_stays_one_row(targets):
    service_restart.record("web", "r1200")
    service_restart.record("web", "r1201")
    taken = service_restart.take()
    assert taken == [{"service": "web", "build": "r1201"}]
    service_restart.record("web", "r1202")
    assert [r["build"] for r in service_restart.take()] == ["r1202"]
