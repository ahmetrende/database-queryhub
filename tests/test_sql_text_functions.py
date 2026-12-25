"""Functions that run a text as SQL are refused (ast_safety.SQL_TEXT_FUNCS).

The checks read the SQL of the request, and nobody reads such a text. It can
call a function that is refused by name, and it can read a masked column with
no column name in the request.
"""
import pytest

from queryhub import ast_safety, jr_dba, query_safety

CALLS = [
    "SELECT query_to_xml('select 1', true, false, '')",
    "SELECT QUERY_TO_XML('select 1', true, false, '')",
    'SELECT "query_to_xml"(\'select 1\', true, false, \'\')',
    "SELECT pg_catalog.query_to_xml('select 1', true, false, '')",
    "SELECT (xpath('/row/n/text()', query_to_xml(format('select count(*) n from %I', t), "
    "false, true, '')))[1] FROM x",
    "WITH a AS (SELECT query_to_xml('select 1', true, false, '') AS x) SELECT x FROM a",
    "SELECT a.id FROM t a CROSS JOIN LATERAL query_to_xml('select 1', true, false, '') q",
    "EXPLAIN SELECT query_to_xml('select 1', true, false, '')",
    "SELECT query_to_xml_and_xmlschema('select 1', true, false, '')",
    "SELECT cursor_to_xml('c', 1, true, false, '')",
    "SELECT table_to_xml('users', true, false, '')",
    "SELECT schema_to_xml('public', true, false, '')",
    "SELECT database_to_xml(true, false, '')",
    "SELECT * FROM ts_stat('select v from t')",
    "SELECT ts_rewrite('a'::tsquery, 'select t, s from r')",
    "SELECT * FROM crosstab('select 1, 2, 3') AS x(a int, b int, c int)",
    "SELECT * FROM crosstab3('select 1, 2, 3')",
    "SELECT * FROM connectby('t', 'id', 'parent', '1', 0) AS x(a int)",
    "SELECT * FROM xpath_table('id', 'x', 't', '/a', 'true') AS x(a int)",
]


@pytest.mark.parametrize("sql", CALLS)
def test_refused_for_a_read(sql):
    report = query_safety.analyze(sql)
    assert report.blocked
    assert "runs a text as SQL" in " ".join(report.blockers)


def test_refused_inside_a_schema_change():
    assert query_safety.analyze(
        "CREATE TABLE a AS SELECT query_to_xml('select 1', true, false, '') AS x").blocked


@pytest.mark.parametrize("sql", CALLS)
def test_a_super_admin_keeps_them(sql):
    """A super-admin can run a DO block, so the refusal would stop nothing."""
    assert not query_safety.analyze(sql, unrestricted=True).blocked


def test_a_super_admin_is_still_refused_dblink():
    assert query_safety.analyze("SELECT dblink('c', 'select 1')", unrestricted=True).blocked


def test_a_jr_dba_gets_no_read_with_one_in_production():
    read, _ = jr_dba.analyze(CALLS[0], engine="postgres", free=False)
    assert read.blocked
    free, _ = jr_dba.analyze(CALLS[0], engine="postgres", free=True)
    assert not free.blocked


@pytest.mark.parametrize("sql", [
    "SELECT xpath('/a', x) FROM t", "SELECT xmlelement(name a, b) FROM t",
    "SELECT 'query_to_xml(1)' AS a", "SELECT query_to_xml FROM t",
    "SELECT count(*) FROM t"])
def test_ordinary_sql_passes(sql):
    assert not query_safety.analyze(sql).blocked


def test_the_list_belongs_to_the_refused_names():
    assert ast_safety.SQL_TEXT_FUNCS <= ast_safety._DANGEROUS_FUNCS
