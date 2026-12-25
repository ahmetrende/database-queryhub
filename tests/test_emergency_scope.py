"""Which statements an emergency session covers (emergency_scope.py).

Each statement goes through the real analysis of a Jr DBA first, as at submit.
"""
import pytest

from queryhub import emergency_scope, jr_dba

IN = [
    "UPDATE t SET a = 1 WHERE id = 2",
    "TRUNCATE t",
    "CREATE TABLE t (id int DEFAULT 1)",
    "CREATE TEMP TABLE t AS SELECT 1 AS a",
    "CREATE UNIQUE INDEX CONCURRENTLY i ON t (a)",
    "CREATE OR REPLACE VIEW v AS SELECT 1 AS a",
    "CREATE MATERIALIZED VIEW mv AS SELECT 1 AS a",
    "CREATE SCHEMA s",
    "CREATE TYPE mood AS ENUM ('ok', 'CREATE FUNCTION')",
    "ALTER TABLE t ADD CONSTRAINT c CHECK (a > 0) NOT VALID",
    "ALTER TABLE t OWNER TO app",
    "ALTER INDEX i RENAME TO j",
    "DROP TABLE t",
    "DROP MATERIALIZED VIEW mv",
    "GRANT SELECT ON t TO app",
    "GRANT USAGE ON SCHEMA s TO app",
    "REVOKE ALL ON ALL TABLES IN SCHEMA s FROM app",
    "COMMENT ON TABLE t IS 'DROP DATABASE x'",
    "VACUUM ANALYZE t",
    "REINDEX INDEX CONCURRENTLY i",
    "REFRESH MATERIALIZED VIEW mv",
    "SELECT pg_terminate_backend(42)",
    "SELECT pg_cancel_backend(pid) FROM pg_stat_activity WHERE state = 'active'",
    "SET ROLE app; UPDATE t SET a = 1 WHERE id = 2",
    "SET lock_timeout = '2s'; ALTER TABLE t ADD COLUMN b int",
]
OUT = [
    "CREATE ROLE x LOGIN PASSWORD 'secret-one'",
    "CREATE USER x",
    "ALTER ROLE app PASSWORD 'secret-one'",
    "ALTER USER app SET search_path = s",
    "DROP ROLE app",
    "GRANT rds_superuser TO app",
    'GRANT "ON" TO app',
    "GRANT SET ON PARAMETER work_mem TO app",
    "GRANT USAGE ON FOREIGN SERVER s TO app",
    "DROP DATABASE d",
    "CREATE DATABASE d",
    "ALTER DATABASE d SET work_mem = '1GB'",
    "CREATE PUBLICATION p FOR ALL TABLES",
    "CREATE SUBSCRIPTION s CONNECTION 'host=h' PUBLICATION p",
    "SELECT pg_drop_replication_slot('s')",
    "SELECT pg_create_logical_replication_slot('s', 'pgoutput')",
    "SELECT pg_replication_slot_advance('s', '0/0')",
    "DO $$ BEGIN PERFORM 1; END $$",
    "CALL p()",
    "CREATE FUNCTION f() RETURNS int LANGUAGE sql AS $$ SELECT 1 $$",
    "CREATE OR REPLACE PROCEDURE p() LANGUAGE sql AS $$ SELECT 1 $$",
    "CREATE TRIGGER g BEFORE INSERT ON t FOR EACH ROW EXECUTE FUNCTION f()",
    "CREATE RULE r AS ON INSERT TO t DO INSTEAD NOTHING",
    "CREATE SCHEMA s CREATE TABLE a (i int)",
    "ALTER FUNCTION f() OWNER TO app",
    "ALTER DEFAULT PRIVILEGES GRANT ALL ON TABLES TO app",
    "CREATE EXTENSION pg_trgm",
    "CREATE SERVER s FOREIGN DATA WRAPPER w",
    "CREATE FOREIGN TABLE f (i int) SERVER s",
    "ALTER SYSTEM SET work_mem = '1GB'",
    "REASSIGN OWNED BY a TO b",
    "DROP OWNED BY a",
    "SECURITY LABEL ON TABLE t IS 'x'",
    "SELECT cron.schedule('x', '* * * * *', 'SELECT 1'); UPDATE t SET a = 1 WHERE id = 2",
    'INSERT INTO "cron" . job (command) VALUES (1)',
    "UPDATE pg_authid SET rolpassword = 'x' WHERE rolname = 'a'",
]


def _ask(sql):
    report, _ = jr_dba.analyze(sql, engine="postgres", free=False)
    return report, emergency_scope.outside(report)


@pytest.mark.parametrize("sql", IN)
def test_in_scope(sql):
    report, found = _ask(sql)
    assert not report.blocked, report.blockers
    assert found is None


@pytest.mark.parametrize("sql", OUT)
def test_out_of_scope(sql):
    """A statement that the analysis refuses never gets here in the first place."""
    report, found = _ask(sql)
    assert report.blocked or found


def test_one_statement_out_of_scope_stops_the_whole_request():
    _, found = _ask("UPDATE t SET a = 1 WHERE id = 2; CREATE EXTENSION pg_trgm")
    assert found.startswith("CREATE EXTENSION")


def test_the_named_statement_carries_no_password():
    _, found = _ask("CREATE ROLE x LOGIN PASSWORD 'secret-one'")
    assert found and "secret-one" not in found
