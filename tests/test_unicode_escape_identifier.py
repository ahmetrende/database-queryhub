"""A `U&"..."` name is refused, and seven more functions are on the blocklist.

PostgreSQL reads `U&"\\0071uery_to_xml"` as the name `query_to_xml`. sqlglot
keeps the escape as written, so the name check saw another name. Measured on a
scratch PostgreSQL 17, before the fix:

    SELECT U&"\\0071uery_to_xml"('select full_name from t limit 1', true, true, '')
        gate: ro, not blocked      server: the full_name value, as XML
"""
import pytest

from queryhub import query_safety as qs

ESCAPED_NAMES = [
    'SELECT U&"\\0071uery_to_xml"(\'select 1\', true, true, \'\')',
    'SELECT u&"\\0071uery_to_xml"(\'select 1\', true, true, \'\')',
    'SELECT pg_catalog.U&"pg\\005fread_file"(\'/etc/passwd\')',
    'SELECT U&"d\\0061t\\+000061" FROM t',
    'SELECT * FROM U&"pg\\005fcatalog".pg_class',
    'ALTER ROLE x SET U&"log\\005fstatement" = \'none\'',
    'SELECT U&"d!0061ta" UESCAPE \'!\' FROM t',
]


@pytest.mark.parametrize("unrestricted", [False, True])
@pytest.mark.parametrize("sql", ESCAPED_NAMES)
def test_a_unicode_escape_name_is_refused_for_everyone(sql, unrestricted):
    report = qs.analyze(sql, "postgres", unrestricted=unrestricted)
    assert report.blocked
    assert 'U&"' in report.blockers[0]
    assert report.statements == []


@pytest.mark.parametrize("sql", [
    # `u`, the operator `&` and a quoted name: PostgreSQL reads a name only
    # when the three touch and `u` starts a word.
    'SELECT u & "b" FROM t',
    'SELECT xu&"y" FROM t',
    'SELECT "u"&"b" FROM t',
    # In a literal or a comment it is text.
    "SELECT 'U&\"x\"' AS a",
    'SELECT 1 /* U&"x" */',
    'SELECT 1 -- U&"x"',
    "SELECT $$ U&\"x\" $$",
    # A Unicode string literal names nothing.
    "SELECT U&'\\0041' AS a",
])
def test_other_text_stays_allowed(sql):
    report = qs.analyze(sql, "postgres")
    assert not any('U&"' in b for b in report.blockers)


def test_the_helper():
    assert qs.has_unicode_escape_identifier('SELECT a.u&"b" FROM t')
    assert qs.has_unicode_escape_identifier('u&"b"')
    assert not qs.has_unicode_escape_identifier('SELECT xu&"y"')
    assert not qs.has_unicode_escape_identifier("")
    assert not qs.has_unicode_escape_identifier(None)


NEW_BLOCKED_CALLS = [
    "SELECT aws_s3.query_export_to_s3('select * from t', aws_commons.create_s3_uri('b', 'k', 'r'))",
    "SELECT aws_s3.table_import_from_s3('t', '', '(format csv)', 'b', 'k', 'r')",
    "SELECT aws_lambda.invoke('fn', '{}'::json)",
    "SELECT cron.schedule('* * * * *', 'delete from t')",
    "SELECT cron.schedule_in_database('j', '* * * * *', 'delete from t', 'db')",
    "SELECT lo_get(1234)",
    "SELECT lo_unlink(1234)",
    "SELECT * FROM pg_logical_slot_get_changes('s', NULL, NULL)",
    "SELECT * FROM pg_logical_slot_get_binary_changes('s', NULL, NULL)",
    "SELECT pg_replication_slot_advance('s', '0/0')",
]


@pytest.mark.parametrize("sql", NEW_BLOCKED_CALLS)
def test_the_new_names_are_refused(sql):
    report = qs.analyze(sql, "postgres")
    assert report.blocked
    assert "is blocked" in " ".join(report.blockers)


@pytest.mark.parametrize("sql", [
    "SELECT schedule FROM jobs",
    "SELECT invoke FROM t",
    "SELECT lo_get FROM t",
])
def test_a_column_with_one_of_those_names_is_not_a_call(sql):
    assert not qs.analyze(sql, "postgres").blocked
