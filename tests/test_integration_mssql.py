"""Live tests for the SQL Server path, against a real SQL Server.

The rest of the suite reaches the SQL Server code through mocks only. These
tests run the product's own code against a real server: `mssql_exec.connect`
and its TLS settings, the tier logins that `deploy/grant_mssql.sql` creates,
`executor._run_mssql` and its single transaction, the statement timeout, what
Stop does, the server's own statement count, the result file, masking and
`errors.scrub`.

They are opt-in, like tests/test_integration_db.py. Set QH_RUN_MSSQL=1 and
QH_MSSQL_SA_PASSWORD. QH_MSSQL_HOST and QH_MSSQL_PORT default to 127.0.0.1 and
1433. The module creates its own database and its own logins, and drops them
at the end. Use a server that exists only for tests. CI runs this module in
the `mssql` job, against a SQL Server 2022 service container.

No metadata database takes part. The code under test reads three things from
it, and each gets a fixed answer here: no availability-group host map, no
masking exemptions, and two rows of the column-name catalog that migration 088
seeds. Any other read fails the test at once (`_no_metadata_db`).
"""
import csv
import itertools
import os
import secrets
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from queryhub import (cancellation, db, errors, executor, mssql_exec, pii,
                           query_safety, stmt_guard, targets)
from queryhub import config as cfg

pytestmark = [
    pytest.mark.integration,
    pytest.mark.mssql,
    pytest.mark.skipif(
        not os.environ.get("QH_RUN_MSSQL"),
        reason="set QH_RUN_MSSQL=1 (with a test-only SQL Server) to run"),
]

HOST = os.environ.get("QH_MSSQL_HOST", "127.0.0.1")
PORT = int(os.environ.get("QH_MSSQL_PORT", "1433"))
DATABASE = "qh_live_test"
TIERS = ("ro", "rw", "ddl")
TARGET_ID = 900001
REQUESTER = "U0AB12CD34"

# The grant script names its logins after the product. The tests give them
# their own prefix, so they cannot touch real QueryHub logins on any server.
GRANT_SCRIPT = Path(__file__).resolve().parent.parent / "deploy" / "grant_mssql.sql"
SCRIPT_LOGIN_PREFIX = "queryhub_"
LOGIN_PREFIX = "qh_live_"
DB_SCOPE_MARKER = "DATABASE SCOPE"

# Two rows of the column-name catalog, as migration 088 seeds them:
# (pattern, pii_type, match_type, exclude_tokens).
CATALOG = [("full_name", "name", "substring", ()),
           ("email_address", "email", "substring", ())]

# A read that runs for hours. The XOR stops the optimizer from computing the
# count without a scan, so only the statement timeout ends it.
SLOW_READ = ("SELECT COUNT_BIG(*) AS n FROM sys.all_objects a "
             "CROSS JOIN sys.all_objects b CROSS JOIN sys.all_objects c "
             "CROSS JOIN sys.all_objects d "
             "WHERE (a.object_id ^ b.object_id ^ c.object_id ^ d.object_id) = 7")

_request_ids = itertools.count(900001)


class _MetadataDbForbidden(BaseException):
    """A SQL Server live test opened the metadata database."""


@pytest.fixture(scope="module", autouse=True)
def _no_metadata_db():
    """Fail at once when the code under test opens the metadata database.

    The integration marker turns off the conftest barrier, and the `mssql` job
    runs no metadata database. Without this fixture, a missed stub would wait
    for the pool timeout and then pass on a fallback. It raises BaseException,
    for the reason conftest gives: production code catches Exception around
    these reads.
    """
    def _refuse(*args, **kwargs):
        raise _MetadataDbForbidden(
            "a SQL Server live test opened the metadata database. Give the "
            "read a fixed answer in this module.")

    patch = pytest.MonkeyPatch()
    patch.setattr(db, "init_pool", _refuse)
    patch.setattr(db, "_pool", None, raising=False)
    yield
    patch.undo()


def _admin_connection(database="master"):
    """A sysadmin connection for the fixture work, in autocommit mode.

    It uses the product's connection string with every choice spelled out,
    because a module fixture runs before the conftest stub of bot_config.
    """
    import pyodbc
    # pyodbc reads the pooling flag at the first connect of the process, and
    # this is that connect. The product turns pooling off, so the tests do too.
    mssql_exec._pooling_off(pyodbc)
    return pyodbc.connect(
        mssql_exec.odbc_connection_string(
            HOST, PORT, database, "sa", os.environ["QH_MSSQL_SA_PASSWORD"],
            driver=mssql_exec._DEFAULT_DRIVER, trust_server_cert=True,
            multi_subnet_failover=False),
        autocommit=True, timeout=15)


def _grant_script(passwords):
    """deploy/grant_mssql.sql as two batches: server scope and database scope."""
    text = GRANT_SCRIPT.read_text().replace(SCRIPT_LOGIN_PREFIX, LOGIN_PREFIX)
    for tier in TIERS:
        text = text.replace(f"<STRONG_PASSWORD_{tier.upper()}>", passwords[tier])
    head, marker, tail = text.partition(DB_SCOPE_MARKER)
    assert marker, f"{GRANT_SCRIPT.name} has no {DB_SCOPE_MARKER} block"
    cut = head.rfind("\n") + 1          # the marker sits in a comment line
    return head[:cut], head[cut:] + marker + tail


def _drop_test_objects(cur):
    """Drop the test database and the test logins, if they exist."""
    import pyodbc
    cur.execute(
        f"IF DB_ID(N'{DATABASE}') IS NOT NULL BEGIN "
        f"ALTER DATABASE [{DATABASE}] SET SINGLE_USER WITH ROLLBACK IMMEDIATE; "
        f"DROP DATABASE [{DATABASE}]; END")
    # pyodbc pools connections, so a closed connection can keep its session.
    cur.execute("SELECT session_id FROM sys.dm_exec_sessions "
                "WHERE login_name LIKE ? ESCAPE '!'",
                LOGIN_PREFIX.replace("_", "!_") + "%")
    for (session_id,) in cur.fetchall():
        try:
            cur.execute(f"KILL {int(session_id)}")
        except pyodbc.Error:
            pass                         # the session ended on its own
    for tier in TIERS:
        login = LOGIN_PREFIX + tier
        cur.execute(f"IF SUSER_ID(N'{login}') IS NOT NULL DROP LOGIN [{login}]")


_FIXTURE_SQL = (
    "CREATE TABLE dbo.people (id int PRIMARY KEY, "
    "email_address nvarchar(200) NOT NULL UNIQUE, full_name nvarchar(100) NOT NULL)",
    "INSERT INTO dbo.people VALUES (1, N'jordan.ray@example.com', N'Jordan Ray')",
    "CREATE TABLE dbo.ledger (id int PRIMARY KEY, note nvarchar(100) NOT NULL)",
    "CREATE PROCEDURE dbo.touch_ledger AS "
    "INSERT INTO dbo.ledger (id, note) VALUES (0, N'written by a procedure')",
    "CREATE TABLE dbo.typed (id int PRIMARY KEY, at_7 datetime2(7), "
    "at_3 datetime2(3), legacy datetime, at_offset datetimeoffset(7), "
    "guid uniqueidentifier, amount decimal(18, 4), label nvarchar(60), "
    "contact nvarchar(200), blob varbinary(16), blob_text varbinary(64))",
)

