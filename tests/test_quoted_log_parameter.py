"""A logging parameter in quotes is refused like the bare one.

PostgreSQL takes a quoted name for a parameter. Measured on a scratch
PostgreSQL 17: `ALTER ROLE x SET "log_statement" = 'none'` changed the setting.
The check looked for a bare name after SET, so the quoted form passed, for a
super-admin too.
"""
import pytest

from queryhub import query_safety as qs

SILENCES = [
    ('ALTER SYSTEM SET "log_statement" = \'none\'', "log_statement"),
    ('ALTER ROLE x SET "log_statement" = \'none\'', "log_statement"),
    ('ALTER ROLE x SET "pgaudit.log" = \'none\'', "pgaudit.log"),
    ('ALTER ROLE x SET "pgaudit"."log" = \'none\'', "pgaudit.log"),
    ('ALTER ROLE x SET pgaudit."log" = \'none\'', "pgaudit.log"),
    ("ALTER ROLE x SET pgaudit . log = 'none'", "pgaudit.log"),
    ('ALTER DATABASE d SET "LOG_MIN_DURATION_STATEMENT" = -1', "log_min_duration_statement"),
    ('ALTER ROLE x IN DATABASE d RESET "log_statement"', "log_statement"),
    ('ALTER SYSTEM RESET "logging_collector"', "logging_collector"),
    ('ALTER USER x SET  "log_connections" TO off', "log_connections"),
    # The bare forms, as before.
    ("ALTER SYSTEM SET log_statement = 'none'", "log_statement"),
    ("ALTER ROLE x SET pgaudit.log = 'none'", "pgaudit.log"),
]


@pytest.mark.parametrize("sql,param", SILENCES)
def test_the_parameter_is_found_with_or_without_quotes(sql, param):
    assert qs._silences_audit(sql) == param


@pytest.mark.parametrize("unrestricted", [False, True])
@pytest.mark.parametrize("sql,param", SILENCES)
def test_it_is_refused_for_everyone(sql, param, unrestricted):
    report = qs.analyze(sql, "postgres", unrestricted=unrestricted)
    assert report.blocked
    assert f"`{param}` logging setting" in report.blockers[0]


@pytest.mark.parametrize("unrestricted", [False, True])
@pytest.mark.parametrize("sql", [
    'SET "log_statement" = \'none\'',
    'SET LOCAL "log_min_duration_statement" = -1',
    'SET SESSION "pgaudit.log" = \'none\'',
    'RESET "log_statement"',
    "SET log_statement = 'none'",
])
def test_the_session_forms_are_refused_too(sql, unrestricted):
    assert qs.analyze(sql, "postgres", unrestricted=unrestricted).blocked


@pytest.mark.parametrize("sql", [
    'ALTER ROLE x SET "search_path" = public',
    "ALTER TABLE t SET (fillfactor = 90)",
    'ALTER TABLE t RENAME COLUMN a TO "log_statement"',
])
def test_other_alter_statements_are_not_matched(sql):
    assert qs._silences_audit(sql) is None
