"""A backslash before the quote that ends a quoted name is refused.

sqlparse reads `\\"` inside a quoted name as an escaped quote and keeps the
name open. PostgreSQL and SQL Server end the name at that quote: a backslash
in a name is an ordinary character. Measured on a scratch PostgreSQL 17,
before the fix:

    UPDATE t AS "x\\" SET v = 0 --" SET v = 0 WHERE id = 1
        gate: rw, WHERE seen, not blocked      server: UPDATE 5 (all rows)

    DELETE FROM t AS "x\\" --" WHERE id = 1
        gate: rw, WHERE seen, not blocked      server: DELETE 5

It is the 2026-07-30 string-literal case again, for a name.
"""
import pytest

from queryhub import query_safety as qs

MISREAD = [
    'UPDATE t AS "x\\" SET v = 0 --" SET v = 0 WHERE id = 1',
    'DELETE FROM t AS "x\\" --" WHERE id = 1',
    'SELECT id AS "a\\", full_name --" FROM t',
    'SELECT 1 AS "a\\\\" --" , 2',
]


@pytest.mark.parametrize("engine", ["postgres", "mssql"])
@pytest.mark.parametrize("unrestricted", [False, True])
@pytest.mark.parametrize("sql", MISREAD)
def test_a_backslash_before_the_closing_quote_is_refused(sql, engine, unrestricted):
    report = qs.analyze(sql, engine, unrestricted=unrestricted)
    assert report.blocked
    assert "Statement structure is ambiguous" in report.blockers[0]
    assert "quoted name" in report.blockers[0]
    assert report.statements == []


@pytest.mark.parametrize("sql", [
    'SELECT id AS "a\\b" FROM t',
    'SELECT id AS "a""b" FROM t',
    'SELECT id AS "plain" FROM t',
    # A name that ends with a backslash, with no later quote: both readers
    # end it at the same place.
    'SELECT "odd\\" AS c FROM t',
    'SELECT id AS "a\\" FROM t WHERE id = 1',
    # In a literal, a dollar-quoted body or a comment it is text.
    "SELECT 'x\\\\ \" y' AS a",
    "SELECT $$ \"x\\\" $$ AS a",
    'SELECT 1 /* "x\\" */',
    'SELECT 1 -- "x\\"',
])
def test_other_names_stay_allowed(sql):
    report = qs.analyze(sql, "postgres")
    assert not any("quoted name" in b for b in report.blockers)