# Latin-1, CJK and an emoji outside the Basic Multilingual Plane, which is a
# surrogate pair in the server's UTF-16.
LABEL = "Zoë Åsa 日本語 \U0001F600"


@pytest.fixture(scope="module")
def server():
    """A test database with the tier logins that the grant script creates."""
    if not os.environ.get("QH_MSSQL_SA_PASSWORD"):
        pytest.fail("set QH_MSSQL_SA_PASSWORD to the sa password of the test server")
    admin = _admin_connection()
    cur = admin.cursor()
    _drop_test_objects(cur)             # what an aborted run left behind
    cur.execute(f"CREATE DATABASE [{DATABASE}]")

    passwords = {t: f"Qh-{secrets.token_hex(12)}-Live1" for t in TIERS}
    server_scope, database_scope = _grant_script(passwords)
    cur.execute(server_scope)           # runs in master
    cur.execute(f"USE [{DATABASE}]")
    cur.execute(database_scope)
    for sql in _FIXTURE_SQL:
        cur.execute(sql)
    cur.execute(
        "INSERT INTO dbo.typed VALUES (1, '2026-07-30 15:29:39.3971278', "
        "'2026-07-30 15:29:39.397', '2026-07-30 14:54:36.520', "
        "'2026-07-30 15:29:39.3971278 +03:00', "
        "'6F9619FF-8B86-D011-B42D-00C04FC964FF', 12345.6700, ?, "
        "N'jordan.ray@example.com', 0x00FF10, "
        "CAST('jordan.ray@example.com' AS varbinary(64)))", LABEL)
    cur.execute("USE master")

    def execute(sql, *params):
        """Run `sql` as sysadmin in the test database. Returns its rows, if any."""
        cur.execute(f"USE [{DATABASE}]")
        try:
            cur.execute(sql, *params)
            return [tuple(r) for r in cur.fetchall()] if cur.description else None
        finally:
            cur.execute("USE master")

    def target(user):
        return targets.TargetServer(
            id=TARGET_ID, alias="prod-main", host=HOST, port=PORT,
            default_database=DATABASE, username=user, enabled=True, notes=None,
            engine="mssql")

    def request():
        return {"id": next(_request_ids), "database_name": DATABASE,
                "wants_result": True, "requester_slack_id": REQUESTER,
                "result_format": "csv"}

    def locks_held(tier):
        """Locks that the sessions of a tier login hold, other than the
        database lock that every session holds."""
        cur.execute("SELECT COUNT(*) FROM sys.dm_tran_locks l "
                    "JOIN sys.dm_exec_sessions s ON s.session_id = l.request_session_id "
                    "WHERE s.login_name = ? AND l.resource_type <> 'DATABASE'",
                    LOGIN_PREFIX + tier)
        return cur.fetchone()[0]

    yield SimpleNamespace(
        login=lambda tier: (LOGIN_PREFIX + tier, passwords[tier]),
        admin=_admin_connection, query=execute, execute=execute, target=target,
        request=request, locks_held=locks_held, cursor=cur)
    _drop_test_objects(cur)
    admin.close()


@pytest.fixture
def rw_showplan(server):
    """The RW login with the SHOWPLAN permission, for this test only.

    `stmt_guard` needs SHOWPLAN to count the statements of a batch. Without
    it, a write stops and rolls back (see
    test_without_showplan_a_write_script_stops_and_changes_nothing).
    """
    login = LOGIN_PREFIX + "rw"
    server.execute(f"GRANT SHOWPLAN TO [{login}]")
    yield
    server.execute(f"REVOKE SHOWPLAN FROM [{login}]")


@pytest.fixture(autouse=True)
def bot_config(no_db_config, monkeypatch, tmp_path):
    """bot_config as the test server needs it, plus the fixed metadata answers.

    The test server has a self-signed certificate. The product connects to such
    a server when `mssql_trust_server_cert` is on, so that key is on here. A
    test can edit the returned dict, and every other key keeps its default.
    """
    defaults = cfg.get_setting          # the conftest stub
    overrides = {"mssql_trust_server_cert": "true"}

    def get_setting(key, default=None):
        return overrides[key] if key in overrides else defaults(key, default)

    monkeypatch.setattr(cfg, "get_setting", get_setting)
    monkeypatch.setattr(mssql_exec, "load_host_map", lambda: {})
    monkeypatch.setattr(pii, "_load_column_patterns", lambda: list(CATALOG))
    monkeypatch.setattr(pii, "_load_exemptions", lambda *args, **kwargs: [])
    monkeypatch.setattr(executor, "CSV_DIR", tmp_path)
    return overrides


def _execute(server, sql, tier, monkeypatch, *, timeout_sec=30, request=None,
             unrestricted=False, super_login=None):
    """Run `sql` the way the executor runs an approved SQL Server request.

    `_finalize` is the step after the transaction: it writes the metadata
    database and delivers the result. The stub keeps what it receives.
    `unrestricted` analyzes the statement as a super-admin's, which is the
    only way an EXEC passes. `super_login` is the login that the super-admin
    path enters with EXECUTE AS LOGIN.
    """
    report = query_safety.analyze(sql, engine="mssql", unrestricted=unrestricted)
    assert not report.blocked, report.blockers
    assert report.main_tier == tier
    user, password = server.login(tier)
    finished = {}

    def _finalize(client, request, results, csv_paths, **kwargs):
        finished["results"] = results

    monkeypatch.setattr(executor, "_finalize", _finalize)
    executor._run_mssql(None, request or server.request(), server.target(user),
                        report.main_tier, report, user, password, timeout_sec,
                        1000, 10 * 1024 * 1024, super_login=super_login)
    return finished["results"]


def _csv_rows(path):
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.reader(fh))


def _shown(exc):
    """The error text the executor gives the requester for a pyodbc error."""
    return errors.scrub(f"{type(exc).__name__}: {exc}")


# --- the connection --------------------------------------------------------


@pytest.mark.parametrize("settings", [
    {},
    {"mssql_trust_server_cert": "true", "target_ssl_verify_hosts": "<host>"},
], ids=["shipped-default", "host-on-the-verify-list"])
def test_tls_checks_the_certificate_unless_bot_config_trusts_it(
        server, bot_config, settings):
    """The shipped default checks the server certificate. A host on
    `target_ssl_verify_hosts` gets the check even when the SQL Server default
    trusts certificates. The test server's certificate is self-signed, so
    both checks refuse it."""
    import pyodbc
    bot_config.clear()
    bot_config.update({key: HOST if value == "<host>" else value
                       for key, value in settings.items()})
    with pytest.raises(pyodbc.OperationalError) as caught:
        mssql_exec.connect(HOST, PORT, DATABASE, *server.login("ro"), timeout_sec=5)
    shown = _shown(caught.value)
    assert "certificate verify failed" in shown
    assert "[Microsoft]" not in shown and "ODBC Driver" not in shown


