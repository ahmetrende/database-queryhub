"""Server commands a super-admin runs on PostgreSQL, as in a desktop client.

Operator request, 2026-12-19: a super-admin does everything here that a
DataGrip session does, on every target. The gaps measured that day, and closed
for the super-admin path only:

1. LOCK, CHECKPOINT and SECURITY LABEL. They run at the ddl tier. A LOCK must
   share the request with other statements, because it needs a transaction.
2. pg_reload_conf, pg_rotate_logfile and the replication slot creators. They
   ask first and run at the ddl tier, in the elevated role.
3. SET of any parameter, SET SESSION and SET TIME ZONE. Each one becomes
   SET LOCAL, so it lasts for the one request.

A logging or pgaudit parameter stays refused for everyone. QueryHub refuses
everyone else as before. The tests come in pairs, so neither side can drift.
"""
import pytest

from queryhub import query_safety as qs


def _super(sql):
    return qs.analyze(sql, unrestricted=True)


# --- 1. LOCK, CHECKPOINT, SECURITY LABEL ---------------------------------------

SCRIPTS = [
    "CHECKPOINT",
    "SECURITY LABEL ON ROLE app_x IS 'x'",
    "SECURITY LABEL FOR anon ON COLUMN public.users.email IS 'MASKED'",
    "SECURITY LABEL ON TABLE t IS NULL",
    "LOCK TABLE public.t IN ACCESS EXCLUSIVE MODE; "
    "UPDATE public.t SET a = 1 WHERE id = 1",
    'LOCK t, ONLY "S"."T" * IN SHARE ROW EXCLUSIVE MODE NOWAIT; SELECT 1',
]


@pytest.mark.parametrize("sql", SCRIPTS)
def test_a_super_admin_runs_them_at_the_top_tier(sql):
    r = _super(sql)
    assert not r.blocked, r.blockers
    assert r.main_tier == "ddl"


@pytest.mark.parametrize("sql", SCRIPTS)
def test_everyone_else_is_still_refused(sql):
    assert qs.analyze(sql).blocked


def test_a_lock_alone_is_refused_with_the_reason():
    """Alone in a request it would run in autocommit, where PostgreSQL
    refuses LOCK."""
    for sql in ("LOCK TABLE t", "SET work_mem = '64MB'; LOCK TABLE t"):
        r = _super(sql)
        assert r.blocked and r.blockers == [qs._LOCK_ALONE_MSG], sql


@pytest.mark.parametrize("sql", [
    "LOCK TABLE (SELECT 1); SELECT 1",
    "LOCK TABLE t IN ACCESS EXCLUSIVE MODE; SELECT pg_read_file('x')",
    "SECURITY LABEL ON ROLE a IS 'x'; SELECT pg_read_file('x')",
    "SECURITY LABEL ON FUNCTION f(pg_read_file('x')) IS 'x'",
])
def test_nothing_can_hide_next_to_them(sql):
    assert _super(sql).blocked, sql


# sqlglot 30.41 reads a postgres LOCK as a Command and does not look inside
# it. These must stay refused on every sqlglot version, so the check runs
# before the parser.
@pytest.mark.parametrize("sql,word", [
    ("LOCK TABLE (SELECT 1); SELECT 1", "LOCK"),
    ("LOCK TABLE t, pg_read_file('x'); SELECT 1", "LOCK"),
    ("/* note */ LOCK TABLE (SELECT pg_read_file('x')); SELECT 1", "LOCK"),
    ("SECURITY LABEL ON TABLE t IS pg_read_file('x'); SELECT 1", "SECURITY LABEL"),
    ("REASSIGN OWNED BY a TO pg_read_file('x')", "REASSIGN OWNED"),
])
def test_an_unreadable_opaque_statement_is_refused_before_the_parser(sql, word):
    from queryhub import ast_safety
    blockers = ast_safety._postgres_opaque_blockers(sql)
    assert blockers and word in blockers[0], (sql, blockers)
    assert _super(sql).blocked, sql


def test_a_well_formed_lock_passes_the_early_check():
    from queryhub import ast_safety
    sql = "BEGIN; LOCK TABLE public.t IN ACCESS EXCLUSIVE MODE NOWAIT; UPDATE t SET a = 1; COMMIT"
    assert ast_safety._postgres_opaque_blockers(sql) == []


