"""The DDL search_path on a real PostgreSQL server.

1. A function in public does not replace a built-in with the same name and
   arguments.
2. An unqualified CREATE lands in the first schema of the path.
3. A temporary table comes before a table in public with the same name.

Everything runs in one transaction that rolls back.
"""
import os

import psycopg
import pytest

from queryhub import executor
from queryhub.config import ENV

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.environ.get("QH_RUN_INTEGRATION"),
        reason="set QH_RUN_INTEGRATION=1 (with a reachable control DB) to run"),
    pytest.mark.skipif(
        ENV.bot_db_host not in ("127.0.0.1", "localhost", "::1"),
        reason="makes objects in public: runs only on a scratch control "
               "database on this host"),
]


@pytest.fixture
def conn():
    # The split runtime login cannot make a schema. CI gives a superuser then.
    dsn = os.environ.get("QH_TARGET_ADMIN_DSN")
    c = psycopg.connect(dsn, connect_timeout=10) if dsn else psycopg.connect(
        host=ENV.bot_db_host, port=ENV.bot_db_port, dbname=ENV.bot_db_name,
        user=ENV.bot_db_user, password=ENV.bot_db_password,
        connect_timeout=10, **ENV.bot_db_ssl_kwargs())
    try:
        yield c
    finally:
        c.rollback()
        c.close()


@pytest.mark.parametrize("schema", [None, "qh_it_path"])
def test_ddl_path(conn, schema):
    conn.execute("CREATE SCHEMA qh_it_path")
    for s in ("public", "qh_it_path"):
        conn.execute(f"CREATE FUNCTION {s}.lower(text) RETURNS text "
                     "LANGUAGE sql AS $$SELECT 'shadowed'$$")
    conn.execute(f"SET LOCAL search_path = {executor.search_path_for('ddl', schema)}")
    assert conn.execute("SELECT lower('A')").fetchone()[0] == "a"

    conn.execute("CREATE TABLE qh_it_path_t (i int)")
    landed = conn.execute("SELECT schemaname FROM pg_tables "
                          " WHERE tablename = 'qh_it_path_t'").fetchone()[0]
    assert landed == (schema or "public")

    conn.execute("CREATE TEMP TABLE qh_it_path_t (i int)")
    conn.execute("INSERT INTO qh_it_path_t VALUES (1)")
    assert conn.execute(
        f"SELECT count(*) FROM {landed}.qh_it_path_t").fetchone()[0] == 0