def test_a_trusted_certificate_still_gives_an_encrypted_connection(server):
    """Trust skips the certificate check only. The link stays encrypted, and
    the connection leaves the transaction to its caller."""
    conn = mssql_exec.connect(HOST, PORT, DATABASE, *server.login("ro"),
                              timeout_sec=7)
    try:
        assert conn.autocommit is False
        assert conn.timeout == 7
        cur = conn.cursor()
        cur.execute("SELECT @@SPID")
        session_id = cur.fetchone()[0]
        # Read the session while it is open: pooling is off, so close() ends it.
        server.cursor.execute(
            "SELECT c.encrypt_option, s.program_name, s.login_name "
            "FROM sys.dm_exec_connections c "
            "JOIN sys.dm_exec_sessions s ON s.session_id = c.session_id "
            "WHERE c.session_id = ?", session_id)
        assert tuple(server.cursor.fetchone()) == ("TRUE", "queryhub", LOGIN_PREFIX + "ro")
    finally:
        conn.close()


# --- reads, writes and the transaction -------------------------------------


def test_a_read_runs_on_the_ro_login_and_reaches_the_result_file(server, monkeypatch):
    (result,) = _execute(
        server, "SELECT SUSER_NAME() AS who, COUNT(*) AS n FROM dbo.people",
        "ro", monkeypatch)
    assert result.has_result_set and result.rowcount == 1
    assert _csv_rows(result.csv_path) == [["who", "n"], [LOGIN_PREFIX + "ro", "1"]]
    # The web grid reads these types. pyodbc gives Python types, not SQL names.
    assert result.col_types == {"who": "str(128)", "n": "int"}


@pytest.mark.parametrize("sql, tier, refusal", [
    ("INSERT INTO dbo.ledger (id, note) VALUES (11, N'tier probe')",
     "rw", "The INSERT permission was denied"),
    ("SELECT id, full_name INTO dbo.people_copy FROM dbo.people",
     "ddl", "CREATE TABLE permission denied"),
], ids=["insert", "select-into"])
def test_the_classified_tier_is_the_lowest_login_the_server_accepts(
        server, sql, tier, refusal):
    """Each login below the classified tier gets a refusal from the server,
    and the login of that tier runs the statement. SELECT INTO starts with
    SELECT but creates a table, so a read tier would get it wrong."""
    import pyodbc
    report = query_safety.analyze(sql, engine="mssql")
    assert not report.blocked and report.main_tier == tier
    for login_tier in TIERS:
        conn = mssql_exec.connect(HOST, PORT, DATABASE, *server.login(login_tier),
                                  timeout_sec=10)
        try:
            cur = conn.cursor()
            if TIERS.index(login_tier) < TIERS.index(tier):
                with pytest.raises(pyodbc.ProgrammingError, match=refusal):
                    cur.execute(sql)
            else:
                cur.execute(sql)
                assert cur.rowcount == 1
        finally:
            conn.rollback()
            conn.close()


def test_exec_is_refused_by_the_classifier_and_by_every_tier_login(server):
    import pyodbc
    report = query_safety.analyze("EXEC dbo.touch_ledger", engine="mssql")
    assert report.blocked
    assert report.blockers[0].startswith("EXEC / stored-procedure execution")
    for tier in TIERS:
        conn = mssql_exec.connect(HOST, PORT, DATABASE, *server.login(tier),
                                  timeout_sec=10)
        try:
            with pytest.raises(pyodbc.ProgrammingError,
                               match="The EXECUTE permission was denied"):
                conn.cursor().execute("EXEC dbo.touch_ledger")
        finally:
            conn.rollback()
            conn.close()
    assert server.query("SELECT COUNT(*) FROM dbo.ledger WHERE id = 0") == [(0,)]


def test_a_write_script_is_one_transaction(server, rw_showplan, monkeypatch):
    """The statements of a script commit together, and a statement that fails
    rolls back the statements before it."""
    import pyodbc
    results = _execute(
        server,
        "INSERT INTO dbo.ledger (id, note) VALUES (21, N'first'); "
        "UPDATE dbo.ledger SET note = N'second' WHERE id = 21",
        "rw", monkeypatch)
    assert [r.rowcount for r in results] == [1, 1]
    assert not any(r.has_result_set for r in results)
    assert server.query("SELECT note FROM dbo.ledger WHERE id = 21") == [("second",)]

    with pytest.raises(pyodbc.IntegrityError):
        _execute(server,
                 "INSERT INTO dbo.ledger (id, note) VALUES (31, N'first'); "
                 "INSERT INTO dbo.ledger (id, note) VALUES (31, N'same key')",
                 "rw", monkeypatch)
    # NOLOCK reads uncommitted rows, so an open transaction would show row 31.
    assert server.query(
        "SELECT COUNT(*) FROM dbo.ledger WITH (NOLOCK) WHERE id = 31") == [(0,)]
    assert server.locks_held("rw") == 0


def test_without_showplan_a_write_script_stops_and_changes_nothing(
        server, monkeypatch):
    """The logins that deploy/grant_mssql.sql creates hold no SHOWPLAN
    permission. For a statement that reads a table, the server then refuses
    the statement count, and it can roll back the open transaction too. A
    write needs the count, so the run stops, rolls back and commits nothing.
    Before the fix, the script committed only its last statement."""
    with pytest.raises(stmt_guard.CountUnavailable) as caught:
        _execute(
            server,
            "INSERT INTO dbo.ledger (id, note) VALUES (61, N'first'); "
            "UPDATE dbo.ledger SET note = N'second' WHERE id = 61",
            "rw", monkeypatch)
    assert "SHOWPLAN" in str(caught.value)
    assert server.query(
        "SELECT COUNT(*) FROM dbo.ledger WITH (NOLOCK) WHERE id = 61") == [(0,)]
    assert server.locks_held("rw") == 0


# --- time limit and Stop ------------------------------------------------------


def test_the_statement_timeout_ends_a_long_write_and_rolls_it_back(
        server, rw_showplan, monkeypatch):
    """SQL Server keeps the transaction open after a client timeout. The
    executor closes the connection, and the close rolls the transaction back."""
    import pyodbc
    started = time.monotonic()
    with pytest.raises(pyodbc.OperationalError) as caught:
        _execute(server,
                 "INSERT INTO dbo.ledger (id, note) VALUES (41, N'before'); "
                 "INSERT INTO dbo.ledger (id, note) "
                 f"SELECT 42, CAST(n AS nvarchar(100)) FROM ({SLOW_READ}) AS slow",
                 "rw", monkeypatch, timeout_sec=3)
    took = time.monotonic() - started
    assert caught.value.args[0] == "HYT00"
    assert 2.5 <= took < 30, took
    assert "Query timeout expired" in _shown(caught.value)
    assert server.query("SELECT COUNT(*) FROM dbo.ledger WITH (NOLOCK) "
                        "WHERE id IN (41, 42)") == [(0,)]
    assert server.locks_held("rw") == 0


