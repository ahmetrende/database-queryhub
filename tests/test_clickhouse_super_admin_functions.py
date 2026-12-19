"""ClickHouse functions a super-admin may call since 2026-12-19.

Operator request: a super-admin does everything that a desktop client does,
on every engine. On ClickHouse that adds object storage and URL table
functions, cluster reads, dictionary reads and the other table functions.
The read-only login has SELECT only, and ClickHouse 26.8 refuses `url()` to
it ("necessary to have the grant READ ON URL", measured). So these statements
run at the ddl tier, in the elevated role. Object storage asks first, because
the statement text stays in the audit trail.

Another database server (remote, mysql, postgresql ...) and the server's own
files and processes (file, executable) stay refused, as dblink and
pg_read_file do on PostgreSQL. QueryHub refuses everyone else as before.
"""
import pytest

from queryhub import ast_safety
from queryhub import query_safety as qs


def _super(sql):
    return qs.analyze(sql, engine="clickhouse", unrestricted=True)


def _anyone(sql):
    return qs.analyze(sql, engine="clickhouse")


STORAGE = [
    "SELECT * FROM s3('https://b.s3.amazonaws.com/x.csv', 'CSVWithNames')",
    "SELECT * FROM url('https://x/y.csv', 'CSV')",
    "INSERT INTO FUNCTION s3('https://b/x.csv', 'CSV') SELECT * FROM d.t",
    "INSERT INTO d.t SELECT * FROM s3('https://b/x.parquet')",
]
OTHER = [
    "SELECT * FROM clusterAllReplicas('default', system.query_log) LIMIT 1",
    "SELECT dictGet('d.dict', 'v', toUInt64(1))",
    "SELECT * FROM merge('d', '^t')",
]


@pytest.mark.parametrize("sql", STORAGE)
def test_object_storage_asks_first_and_runs_elevated(sql):
    r = _super(sql)
    assert not r.blocked, r.blockers
    assert r.main_tier == "ddl"
    assert len(r.confirmations) == 1 and "named collection" in r.confirmations[0]


@pytest.mark.parametrize("sql", OTHER)
def test_other_functions_run_elevated_without_a_question(sql):
    r = _super(sql)
    assert not r.blocked, r.blockers
    assert r.main_tier == "ddl" and not r.confirmations


@pytest.mark.parametrize("sql", STORAGE + OTHER)
def test_everyone_else_is_still_refused(sql):
    assert _anyone(sql).blocked


@pytest.mark.parametrize("sql", [
    "SELECT * FROM remote('h:9440', d.t)",
    "SELECT * FROM remoteSecure('h:9440', d.t)",
    "SELECT * FROM postgresql('h:5432', 'db', 't', 'u', 'p')",
    "SELECT * FROM file('x.csv')",
    "SELECT * FROM executable('x.sh', 'CSV', 'a UInt8')",
    "SELECT * FROM s3('https://b/x.csv') UNION ALL SELECT * FROM remote('h', d.t)",
])
def test_another_server_and_server_files_stay_refused(sql):
    assert _super(sql).blocked, sql


@pytest.mark.parametrize("sql", ["SELECT * FROM numbers(3)", "SELECT 1"])
def test_plain_reads_keep_the_read_only_tier(sql):
    assert _super(sql).main_tier == "ro"


def test_the_elevated_calls_are_named():
    assert ast_safety.clickhouse_elevated_calls(
        "SELECT * FROM s3('x') JOIN numbers(2) ON 1 WHERE dictGet('d', 'v', 1)"
    ) == {"s3", "dictget"}


@pytest.mark.parametrize("sql,word", [
    ("SET max_threads = 8", "SETTINGS clause"),
    ("USE d", "db.t"),
    ("BACKUP TABLE d.t TO Disk('b', 'x')", "ClickHouse Cloud console"),
    ("RESTORE TABLE d.t FROM Disk('b', 'x')", "ClickHouse Cloud console"),
])
def test_a_super_admin_reads_what_to_do_instead(sql, word):
    r = _super(sql)
    assert r.blocked and word in r.blockers[0]
