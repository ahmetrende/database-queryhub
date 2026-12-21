"""A SELECT with a row-lock clause is a write.

Request 22496 (2026-12-21) was `EXPLAIN SELECT ... FOR UPDATE OF t, m SKIP
LOCKED`. The leading word said EXPLAIN / SELECT, so the tier was `ro`, the
read-only login ran it, and PostgreSQL refused it: "permission denied for
table". A row lock needs the UPDATE privilege. These tests pin the rule and its
edges.
"""
import pytest

from queryhub import query_safety


@pytest.mark.parametrize("sql", [
    "SELECT * FROM jobs WHERE id = 1 FOR UPDATE",
    "SELECT * FROM jobs WHERE id = 1 FOR NO KEY UPDATE",
    "SELECT * FROM jobs WHERE id = 1 FOR SHARE",
    "SELECT * FROM jobs WHERE id = 1 FOR KEY SHARE",
    "SELECT * FROM jobs WHERE id = 1 for update nowait",
    "SELECT t.id FROM trades t JOIN m ON m.id = t.m_id "
    "WHERE t.state = 'new' LIMIT 10 FOR UPDATE OF t, m SKIP LOCKED",
    "SELECT * FROM jobs WHERE id IN (SELECT id FROM q FOR UPDATE)",
    "WITH x AS (SELECT id FROM jobs FOR SHARE) SELECT * FROM x",
    "EXPLAIN SELECT * FROM jobs WHERE id = 1 FOR UPDATE",
    "EXPLAIN (COSTS OFF) SELECT t.id FROM trades t "
    "FOR UPDATE OF t SKIP LOCKED",
    "EXPLAIN SELECT * FROM jobs FOR KEY SHARE",
])
def test_a_select_that_locks_rows_needs_the_write_tier(sql):
    assert query_safety.analyze(sql).main_tier == "rw"
    assert query_safety.analyze(sql, unrestricted=True).main_tier == "rw"
    assert query_safety.required_mode(sql) == "rw"


@pytest.mark.parametrize("sql", [
    "SELECT * FROM jobs",
    "SELECT 'for update' AS note",
    "SELECT id FROM jobs WHERE note = 'wait FOR SHARE'",
    'SELECT "for update" FROM jobs',
    "SELECT id AS for_update FROM jobs",
    "EXPLAIN SELECT * FROM jobs",
    "WITH x AS (SELECT 1) SELECT * FROM x",
])
def test_a_read_that_only_mentions_the_words_stays_read_only(sql):
    assert query_safety.analyze(sql).main_tier == "ro"


def test_sql_server_for_xml_stays_read_only():
    """The rule is Postgres only. T-SQL has FOR XML, which is a read."""
    r = query_safety.analyze("SELECT * FROM jobs FOR XML PATH", engine="mssql")
    assert not r.blocked
    assert r.main_tier == "ro"


def test_a_statement_that_is_already_ddl_keeps_its_tier():
    assert query_safety.analyze(
        "CREATE TABLE x AS SELECT * FROM jobs").main_tier == "ddl"