def test_stop_cancels_a_running_query_through_the_cursor(server, monkeypatch):
    """Stop on SQL Server: `stop_backend` finds the running cursor in this
    process and cancels it. The query ends long before the statement timeout,
    and the executor reports the stop, not a database error."""
    report = query_safety.analyze(SLOW_READ, engine="mssql")
    assert not report.blocked and report.main_tier == "ro"
    user, password = server.login("ro")
    target, request = server.target(user), server.request()
    monkeypatch.setattr(executor, "_finalize", lambda *args, **kwargs: None)
    outcome = {}

    def run_request():
        started = time.monotonic()
        try:
            executor._run_mssql(None, request, target, "ro", report, user,
                                password, 60, 1000, 1024 * 1024)
        except Exception as exc:        # the stop, which the test expects
            outcome["error"] = exc
        outcome["took"] = time.monotonic() - started

    worker = threading.Thread(target=run_request, daemon=True)
    worker.start()
    session_id = None
    for _ in range(50):
        found = server.query(
            "SELECT r.session_id FROM sys.dm_exec_requests r "
            "JOIN sys.dm_exec_sessions s ON s.session_id = r.session_id "
            "CROSS APPLY sys.dm_exec_sql_text(r.sql_handle) t "
            "WHERE s.login_name = ? AND t.text LIKE '%CROSS JOIN sys.all_objects c%'",
            user)
        if found:
            session_id = found[0][0]
            break
        time.sleep(0.2)
    assert session_id, "the query did not start on the server"

    def requests_row(sql, params=None):
        # The requests row of a running SQL Server request: no backend pid.
        assert "SELECT backend_pid, engine_execution_id" in sql, sql
        return {"backend_pid": None, "engine_execution_id": None,
                "target_server_id": TARGET_ID, "executed_target_id": None,
                "database_name": DATABASE, "st": "executing"}

    monkeypatch.setattr(db, "fetch_one", requests_row)
    monkeypatch.setattr(targets, "get", lambda target_id: target)
    assert (cancellation.stop_backend(request["id"])
            == cancellation.CancelOutcome.CANCELLED)

    worker.join(30)
    assert not worker.is_alive()
    assert isinstance(outcome.get("error"), executor.MssqlStopped), outcome
    assert outcome["took"] < 30, outcome
    assert server.query("SELECT COUNT(*) FROM sys.dm_exec_requests "
                        "WHERE session_id = ?", session_id) == [(0,)]
    assert mssql_exec.cancel_running(request["id"]) == "absent"


# --- the server's own statement count ---------------------------------------


def test_the_server_counts_statements_only_for_a_login_with_showplan(server):
    """`stmt_guard` compiles the batch with SHOWPLAN_XML and counts statements.
    T-SQL needs no semicolon between two statements, and the server counts both.
    The tier logins hold no SHOWPLAN permission, so for a statement that reads
    a table the server gives no count and the guard lets it through."""
    two_without_semicolon = "SELECT id FROM dbo.ledger DELETE FROM dbo.ledger WHERE id = 1"
    assert query_safety.analyze(two_without_semicolon, engine="mssql").blocked
    sysadmin = server.admin(DATABASE)
    try:
        cur = sysadmin.cursor()
        assert stmt_guard._mssql_statement_count(cur, "SELECT id FROM dbo.ledger") == 1
        assert stmt_guard._mssql_statement_count(cur, two_without_semicolon) == 2
        with pytest.raises(stmt_guard.TooManyStatements):
            stmt_guard.check(cur, two_without_semicolon, engine="mssql")
        cur.execute("SELECT 5 AS five")        # SHOWPLAN is off again
        assert [tuple(r) for r in cur.fetchall()] == [(5,)]
    finally:
        sysadmin.close()

    conn = mssql_exec.connect(HOST, PORT, DATABASE, *server.login("rw"), timeout_sec=10)
    try:
        cur = conn.cursor()
        assert stmt_guard._mssql_statement_count(cur, two_without_semicolon) is None
        stmt_guard.check(cur, two_without_semicolon, engine="mssql")
    finally:
        conn.rollback()
        conn.close()


# --- what reaches the requester -------------------------------------------------


def test_sql_server_types_reach_the_result_file_and_pii_is_masked(server, monkeypatch):
    (result,) = _execute(
        server,
        "SELECT id, at_7, at_3, legacy, at_offset, guid, amount, label, contact, "
        "blob, blob_text FROM dbo.typed", "ro", monkeypatch)
    header, row = _csv_rows(result.csv_path)
    assert header == ["id", "at_7", "at_3", "legacy", "at_offset", "guid",
                      "amount", "label", "contact", "blob", "blob_text"]
    assert row == [
        "1",
        "2026-07-30 15:29:39.397127",        # the 7th digit: past what Python holds
        "2026-07-30 15:29:39.397",           # trimmed to the declared scale
        "2026-07-30 14:54:36.520",
        "2026-07-30 15:29:39.397127+03:00",
        "6F9619FF-8B86-D011-B42D-00C04FC964FF",
        "12345.6700",
        LABEL,
        "j***@example.com",                  # the value scan
        "0x00FF10",                          # binary that is not text: SSMS hex
        "j***@example.com",                  # the value scan reads UTF-8 in binary
    ]
    assert result.pii_masked == {"email"}

    # An alias does not hide a catalog column: the T-SQL parser finds its source.
    (aliased,) = _execute(server, "SELECT full_name AS shown FROM dbo.people",
                          "ro", monkeypatch)
    assert _csv_rows(aliased.csv_path) == [["shown"], ["J***** R**"]]
    assert aliased.pii_masked == {"name"}


def test_a_server_error_reaches_the_requester_scrubbed_and_the_value_hidden(
        server, rw_showplan, monkeypatch):
    """A unique-key error quotes the duplicate value. `errors.scrub` drops the
    driver prefix and hides the value, because the server read it from a row."""
    import pyodbc
    with pytest.raises(pyodbc.IntegrityError) as caught:
        _execute(server,
                 "INSERT INTO dbo.people (id, email_address, full_name) "
                 "VALUES (2, N'jordan.ray@example.com', N'Sam Doe')",
                 "rw", monkeypatch)
    raw = f"{type(caught.value).__name__}: {caught.value}"
    assert "(jordan.ray@example.com)" in raw
    shown = _shown(caught.value)
    assert "Cannot insert duplicate key in object 'dbo.people'" in shown
    assert "jordan.ray@example.com" not in shown
    assert "The duplicate key value is [hidden]" in shown
    assert "[Microsoft]" not in shown and "[SQL Server]" not in shown


# --- live table facts for the schema tools (M13) ----------------------------