# --- 2. server control functions -----------------------------------------------

@pytest.mark.parametrize("sql,word", [
    ("SELECT pg_reload_conf()", "configuration"),
    ("SELECT pg_rotate_logfile()", "log file"),
    ("SELECT pg_create_logical_replication_slot('s', 'pgoutput')", "WAL"),
    ("SELECT pg_create_physical_replication_slot('s')", "WAL"),
])
def test_a_super_admin_is_asked_and_runs_it_as_the_elevated_role(sql, word):
    r = _super(sql)
    assert not r.blocked, r.blockers
    assert r.main_tier == "ddl"
    assert len(r.confirmations) == 1 and word in r.confirmations[0]


@pytest.mark.parametrize("sql", [
    "SELECT pg_reload_conf()",
    "SELECT pg_create_logical_replication_slot('s', 'pgoutput')",
])
def test_everyone_else_is_still_refused_the_functions(sql):
    r = qs.analyze(sql)
    assert r.blocked and "is blocked by the QueryHub safety policy" in r.blockers[0]


@pytest.mark.parametrize("sql", [
    "SELECT pg_read_file('/etc/passwd')",
    "SELECT lo_import('/etc/passwd')",
    "SELECT pg_promote()",
    "SELECT * FROM dblink('host=x', 'select 1') AS t(a int)",
])
def test_file_access_failover_and_dblink_stay_refused(sql):
    assert _super(sql).blocked, sql


# --- 3. SET ---------------------------------------------------------------------

@pytest.mark.parametrize("sql,rewritten", [
    ("SET maintenance_work_mem = '1GB'; CREATE INDEX ix ON t (a)",
     "SET LOCAL maintenance_work_mem = '1GB'"),
    ("SET session_replication_role = replica; DELETE FROM t WHERE id = 1",
     "SET LOCAL session_replication_role = replica"),
    ("SET application_name TO 'fix-42'; SELECT 1",
     "SET LOCAL application_name TO 'fix-42'"),
    ("SET SESSION statement_timeout = '10min'; SELECT 1",
     "SET LOCAL statement_timeout = '10min'"),
    ("SET SESSION search_path = app; SELECT 1",
     "SET LOCAL search_path = app"),
    ("SET TIME ZONE 'Europe/Istanbul'; SELECT now()",
     "SET LOCAL TIME ZONE 'Europe/Istanbul'"),
    ("SET datestyle = ISO, DMY; SELECT now()",
     "SET LOCAL datestyle = ISO, DMY"),
])
def test_a_super_admin_sets_any_parameter_for_the_one_request(sql, rewritten):
    r = _super(sql)
    assert not r.blocked, r.blockers
    assert r.statements[0].kind == "set"
    assert r.statements[0].rewritten == rewritten


@pytest.mark.parametrize("sql", [
    "SET maintenance_work_mem = '1GB'; SELECT 1",
    "SET SESSION work_mem = '64MB'; SELECT 1",
    "SET TIME ZONE 'UTC'; SELECT 1",
])
def test_everyone_else_keeps_the_allow_list(sql):
    assert qs.analyze(sql).blocked


@pytest.mark.parametrize("sql", [
    "SET log_statement = 'none'; SELECT 1",
    "SET LOCAL log_min_duration_statement = -1; SELECT 1",
    "SET pgaudit.log = 'none'; SELECT 1",
    "SET SESSION pgaudit.log_level = 'debug1'; SELECT 1",
])
def test_a_logging_parameter_is_refused_for_everyone(sql):
    assert qs.analyze(sql).blocked
    r = _super(sql)
    assert r.blocked and "logging setting is blocked" in r.blockers[0], sql


@pytest.mark.parametrize("sql", [
    "SET application_name = (SELECT 1); SELECT 1",
    "SET application_name = current_user(); SELECT 1",
    "SET TIME ZONE (SELECT 'UTC'); SELECT 1",
    "SET session_authorization = x; SELECT 1",
    "SET SESSION AUTHORIZATION x; SELECT 1",
    "SET statement_timeout = 0; SELECT 1",
])
def test_a_value_that_is_not_plain_is_refused(sql):
    """An allow-listed parameter keeps its value rules: a super-admin cannot
    turn the statement timeout off either."""
    assert _super(sql).blocked, sql
