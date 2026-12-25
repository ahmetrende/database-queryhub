"""A block comment that holds another `/*` is refused.

PostgreSQL and SQL Server count nested block comments: `/* a /* b */ c */` is
one comment. sqlparse, and the comment strippers in query_safety, end the
comment at the first `*/`. So the gate classified one text and the server ran
another. Measured on a scratch PostgreSQL 17, before the fix:

    /* /* */ SELECT 1 -- /* */ */ DELETE FROM t
        gate: ro, SELECT, not blocked      server: DELETE 5

    /* /* */ UPDATE t SET v = 0 WHERE id = 1 -- /* */ */ UPDATE t SET v = 0
        gate: rw, WHERE seen               server: UPDATE 5 (all rows)

    /* /* */ SELECT 1 -- /* */ */ DO $$ BEGIN DELETE FROM t; END $$
        gate: ro, SELECT                   server: DO
"""
import pytest

from queryhub import query_safety as qs

HIDES_A_STATEMENT = [
    "/* /* */ SELECT 1 -- /* */ */ DELETE FROM t",
    "/* /* */ UPDATE t SET v = 0 WHERE id = 1 -- /* */ */ UPDATE t SET v = 0",
    "/* /* */ SELECT 1 -- /* */ */ DO $$ BEGIN DELETE FROM t; END $$",
    "/* /* */ SELECT 1 /* */ */ DELETE FROM t",
    "/* /* */ SHOW server_version -- /* */ */ DELETE FROM t",
    "/* /* */ SELECT 1 --\n/* */ */ DELETE FROM t",
    "SELECT 1; /* /* */ SELECT 2 -- /* */ */ DROP TABLE t",
]

# The same text is harmless here, and still refused: the two readers do not
# agree on where the comment ends.
NESTED_BUT_HARMLESS = [
    "SELECT 1 /* outer /* inner */ still outer */",
    "/* a /* b */ */ SELECT 1",
]


@pytest.mark.parametrize("engine", ["postgres", "mssql"])
@pytest.mark.parametrize("unrestricted", [False, True])
@pytest.mark.parametrize("sql", HIDES_A_STATEMENT + NESTED_BUT_HARMLESS)
def test_a_nested_block_comment_is_refused_for_everyone(sql, engine, unrestricted):
    report = qs.analyze(sql, engine, unrestricted=unrestricted)
    assert report.blocked
    assert "inside a block comment" in report.blockers[0]
    # Nothing is classified, so no caller can run a part of it.
    assert report.statements == []
    assert qs.required_mode(sql, engine, unrestricted=unrestricted) == "ro"


@pytest.mark.parametrize("sql", [
    "SELECT 1 /* a note */",
    "/* one */ SELECT 1 /* two */",
    "SELECT 1 /*+ SeqScan(t) */ FROM t",
    "SELECT 1 /* a * b / c */",
    # `/*` in a literal, a quoted name, a dollar-quoted body or a line comment
    # opens nothing.
    "SELECT '/* /* */' AS x",
    'SELECT "/* /*" FROM t',
    "SELECT $$ /* /* */ $$",
    "SELECT $body$ /* /* */ $body$",
    "SELECT 1 -- /* /* in a line comment",
    "SELECT 1 /* a */ -- /* b",
])
def test_ordinary_comments_stay_allowed(sql):
    report = qs.analyze(sql, "postgres")
    assert not any("inside a block comment" in b for b in report.blockers)
    assert not report.blocked


def test_the_helper_reads_the_text_as_sqlparse_does():
    assert qs.has_nested_block_comment("/* /* */ */")
    assert qs.has_nested_block_comment("SELECT 1 /* x /* y */")
    assert not qs.has_nested_block_comment("SELECT 1 /* x */ /* y */")
    assert not qs.has_nested_block_comment("SELECT '/* /* */'")
    assert not qs.has_nested_block_comment("")
    assert not qs.has_nested_block_comment(None)


def test_the_check_runs_before_any_classification():
    """It sits with the logging-setting check, in front of the parser and of
    each early return. A later position leaves a path that classifies first."""
    import inspect
    src = inspect.getsource(qs.analyze)
    assert src.index("has_nested_block_comment(") < src.index("sqlparse.parse(")
    assert src.index("has_nested_block_comment(") < src.index("_mssql_plan(")