def test_table_facts_reads_triggers_and_statistics_with_the_ro_login(server):
    """`mssql_exec.table_facts` with the RO login of the grant script: the
    triggers, the row count and the statistics objects, and no value of the
    table. The RO login has no VIEW DEFINITION, so a trigger comes back with
    its name and state and no text. A login with that right gets the text."""
    server.execute("CREATE TRIGGER dbo.people_touch ON dbo.people AFTER UPDATE "
                   "AS SET NOCOUNT ON")
    server.execute("DISABLE TRIGGER dbo.people_touch ON dbo.people")
    server.execute("CREATE STATISTICS people_name_stats ON dbo.people (full_name)")
    user, password = server.login("ro")
    facts = mssql_exec.table_facts(HOST, PORT, DATABASE, user, password, "dbo", "people")
    assert [(t["name"], t["enabled"]) for t in facts["triggers"]] == [("people_touch", False)]
    assert facts["triggers"][0]["def"] is None
    assert facts["rows"] == 1
    stats = {s["name"]: s for s in facts["stats"]}
    assert stats["people_name_stats"]["columns"] == ["full_name"]
    assert stats["people_name_stats"]["lastUpdated"] is not None
    text = repr(facts)
    assert "jordan" not in text.lower() and "Jordan Ray" not in text
    assert mssql_exec.table_facts(HOST, PORT, DATABASE, user, password, "dbo", "gone") is None
    full = mssql_exec.table_facts(HOST, PORT, DATABASE, "sa", os.environ["QH_MSSQL_SA_PASSWORD"],
                                  "dbo", "people")
    assert full["triggers"][0]["def"].startswith("CREATE TRIGGER dbo.people_touch")


# --- the audit comment (bot_config sql_audit_comment) ------------------------


def _batches_with(server, marker):
    """The text of the cached batches that hold `marker`, read as sysadmin."""
    rows = server.query(
        "SELECT t.text FROM sys.dm_exec_query_stats s "
        "CROSS APPLY sys.dm_exec_sql_text(s.sql_handle) t "
        "WHERE t.text LIKE ?", f"%{marker}%")
    return [r[0] for r in rows or []]


def test_the_audit_comment_reaches_the_server_in_front_of_a_query(
        server, bot_config, monkeypatch):
    """With the switch on, the server receives the comment and the statement as
    one text, the comment first."""
    from queryhub import profile_sync
    bot_config["sql_audit_comment"] = "on"
    monkeypatch.setattr(profile_sync, "lookup_email",
                        lambda _pid: "jordan.ray@example.com")
    request = server.request()
    (result,) = _execute(server, "SELECT COUNT(*) AS n FROM dbo.people", "ro",
                         monkeypatch, request=request)
    assert _csv_rows(result.csv_path) == [["n"], ["1"]]
    marker = f"req_id={request['id']} "
    texts = _batches_with(server, marker)
    assert any(t.startswith(f"/* queryhub (slack) {marker}by=jordan.ray@example.com */ "
                            "SELECT COUNT(*) AS n FROM dbo.people") for t in texts), texts


def test_a_comment_in_the_same_batch_goes_into_the_procedure_text(server):
    """Why a module statement gets the comment in its own batch: SQL Server
    keeps the whole batch, comment included, as the module's definition."""
    server.execute("/* queryhub (slack) req_id=1 by=x */ "
                   "CREATE PROCEDURE dbo.same_batch AS SELECT 1 AS a")
    (definition,) = server.query(
        "SELECT definition FROM sys.sql_modules "
        "WHERE object_id = OBJECT_ID(N'dbo.same_batch')")[0]
    assert definition.startswith("/* queryhub")


def test_a_view_gets_the_audit_comment_in_its_own_batch(
        server, bot_config, monkeypatch):
    """The server accepts the comment as a batch of its own, and the stored
    view text does not hold it."""
    from queryhub import profile_sync
    bot_config["sql_audit_comment"] = "on"
    monkeypatch.setattr(profile_sync, "lookup_email",
                        lambda _pid: "jordan.ray@example.com")
    sql = "CREATE VIEW dbo.audit_probe AS SELECT id FROM dbo.ledger"
    (result,) = _execute(server, sql, "ddl", monkeypatch)
    assert not result.has_result_set
    (definition,) = server.query(
        "SELECT definition FROM sys.sql_modules "
        "WHERE object_id = OBJECT_ID(N'dbo.audit_probe')")[0]
    assert definition == sql


def test_a_request_session_has_the_postgres_style_program_name(server, monkeypatch):
    """`_run` passes the request's session name to `_run_mssql`. SQL Server
    then shows the same `queryhub req=<id> by=<who>` as a PostgreSQL
    session's application_name."""
    name = "queryhub req=900777 by=U0AB12CD34"   # an email is masked in the result
    report = query_safety.analyze("SELECT APP_NAME() AS app", engine="mssql")
    user, password = server.login("ro")
    finished = {}
    monkeypatch.setattr(executor, "_finalize",
                        lambda client, request, results, *a, **k:
                        finished.__setitem__("results", results))
    executor._run_mssql(None, server.request(), server.target(user), "ro", report,
                        user, password, 30, 1000, 10 * 1024 * 1024, app_name=name)
    (result,) = finished["results"]
    assert _csv_rows(result.csv_path) == [["app"], [name]]


@pytest.mark.parametrize("sql, check", [
    ("CREATE VIEW dbo.guard_view AS SELECT id FROM dbo.ledger",
     "SELECT COUNT(*) FROM sys.views WHERE name = 'guard_view'"),
    ("CREATE PROCEDURE dbo.guard_proc AS BEGIN SELECT 1 AS a; SELECT 2 AS b; END",
     "SELECT COUNT(*) FROM sys.procedures WHERE name = 'guard_proc'"),
])
def test_the_statement_count_passes_a_module_with_a_body(server, monkeypatch, sql, check):
    """The DDL login can run SHOWPLAN. The server statement count reads a view
    or a procedure with its body as one statement, so QueryHub creates it."""
    user, password = server.login("ddl")
    conn = mssql_exec.connect(HOST, PORT, DATABASE, user, password, timeout_sec=10)
    try:
        assert stmt_guard._mssql_statement_count(conn.cursor(), sql) == 1
    finally:
        conn.close()
    _execute(server, sql, "ddl", monkeypatch)
    assert server.query(check) == [(1,)]


def test_a_statement_after_a_procedure_body_does_not_run(server):
    """The count reads `CREATE PROCEDURE ... AS SELECT 1; DROP TABLE ...` as one
    statement. That is safe: SQL Server stores the DROP in the procedure body
    and does not run it when the procedure is created. (query_safety refuses
    this text before the count, as an ambiguous statement.)"""
    sql = "CREATE PROCEDURE dbo.guard_tail AS SELECT 1 AS a; DROP TABLE dbo.typed"
    user, password = server.login("ddl")
    conn = mssql_exec.connect(HOST, PORT, DATABASE, user, password, timeout_sec=10)
    try:
        assert stmt_guard._mssql_statement_count(conn.cursor(), sql) == 1
    finally:
        conn.close()
    server.execute(sql)
    assert server.query("SELECT COUNT(*) FROM sys.tables WHERE name = 'typed'") == [(1,)]


# --- more than one result from one statement ---------------------------------
#
# A trigger without SET NOCOUNT ON sends a row count for each statement it
# runs, and it can send rows. The server sends those results BEFORE the count
# of the statement that fired the trigger. See executor._more_mssql_results.


