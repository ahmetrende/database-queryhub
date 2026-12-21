"""EXPLAIN with ANALYZE FALSE only plans, and a plan of a write needs RW.

Request 22808 (2026-12-21) was `EXPLAIN (ANALYZE FALSE, COSTS ON, ...)` around
a WITH ... UPDATE. The gate read the word ANALYZE and refused it as if it ran
the write. PostgreSQL only plans it, but it checks the privileges of the
wrapped statement when it plans, so the read-only login cannot plan a write.
"""
import pytest

from queryhub import query_safety

WRITE_CTE = (
    "WITH c AS (SELECT id FROM jobs WHERE state = 'new' LIMIT 1) "
    "UPDATE jobs j SET state = 'taken' FROM c WHERE j.id = c.id RETURNING j.id"
)


@pytest.fixture(autouse=True)
def explain_analyze_on(monkeypatch):
    monkeypatch.setattr(query_safety, "_explain_analyze_allowed", lambda: True)


@pytest.mark.parametrize("sql", [
    "EXPLAIN (ANALYZE FALSE) UPDATE jobs SET a = 1 WHERE id = 2",
    "EXPLAIN (ANALYZE OFF, COSTS ON) UPDATE jobs SET a = 1 WHERE id = 2",
    "EXPLAIN (ANALYZE 0) DELETE FROM jobs WHERE id = 2",
    "EXPLAIN (COSTS ON, analyse false, FORMAT TEXT) " + WRITE_CTE,
    "EXPLAIN (ANALYZE FALSE, COSTS ON, SETTINGS ON, FORMAT TEXT)\n"
    "-- Plan only. Keep EXPLAIN and ANALYZE FALSE.\n" + WRITE_CTE,
    "EXPLAIN UPDATE jobs SET a = 1 WHERE id = 2",
    "EXPLAIN INSERT INTO jobs (a) VALUES (1)",
    "EXPLAIN " + WRITE_CTE,
])
def test_a_plan_of_a_write_is_allowed_and_needs_the_write_tier(sql):
    r = query_safety.analyze(sql)
    assert r.blockers == []
    assert r.main_tier == "rw"


@pytest.mark.parametrize("sql", [
    "EXPLAIN ANALYZE UPDATE jobs SET a = 1 WHERE id = 2",
    "EXPLAIN ANALYSE UPDATE jobs SET a = 1 WHERE id = 2",
    "EXPLAIN ANALYZE VERBOSE UPDATE jobs SET a = 1 WHERE id = 2",
    "EXPLAIN (ANALYZE) UPDATE jobs SET a = 1 WHERE id = 2",
    "EXPLAIN (ANALYZE TRUE) UPDATE jobs SET a = 1 WHERE id = 2",
    "EXPLAIN (ANALYZE ON, COSTS OFF) UPDATE jobs SET a = 1 WHERE id = 2",
    "EXPLAIN (ANALYZE 1) DELETE FROM jobs WHERE id = 2",
    "EXPLAIN (ANALYZE 'false') UPDATE jobs SET a = 1 WHERE id = 2",
    "EXPLAIN(ANALYZE) UPDATE jobs SET a = 1 WHERE id = 2",
    "EXPLAIN (ANALYZE) " + WRITE_CTE,
])
def test_explain_that_runs_a_write_stays_refused(sql):
    assert query_safety.analyze(sql).blocked


@pytest.mark.parametrize("sql", [
    "EXPLAIN (ANALYZE FALSE) SELECT * FROM jobs",
    "EXPLAIN SELECT * FROM jobs",
    "EXPLAIN (ANALYZE) SELECT * FROM jobs",
    "EXPLAIN SELECT analyze FROM jobs",
])
def test_a_plan_of_a_read_stays_read_only(sql):
    r = query_safety.analyze(sql)
    assert r.blockers == []
    assert r.main_tier == "ro"


def test_the_toggle_off_still_refuses_analyze_and_allows_the_plan(monkeypatch):
    monkeypatch.setattr(query_safety, "_explain_analyze_allowed", lambda: False)
    assert query_safety.analyze("EXPLAIN (ANALYZE) SELECT 1").blocked
    assert not query_safety.analyze("EXPLAIN (ANALYZE FALSE) SELECT 1").blocked