@pytest.fixture
def trigger_tables(server):
    """dbo.w6_orders with an AFTER UPDATE trigger that writes 3 audit rows per
    row, returns two result sets, and throws when state is set to 99."""
    for sql in (
        "CREATE TABLE dbo.w6_orders (id int PRIMARY KEY, state int NOT NULL)",
        "CREATE TABLE dbo.w6_audit (id int NOT NULL)",
        "INSERT INTO dbo.w6_orders VALUES (1, 0), (2, 0), (3, 0)",
        "CREATE TRIGGER dbo.w6_orders_upd ON dbo.w6_orders AFTER UPDATE AS BEGIN "
        "INSERT INTO dbo.w6_audit SELECT i.id FROM inserted i "
        "CROSS JOIN (VALUES (1), (2), (3)) x(n); "
        "SELECT N'audited' AS note, COUNT(*) AS n FROM inserted; "
        "SELECT id FROM inserted ORDER BY id; "
        "IF EXISTS (SELECT 1 FROM inserted WHERE state = 99) "
        "THROW 50001, N'state 99 is not allowed', 1; END",
        # SET NOCOUNT ON, then rows: the trigger's set arrives BEFORE the
        # UPDATE's own count.
        "CREATE TABLE dbo.w6_quiet (id int PRIMARY KEY, state int NOT NULL)",
        "INSERT INTO dbo.w6_quiet VALUES (1, 0), (2, 0)",
        "CREATE TRIGGER dbo.w6_quiet_upd ON dbo.w6_quiet AFTER UPDATE AS BEGIN "
        "SET NOCOUNT ON; SELECT N'quiet' AS note, COUNT(*) AS n FROM inserted; END",
    ):
        server.execute(sql)
    yield
    for table in ("w6_orders", "w6_audit", "w6_quiet"):
        server.execute(f"DROP TABLE dbo.{table}")


def test_a_trigger_does_not_replace_the_row_count_and_its_rows_are_a_table(
        server, rw_showplan, trigger_tables, monkeypatch):
    results = _execute(
        server, "UPDATE dbo.w6_orders SET state = 1 WHERE id IN (1, 2)",
        "rw", monkeypatch)
    first, rows, ids = results
    # Before: the request said 6, the count of the trigger's audit insert.
    assert (first.set_no, first.rowcount, first.has_result_set) == (0, 2, False)
    assert [n["text"] for n in first.notices] == ["(6 rows affected)"]
    assert (rows.index, rows.set_no, rows.rowcount) == (1, 1, 1)
    assert "_q1s1_" in rows.csv_path.name
    assert _csv_rows(rows.csv_path) == [["note", "n"], ["audited", "2"]]
    assert (ids.set_no, ids.rowcount) == (2, 2)
    assert _csv_rows(ids.csv_path) == [["id"], ["1"], ["2"]]
    assert server.query("SELECT COUNT(*) FROM dbo.w6_audit") == [(6,)]
    assert server.locks_held("rw") == 0


def test_an_error_after_the_first_result_fails_the_request_and_rolls_back(
        server, rw_showplan, trigger_tables, monkeypatch):
    """Before: the executor read the first count, committed and reported 2 rows
    as a success. The server had rolled the statement back."""
    import pyodbc
    with pytest.raises(pyodbc.Error, match="state 99 is not allowed"):
        _execute(server, "UPDATE dbo.w6_orders SET state = 99 WHERE id IN (1, 2)",
                 "rw", monkeypatch)
    assert server.query("SELECT COUNT(*) FROM dbo.w6_orders WITH (NOLOCK) "
                        "WHERE state = 99") == [(0,)]
    assert server.query("SELECT COUNT(*) FROM dbo.w6_audit WITH (NOLOCK)") == [(0,)]
    assert server.locks_held("rw") == 0


def test_past_the_limit_a_result_set_is_dropped_and_the_request_says_so(
        server, rw_showplan, trigger_tables, monkeypatch, bot_config):
    bot_config["max_result_sets"] = "1"
    results = _execute(
        server, "UPDATE dbo.w6_orders SET state = 2 WHERE id = 3", "rw", monkeypatch)
    assert [(r.set_no, r.rowcount) for r in results] == [(0, 1), (1, 1)]
    assert [n["text"] for n in results[0].notices] == [
        "(3 rows affected)",
        "The statement sent 1 more result set. QueryHub keeps 1 per statement."]
    assert server.query("SELECT state FROM dbo.w6_orders WHERE id = 3") == [(2,)]


def test_a_trigger_set_that_arrives_first_does_not_take_the_row_count(
        server, rw_showplan, trigger_tables, monkeypatch):
    results = _execute(server, "UPDATE dbo.w6_quiet SET state = 1 WHERE id IN (1, 2)",
                       "rw", monkeypatch)
    first, rows = results
    assert (first.set_no, first.rowcount, first.has_result_set) == (0, 2, False)
    assert first.notices == []
    assert (rows.set_no, rows.rowcount) == (1, 1)
    assert "_q1s1_" in rows.csv_path.name
    assert _csv_rows(rows.csv_path) == [["note", "n"], ["quiet", "2"]]


def test_an_output_clause_is_still_the_write_s_own_result(
        server, rw_showplan, monkeypatch):
    results = _execute(
        server, "UPDATE dbo.ledger SET note = note OUTPUT inserted.id WHERE id = 21",
        "rw", monkeypatch)
    assert [(r.set_no, r.has_result_set) for r in results] == [(0, True)]


# --- a super-admin's EXEC --------------------------------------------------


@pytest.fixture
def exec_procs(server):
    """Two procedures that the DDL login may run, and SHOWPLAN for the DDL and
    RO logins, so that the server counts the statements of each EXEC.

    The EXECUTE grant is test setup only. The grant script does not give it:
    a target that wants it grants it per database.
    """
    ddl, ro = LOGIN_PREFIX + "ddl", LOGIN_PREFIX + "ro"
    for sql in (
        "CREATE TABLE dbo.w6b_items (id int PRIMARY KEY, state int NOT NULL)",
        "INSERT INTO dbo.w6b_items VALUES (1, 0), (2, 0)",
        # A set, a count, a set: the shape that was measured for `dbo.p2`.
        "CREATE PROCEDURE dbo.w6b_report AS BEGIN "
        "SELECT id FROM dbo.w6b_items ORDER BY id; "
        "UPDATE dbo.w6b_items SET state = state + 1 WHERE id = 1; "
        "SELECT N'done' AS note; END",
        "CREATE PROCEDURE dbo.w6b_fail AS BEGIN "
        "UPDATE dbo.w6b_items SET state = 99 WHERE id = 2; "
        "THROW 50002, N'the w6b procedure failed', 1; END",
        f"GRANT EXECUTE ON dbo.w6b_report TO [{ddl}]",
        f"GRANT EXECUTE ON dbo.w6b_fail TO [{ddl}]",
        f"GRANT SHOWPLAN TO [{ddl}]",
        f"GRANT SHOWPLAN TO [{ro}]",
    ):
        server.execute(sql)
    yield
    for sql in (f"REVOKE SHOWPLAN FROM [{ro}]", f"REVOKE SHOWPLAN FROM [{ddl}]",
                "DROP PROCEDURE dbo.w6b_fail", "DROP PROCEDURE dbo.w6b_report",
                "DROP TABLE dbo.w6b_items"):
        server.execute(sql)


def test_a_super_admin_exec_gives_each_set_its_own_table(
        server, exec_procs, monkeypatch):
    """The server counts the EXEC as one statement, not four. The first set
    stays result 1, the count goes to the messages, the last set is a table."""
    results = _execute(server, "EXEC dbo.w6b_report", "ddl", monkeypatch,
                       unrestricted=True)
    tables = [r for r in results if r.has_result_set]
    assert len(tables) == 2, [(r.set_no, r.rowcount) for r in results]
    assert _csv_rows(tables[0].csv_path) == [["id"], ["1"], ["2"]]
    assert _csv_rows(tables[1].csv_path) == [["note"], ["done"]]
    notices = [n["text"] for r in results for n in r.notices]
    assert "(1 row affected)" in notices
    assert server.query("SELECT state FROM dbo.w6b_items WHERE id = 1") == [(1,)]
    assert server.locks_held("ddl") == 0


def test_sp_help_runs_on_the_read_only_login(server, exec_procs, monkeypatch):
    """sp_help sends several sets. The read-only login may run it, and the
    server's statement count passes."""
    results = _execute(server, "EXEC sp_help 'dbo.people'", "ro", monkeypatch,
                       unrestricted=True)
    assert len([r for r in results if r.has_result_set]) >= 2


def test_an_exec_that_fails_rolls_back_its_write(server, exec_procs, monkeypatch):
    import pyodbc
    with pytest.raises(pyodbc.Error, match="the w6b procedure failed"):
        _execute(server, "EXEC dbo.w6b_fail", "ddl", monkeypatch,
                 unrestricted=True)
    assert server.query("SELECT state FROM dbo.w6b_items WITH (NOLOCK) "
                        "WHERE id = 2") == [(0,)]
    assert server.locks_held("ddl") == 0


# --- super-admin elevation: EXECUTE AS LOGIN and KILL -------------------------


SUPER_LOGIN = LOGIN_PREFIX + "admin"


@pytest.fixture
def super_login(server):
    """A DISABLED sysadmin login that the ddl login may impersonate, as the
    optional section of deploy/grant_mssql.sql creates it."""
    ddl_login = LOGIN_PREFIX + "ddl"
    password = f"Qh-{secrets.token_hex(12)}-Super1"
    cur = server.cursor
    _drop_super_login(cur, ddl_login)
    cur.execute(f"CREATE LOGIN [{SUPER_LOGIN}] WITH PASSWORD = N'{password}'")
    cur.execute(f"ALTER LOGIN [{SUPER_LOGIN}] DISABLE")
    cur.execute(f"ALTER SERVER ROLE sysadmin ADD MEMBER [{SUPER_LOGIN}]")
    cur.execute(f"GRANT IMPERSONATE ON LOGIN::[{SUPER_LOGIN}] TO [{ddl_login}]")
    yield SUPER_LOGIN
    _drop_super_login(cur, ddl_login)


def _drop_super_login(cur, ddl_login: str) -> None:
    """Drop the super login. A login that is the target of IMPERSONATE, or that
    granted a permission, cannot be dropped (error 15173), so revoke first."""
    cur.execute(f"SELECT SUSER_ID(N'{SUPER_LOGIN}')")
    if cur.fetchone()[0] is None:
        return
    cur.execute(
        "SELECT p.permission_name, p.class_desc, t.name, g.name "
        "FROM sys.server_permissions AS p "
        "JOIN sys.server_principals AS g ON g.principal_id = p.grantee_principal_id "
        "LEFT JOIN sys.server_principals AS t ON t.principal_id = p.major_id "
        "AND p.class_desc = 'SERVER_PRINCIPAL' "
        f"WHERE p.grantor_principal_id = SUSER_ID(N'{SUPER_LOGIN}') "
        f"OR (p.class_desc = 'SERVER_PRINCIPAL' AND p.major_id = SUSER_ID(N'{SUPER_LOGIN}'))")
    for permission, class_desc, target, grantee in cur.fetchall():
        on = f" ON LOGIN::[{target}]" if class_desc == "SERVER_PRINCIPAL" else ""
        cur.execute(f"REVOKE {permission}{on} FROM [{grantee}] CASCADE")
    cur.execute(f"DROP LOGIN [{SUPER_LOGIN}]")


def test_the_super_path_runs_as_the_super_login_and_keeps_the_original(
        server, super_login, monkeypatch):
    """SELECT INTO is ddl. It records who ran it: the super login, entered
    from the ddl login, with sysadmin."""
    _execute(server,
             "SELECT SUSER_SNAME() AS who, ORIGINAL_LOGIN() AS orig, "
             "IS_SRVROLEMEMBER('sysadmin') AS sa INTO dbo.qh_whoami",
             "ddl", monkeypatch, super_login=super_login)
    try:
        assert server.query("SELECT who, orig, sa FROM dbo.qh_whoami") == [
            (super_login, LOGIN_PREFIX + "ddl", 1)]
    finally:
        server.execute("DROP TABLE IF EXISTS dbo.qh_whoami")


def test_the_next_connection_after_the_super_path_is_not_elevated(
        server, super_login, monkeypatch):
    """With pyodbc pooling on, the EXECUTE AS context came back on the next
    connection of the same login. Pooling is off, so it does not."""
    _execute(server,
             "SELECT 1 AS one INTO dbo.qh_elevated_once", "ddl", monkeypatch,
             super_login=super_login)
    server.execute("DROP TABLE IF EXISTS dbo.qh_elevated_once")
    conn = mssql_exec.connect(HOST, PORT, DATABASE, *server.login("ddl"),
                              timeout_sec=10)
    try:
        cur = conn.cursor()
        cur.execute("SELECT SUSER_SNAME(), IS_SRVROLEMEMBER('sysadmin')")
        assert tuple(cur.fetchone()) == (LOGIN_PREFIX + "ddl", 0)
    finally:
        conn.close()


def test_kill_ends_another_session_on_the_super_path(
        server, super_login, monkeypatch):
    import pyodbc
    victim = mssql_exec.connect(HOST, PORT, DATABASE, *server.login("rw"),
                                timeout_sec=10)
    try:
        spid = mssql_exec.current_spid(victim.cursor())
        (result,) = _execute(server, f"KILL {spid};", "ddl", monkeypatch,
                             unrestricted=True, super_login=super_login)
        assert result.leading == "KILL"
        with pytest.raises(pyodbc.Error):
            victim.cursor().execute("SELECT 1")
    finally:
        try:
            victim.close()
        except pyodbc.Error:
            pass


def test_kill_is_refused_by_the_server_without_the_super_path(
        server, monkeypatch):
    """The ddl login alone has no KILL permission (error 6102), and the
    session it named keeps running."""
    import pyodbc
    victim = mssql_exec.connect(HOST, PORT, DATABASE, *server.login("rw"),
                                timeout_sec=10)
    try:
        spid = mssql_exec.current_spid(victim.cursor())
        with pytest.raises(pyodbc.Error, match="KILL"):
            _execute(server, f"KILL {spid};", "ddl", monkeypatch,
                     unrestricted=True)
        cur = victim.cursor()
        cur.execute("SELECT 1")
        assert cur.fetchone()[0] == 1
    finally:
        victim.close()


def test_kill_is_refused_by_the_classifier_for_everyone_else():
    assert query_safety.analyze("KILL 53", engine="mssql").blocked


# --- super-admin session statements (operator, 2026-12-20) --------------------
# They run on the super path, as in production: the super login has SHOWPLAN
# through sysadmin, so the server counts the statements of the batch.


def test_a_super_admin_script_with_declare_runs_as_one_batch(server, super_login, monkeypatch):
    """A T-SQL variable lives for one batch, so the script goes to the server
    as one batch. Each result becomes a table, a row count or a message."""
    try:
        results = _execute(
            server,
            "DECLARE @id int = 61; "
            "INSERT INTO dbo.ledger (id, note) VALUES (@id, N'declared'); "
            "SELECT id, note FROM dbo.ledger WHERE id = @id; "
            "PRINT 'done'",
            "ddl", monkeypatch, unrestricted=True,
            super_login=super_login)
        tables = [r for r in results if r.has_result_set]
        assert len(tables) == 1
        assert _csv_rows(tables[0].csv_path) == [["id", "note"], ["61", "declared"]]
        notices = [n["text"] for r in results for n in r.notices]
        assert "done" in notices
        assert server.query("SELECT note FROM dbo.ledger WHERE id = 61") == [
            ("declared",)]
        assert server.locks_held("ddl") == 0
    finally:
        server.execute("DELETE FROM dbo.ledger WHERE id = 61")


def test_a_super_admin_cursor_reads_into_a_variable(server, super_login, monkeypatch):
    results = _execute(
        server,
        "DECLARE @id int; "
        "DECLARE c CURSOR LOCAL FAST_FORWARD FOR "
        "SELECT TOP 1 id FROM dbo.ledger ORDER BY id; "
        "OPEN c; FETCH NEXT FROM c INTO @id; CLOSE c; DEALLOCATE c; "
        "SET @id += 1000; "
        "SELECT @id AS shifted",
        "ddl", monkeypatch, unrestricted=True,
            super_login=super_login)
    first = server.query("SELECT TOP 1 id FROM dbo.ledger ORDER BY id")[0][0]
    tables = [r for r in results if r.has_result_set]
    assert _csv_rows(tables[-1].csv_path) == [["shifted"], [str(first + 1000)]]


def test_throw_fails_the_script_and_rolls_back_its_write(server, super_login, monkeypatch):
    import pyodbc
    with pytest.raises(pyodbc.Error, match="stop here"):
        _execute(server,
                 "INSERT INTO dbo.ledger (id, note) VALUES (62, N'thrown'); "
                 "THROW 50001, N'stop here', 1",
                 "ddl", monkeypatch, unrestricted=True,
            super_login=super_login)
    assert server.query(
        "SELECT COUNT(*) FROM dbo.ledger WITH (NOLOCK) WHERE id = 62") == [(0,)]
    assert server.locks_held("ddl") == 0


def test_dbcc_and_waitfor_run_for_a_super_admin(server, super_login, monkeypatch):
    results = _execute(server, "DBCC USEROPTIONS", "ddl", monkeypatch,
                       unrestricted=True, super_login=super_login)
    rows = _csv_rows([r for r in results if r.has_result_set][0].csv_path)
    assert ["textsize", "2147483647"] in rows or any(r[0] == "textsize" for r in rows)
    started = time.monotonic()
    _execute(server, "WAITFOR DELAY '00:00:01'", "ddl", monkeypatch,
             unrestricted=True, super_login=super_login)
    assert time.monotonic() - started >= 1


# --- super-admin control flow, GO and session commands (operator, 2026-12-20) --


def test_a_while_loop_and_try_catch_run_as_one_batch(server, super_login, monkeypatch):
    results = _execute(
        server,
        "DECLARE @i int = 0;\n"
        "WHILE @i < 5\nBEGIN\n  SET @i += 1;\n  IF @i = 3 BREAK;\nEND\n"
        "BEGIN TRY\n  RAISERROR('boom', 16, 1);\nEND TRY\n"
        "BEGIN CATCH\n  SELECT @i AS i, ERROR_MESSAGE() AS err;\nEND CATCH",
        "ddl", monkeypatch, unrestricted=True, super_login=super_login)
    tables = [_csv_rows(r.csv_path) for r in results if r.csv_path is not None]
    assert tables[-1] == [["i", "err"], ["3", "boom"]]


def test_go_runs_batches_in_order_and_repeats_one(server, super_login, monkeypatch):
    try:
        _execute(server,
                 "CREATE TABLE dbo.qh_go (id int IDENTITY PRIMARY KEY, note nvarchar(20));\n"
                 "GO\n"
                 "INSERT INTO dbo.qh_go (note) VALUES (N'again');\n"
                 "GO 3\n",
                 "ddl", monkeypatch, unrestricted=True, super_login=super_login)
        assert server.query("SELECT COUNT(*) FROM dbo.qh_go") == [(3,)]
    finally:
        server.execute("DROP TABLE IF EXISTS dbo.qh_go")


def test_save_tran_rolls_back_to_the_savepoint_only(server, super_login, monkeypatch):
    try:
        _execute(server,
                 "SET NOCOUNT ON; "
                 "INSERT INTO dbo.ledger (id, note) VALUES (71, N'kept'); "
                 "SAVE TRAN s1; "
                 "INSERT INTO dbo.ledger (id, note) VALUES (72, N'undone'); "
                 "ROLLBACK TRAN s1",
                 "ddl", monkeypatch, unrestricted=True, super_login=super_login)
        assert server.query("SELECT id FROM dbo.ledger WHERE id IN (71, 72)") == [(71,)]
        assert server.locks_held("ddl") == 0
    finally:
        server.execute("DELETE FROM dbo.ledger WHERE id IN (71, 72)")


def test_reconfigure_and_create_database_run_in_autocommit(
        server, super_login, monkeypatch):
    name = DATABASE + "_ac"
    try:
        _execute(server,
                 "EXEC sp_configure 'show advanced options', 1; RECONFIGURE",
                 "ddl", monkeypatch, unrestricted=True, super_login=super_login)
        _execute(server, f"CREATE DATABASE [{name}]", "ddl", monkeypatch,
                 unrestricted=True, super_login=super_login)
        assert server.query(f"SELECT COUNT(*) FROM sys.databases WHERE name = N'{name}'") == [(1,)]
        results = _execute(server, f"USE [{name}]; SELECT DB_NAME() AS db", "ddl",
                           monkeypatch, unrestricted=True, super_login=super_login)
        rows = _csv_rows([r for r in results if r.has_result_set][0].csv_path)
        assert rows == [["db"], [name]]
    finally:
        server.execute(f"IF DB_ID(N'{name}') IS NOT NULL DROP DATABASE [{name}]")
