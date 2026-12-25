"""SQL Server (MSSQL) execution helpers — pyodbc via the Microsoft ODBC
Driver 18.

Deliberately isolated from the Postgres executor path. The bot's Postgres
execution stays on its raw psycopg connection, byte-identical; the executor
dispatches here ONLY for an `engine='mssql'` target — and only once mssql is
added to `engines.WIRED_ENGINES` and this path has been validated against a
real host. Until then a mssql target fails closed in the executor.

`pyodbc` is an OPTIONAL dependency (`pip install '.[mssql]'`) and the host
needs the system `msodbcsql18` driver, so pyodbc is imported LAZILY — a
Postgres-only host never has to have it installed.

Tier model is identical to Postgres: the caller selects the RO / RW / DDL
login (targets.get_credentials) by the query's classified tier; connection,
timeout, and statement execution are the only engine-specific parts.
"""
from __future__ import annotations

import logging
import re
import struct
import threading
from datetime import datetime, timedelta, timezone

from . import config as cfg
from . import db

log = logging.getLogger(__name__)


# --- Stop: reach the cursor of a running request ---------------------------
#
# SQL Server gives QueryHub no backend pid to signal, so Stop reaches the
# running statement through its pyodbc cursor. `Cursor.cancel()` sends an ODBC
# SQLCancel, and pyodbc documents it as safe to call from another thread. The
# blocked execute then fails with HY008 ("Operation canceled").
#
# Two ways in:
#  - Same process: `cancel_running()` finds the cursor in `_RUNNING`.
#  - Other process: the watch thread reads `cancel_requested_at` every
#    `_STOP_POLL_SEC` seconds and cancels the cursor itself.

#: How often the watch thread asks the bot DB whether somebody pressed Stop.
_STOP_POLL_SEC = 2.0

_RUNNING: dict[int, "RunningRequest"] = {}
_RUNNING_LOCK = threading.Lock()


class RunningRequest:
    """The cursor of one running SQL Server request, so that Stop can reach it.

    Use it as a context manager around the statements and the commit. It
    registers the cursor on entry and removes it on exit. With `is_cancelled`,
    it also runs the watch thread.

    The state moves from "running" to "cancelled" or to "committing", never
    back. A stop that arrives after `begin_commit()` does nothing, and a
    commit after a stop does not start. So a write is never both stopped and
    committed.
    """

    def __init__(self, request_id: int, cur, *, is_cancelled=None,
                 poll_sec: float = _STOP_POLL_SEC):
        self.request_id = request_id
        self._cur = cur
        self._is_cancelled = is_cancelled
        self._poll_sec = poll_sec
        self._lock = threading.Lock()
        self._state = "running"
        self._done = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def cancelled(self) -> bool:
        return self._state == "cancelled"

    def cancel(self) -> str:
        """Cancel the running statement. Returns "cancelled", or "too_late"
        when the commit has already started."""
        with self._lock:
            if self._state == "committing":
                return "too_late"
            already = self._state == "cancelled"
            self._state = "cancelled"
        if not already:
            try:
                self._cur.cancel()
            except Exception:
                # The state is set, so the executor stops before the next
                # statement and before the commit.
                log.warning("mssql: cursor cancel failed for request %s",
                            self.request_id, exc_info=True)
        return "cancelled"

    def begin_commit(self) -> bool:
        """Close the door on Stop. False when a stop got in first."""
        with self._lock:
            if self._state == "cancelled":
                return False
            self._state = "committing"
            return True

    def __enter__(self) -> "RunningRequest":
        with _RUNNING_LOCK:
            _RUNNING[self.request_id] = self
        if self._is_cancelled is not None:
            self._thread = threading.Thread(
                target=self._watch, daemon=True,
                name=f"mssql-stop-{self.request_id}")
            self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._done.set()
        with _RUNNING_LOCK:
            if _RUNNING.get(self.request_id) is self:
                del _RUNNING[self.request_id]
        t, self._thread = self._thread, None
        if t is not None and t is not threading.current_thread():
            t.join(timeout=2)

    def _watch(self) -> None:
        while not self._done.wait(self._poll_sec):
            try:
                asked = self._is_cancelled()
            except Exception:
                log.debug("mssql: stop poll failed for request %s",
                          self.request_id, exc_info=True)
                continue
            if asked:
                self.cancel()
                return


def cancel_running(request_id: int) -> str:
    """Cancel the request if it runs in this process.

    Returns "cancelled", "too_late" (the commit has started) or "absent"
    (the request does not run in this process)."""
    with _RUNNING_LOCK:
        run = _RUNNING.get(request_id)
    if run is None:
        return "absent"
    return run.cancel()


def open_transactions(cur) -> int:
    """@@TRANCOUNT of the session. A SELECT without a table does not start an
    implicit transaction, so the read does not change the answer."""
    cur.execute("SELECT @@TRANCOUNT")
    row = cur.fetchone()
    return int(row[0]) if row else 0

# SQL_SS_TIMESTAMPOFFSET. pyodbc ships no mapping for it, so *any* query touching
# a `datetimeoffset` column died outright:
#
#   pyodbc.ProgrammingError: ('ODBC SQL type -155 is not yet supported.
#                              column-index=6 type=-155', 'HY106')
#
# Not a formatting nicety — `SELECT SYSDATETIMEOFFSET()` and every table holding
# a `datetimeoffset` were unusable through the gateway, and the failure came
# from the driver rather than from anything a user could see and avoid. Found
# while probing sub-second precision, 2026-07-30.
SQL_SS_TIMESTAMPOFFSET = -155

# The ODBC struct behind that type, verified against the server's OWN rendering
# rather than taken from documentation (2026-07-30, against a live SQL Server):
# 20 bytes, little-endian, six shorts, then a 4-byte fraction in NANOSECONDS,
# then the signed offset. Both offset fields carry the sign, so a negative zone
# arrives as (-5, -30) and the timedelta comes out right — checked with
# TODATETIMEOFFSET rather than assumed.
#
#   raw   ea0707001e000f001d00270078b0ab1703000000
#   SQL   2026-07-30 15:29:39.3971278 +03:00
#   ours  2026-07-30 15:29:39.397127+03:00
#
# The seventh digit is lost coming in: datetimeoffset(7) counts 100ns ticks and a
# Python datetime carries microseconds. That is the transport's ceiling, not a
# choice, and `cell_format` deliberately does not pad it back.
_DTO_STRUCT = "<6hI2h"


def parse_datetimeoffset(value):
    """pyodbc output converter for `datetimeoffset` -> timezone-aware datetime.

    Fail-VISIBLE, which is the deliberate middle of three bad options: raising
    would reproduce the bug this fixes (a query that already produced rows dies
    at fetch), and returning None would erase a value while claiming success. The
    struct is fixed by the ODBC spec so this should never miss; if it somehow
    does, the cell shows hex — obviously not a timestamp, and traceable to a row.
    """
    if value is None:
        return None
    try:
        y, mo, d, h, mi, s, frac_ns, tz_h, tz_m = struct.unpack(_DTO_STRUCT, value)
        return datetime(y, mo, d, h, mi, s, frac_ns // 1000,
                        timezone(timedelta(hours=tz_h, minutes=tz_m)))
    except Exception:
        log.warning("unparseable datetimeoffset (%s bytes) — passed through as hex",
                    len(value) if value is not None else "?", exc_info=True)
        try:
            return value.hex()
        except Exception:
            return None

# Microsoft ODBC Driver 18 for SQL Server. Kept as a constant so a host with
# a different installed driver version can override it via bot_config
# (mssql_odbc_driver) without a code change.
_DEFAULT_DRIVER = "ODBC Driver 18 for SQL Server"

# Connect timeout (seconds) — the TCP/login handshake bound, separate from the
# per-query statement timeout. Matches the Postgres path's hardcoded 15s.
_CONNECT_TIMEOUT = 15


def _brace(value: object) -> str:
    """Brace-quote an ODBC connection-string value so special characters
    (``;`` ``{`` ``}`` ``=``) in a password / identifier can't break out of
    the field. ODBC escapes a literal ``}`` by doubling it."""
    return "{" + str(value).replace("}", "}}") + "}"


def odbc_connection_string(
    host: str,
    port: int,
    database: str,
    user: str,
    password: str,
    *,
    driver: str | None = None,
    encrypt: bool = True,
    trust_server_cert: bool = False,
    connect_timeout: int = _CONNECT_TIMEOUT,
    app_name: str = "queryhub",
    application_intent: str | None = None,
    multi_subnet_failover: bool = True,
) -> str:
    """Build a pyodbc/ODBC connection string for a SQL Server target.

    TLS is on by default (``Encrypt=yes``). ``trust_server_cert`` controls
    whether the server certificate must chain to a trusted CA (default: it
    must — verify). Set it True per-target only for a server with a private/
    self-signed cert, the same deliberate trade-off the Postgres side makes
    with ``sslmode=require`` on RDS. UID/PWD/DATABASE are brace-quoted so a
    special-char password can't inject extra keywords.

    ``application_intent="ReadOnly"`` makes an Availability-Group listener
    route the connection to a READABLE SECONDARY (read-only routing). The
    executor sets it for RO-tier queries so reads land on the replica, and
    leaves it off for RW/DDL so they reach the primary. ``multi_subnet_
    failover`` is recommended for an AG listener (parallel connect to all
    listener IPs = fast failover across subnets); on by default.
    """
    drv = driver or (cfg.get_setting("mssql_odbc_driver", "") or _DEFAULT_DRIVER)
    parts = [
        f"DRIVER={{{drv}}}",
        f"SERVER={host},{int(port)}",
        f"DATABASE={_brace(database)}",
        f"UID={_brace(user)}",
        f"PWD={_brace(password)}",
        f"Encrypt={'yes' if encrypt else 'no'}",
        f"TrustServerCertificate={'yes' if trust_server_cert else 'no'}",
        f"Connection Timeout={int(connect_timeout)}",
        # Braced: the per-request name holds spaces and "=" (see connect()).
        f"APP={_brace(app_name)}",
    ]
    if application_intent:
        parts.append(f"ApplicationIntent={application_intent}")
    if multi_subnet_failover:
        parts.append("MultiSubnetFailover=yes")
    return ";".join(parts) + ";"


# Two more type codes pyodbc will not dispatch, with the same consequence as
# datetimeoffset: one such column and the WHOLE query dies, however healthy the
# other columns are.
#
#   -16   SQL_VARIANT   a column that holds a different type per row
#   -151  SQL_SS_UDT    hierarchyid, geography, geometry
#
# Measured on the live SQL Server 2026-07-30, and the two behave differently:
#
#   sql_variant('merhaba')  -> 'merhaba' (str)        already decoded
#   sql_variant(1234.56)    -> Decimal('1234.56')     already decoded
#   hierarchyid '/1/2/3/'   -> b'\x5b\x5e'            opaque
#   geography Point         -> b'\xe6\x10\x00\x00…'   opaque
#
# So SQL_VARIANT needs nothing but permission: the driver decodes the underlying
# value and pyodbc merely refuses to route the type. Handing it straight through
# is a complete fix, not a workaround.
#
# The UDTs are genuinely opaque — SQL Server's own serialisation, not standard
# WKB — so the readable form has to come from the server (`col.ToString()`,
# `col.STAsText()`). Rendering the bytes as hex is the honest stand-in: it does
# not pretend to be a value, and it means no query fails outright. Teaching the
# rewriter to wrap these columns server-side is the real answer and is filed as
# follow-up work.
SQL_VARIANT = -16
SQL_SS_UDT = -151


# ---- making the UDTs readable, by asking the server -------------------------
#
# The follow-up the comment above filed. Hex is honest but useless: nobody reads
# 0xE6100000010CE2E995B20C8144400A68226C78FA3C as a coordinate. SQL Server will
# render it — `col.ToString()` — so the readable form comes from the only place
# that can produce it correctly.
#
# Measured on the live SQL Server 2025 (17.0.4060.2), which is what makes this
# shippable rather than plausible:
#
#   raw                        geography -> 0xE6100000010CE2E99…   hierarchyid -> 0x5B5E
#   sp_describe_first_result_set          -> system_type_name = geography / hierarchyid
#   SELECT qh.g.ToString() … FROM (q) qh  -> POINT (28.9784 41.0082) and /1/2/3/
#   SELECT * FROM (SELECT 1 a ORDER BY a) -> rejected: "The ORDER BY clause is
#                                            invalid in views, inline functions…"
#
# That last line is why this cannot be unconditional: a top-level ORDER BY — very
# common — makes the query unwrappable, and detecting one reliably would mean
# parsing T-SQL. So the server decides: try the wrapped form, and if it is
# rejected, run the original and say why the column is hex. RO only, because
# running a statement that might be refused is only free when it has no effects.
UDT_TYPE_NAMES = frozenset({"geography", "geometry", "hierarchyid"})


def describe_columns(cur, sql: str) -> list[tuple[str, str]] | None:
    """[(column name, SQL Server type name)] for `sql`, WITHOUT running it.

    `sp_describe_first_result_set` compiles the statement and returns its result
    shape — no execution, no side effects. None when the server declines (a
    statement it cannot describe, an older server, no permission); the caller
    then simply does not wrap.
    """
    try:
        cur.execute("EXEC sp_describe_first_result_set @tsql = ?, @params = NULL, "
                    "@browse_information_mode = 0", sql)
        names = [d[0] for d in cur.description]
        i_name, i_type = names.index("name"), names.index("system_type_name")
        return [(r[i_name], (r[i_type] or "").lower()) for r in cur.fetchall()]
    except Exception:
        log.info("sp_describe_first_result_set declined — not wrapping UDT "
                 "columns for this statement", exc_info=True)
        return None


def wrap_udt_projection(sql: str, cols: list[tuple[str, str]]) -> str | None:
    """`sql` re-projected so UDT columns come back as text, or None to leave it.

    None — meaning "run the original" — whenever re-projection would change what
    the query returns rather than just how one column is rendered:

      * no UDT column, so there is nothing to gain;
      * an unnamed column (`SELECT geography::Point(…)` with no alias): the
        wrapper has no name to select it by, and inventing one would rename a
        column the caller asked for;
      * a duplicated name (`SELECT a.id, b.id`): `qh.[id]` is ambiguous, and
        picking one of them silently drops the other.
    """
    if not cols or not any(ty in UDT_TYPE_NAMES for _, ty in cols):
        return None
    names = [n for n, _ in cols]
    if any(not n for n in names) or len(set(names)) != len(names):
        return None
    parts = []
    for name, ty in cols:
        ident = "[" + name.replace("]", "]]") + "]"
        parts.append(f"qh.{ident}.ToString() AS {ident}"
                     if ty in UDT_TYPE_NAMES else f"qh.{ident}")
    return "SELECT " + ", ".join(parts) + "\nFROM (\n" + sql + "\n) AS qh"



def passthrough_or_hex(value):
    """Return an already-decoded value untouched; render raw bytes as hex.

    Deliberately does NOT try to parse the bytes. A wrong parse of a geography
    blob would put a plausible, wrong coordinate in front of someone — far worse
    than an obviously-opaque `0xE610…` that says "ask the server to convert
    this". Never raises.
    """
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray, memoryview)):
        try:
            return "0x" + bytes(value).hex().upper()
        except Exception:
            log.warning("could not hex-render a UDT value", exc_info=True)
            return None
    return value


def trusts_server_cert(host: str | None) -> bool:
    """True when a connection to `host` skips the certificate check.

    The TLS host lists (config.target_tls_rule) name servers one at a time;
    `mssql_trust_server_cert` is the default for the rest. With an IP address
    for a host, verification needs the certificate to name that address."""
    rule = cfg.target_tls_rule(host)
    if rule is None:
        return cfg.get_bool("mssql_trust_server_cert", False)
    return not rule


def _pooling_off(pyodbc) -> None:
    """Turn off ODBC connection pooling for this process.

    Measured on SQL Server 2022 with pooling on: an `EXECUTE AS LOGIN` context
    stayed on the next pooled connection of the same login, after close. Pooling
    on also broke transactions when autocommit-on and autocommit-off
    connections were mixed. pyodbc reads the flag at the first connect only,
    so this runs before every connect and is a no-op after the first one."""
    if getattr(pyodbc, "pooling", False):
        pyodbc.pooling = False


# A login name that goes into `EXECUTE AS LOGIN`: plain identifier characters
# only (no domain backslash, no brackets, no quotes), at most 128 (sysname).
_PLAIN_LOGIN_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")


def execute_as_login_sql(login: str) -> str:
    """`EXECUTE AS LOGIN = N'<login>' WITH NO REVERT` for a plain login name.

    WITH NO REVERT: the user's SQL cannot go back to the ddl login, and a
    later REVERT fails (error 15196). Raises ValueError for any other name."""
    if not login or not _PLAIN_LOGIN_NAME.match(login):
        raise ValueError(
            "The super-admin login name of this target is not a plain name. "
            "Use only letters, digits and underscores.")
    quoted = login.replace("'", "''")
    return f"EXECUTE AS LOGIN = N'{quoted}' WITH NO REVERT"


def impersonation_grant_hint(login: str, ddl_login: str) -> str:
    """The GRANT that makes `EXECUTE AS LOGIN = <login>` work for the ddl
    login. For an error message to a super-admin."""
    return (f"GRANT IMPERSONATE ON LOGIN::[{login}] TO [{ddl_login}]")


def current_spid(cur) -> int | None:
    """@@SPID of the session of `cur`."""
    cur.execute("SELECT @@SPID")
    row = cur.fetchone()
    return int(row[0]) if row and row[0] is not None else None


def connect(
    host: str,
    port: int,
    database: str,
    user: str,
    password: str,
    *,
    timeout_sec: int,
    read_only: bool = False,
    trust_server_cert: bool | None = None,
    multi_subnet_failover: bool | None = None,
    app_name: str = "queryhub",
):
    """Open a SQL Server connection (autocommit off, so the caller controls
    the transaction like the Postgres path). `timeout_sec` is the per-query
    statement timeout. `read_only=True` adds ApplicationIntent=ReadOnly so an
    AG listener routes to a readable secondary — the executor sets it for
    RO-tier queries and leaves it off for RW/DDL (which must hit the primary).
    Raises if pyodbc / the ODBC driver isn't installed — the caller must have
    gated on engines.is_executable('mssql') first.

    `app_name` becomes the session's `program_name`. The executor passes the
    same name that a PostgreSQL request session gets as `application_name`
    (`queryhub req=<id> by=<email>`), so both engines name a request alike."""
    import pyodbc  # lazy: optional dependency, only on MSSQL-serving hosts

    _pooling_off(pyodbc)
    if trust_server_cert is None:
        trust_server_cert = trusts_server_cert(host)
    if multi_subnet_failover is None:
        multi_subnet_failover = cfg.get_bool("mssql_multi_subnet_failover", True)
    conn = pyodbc.connect(
        odbc_connection_string(
            host, port, database, user, password,
            trust_server_cert=trust_server_cert,
            application_intent=("ReadOnly" if read_only else None),
            multi_subnet_failover=multi_subnet_failover,
            app_name=app_name,
        ),
        timeout=_CONNECT_TIMEOUT,
        autocommit=False,
    )
    # Per-query timeout (seconds). pyodbc maps this to SQLSetStmtAttr
    # QUERY_TIMEOUT, the T-SQL analogue of Postgres' statement_timeout.
    conn.timeout = int(timeout_sec)
    # Registered on the CONNECTION, so it covers every cursor and every code
    # path that opens a SQL Server connection through this module — the
    # executor, read-routing discovery, AG topology, connection tests. A
    # per-cursor registration would leave whichever path forgot it still broken.
    conn.add_output_converter(SQL_SS_TIMESTAMPOFFSET, parse_datetimeoffset)
    conn.add_output_converter(SQL_VARIANT, passthrough_or_hex)
    conn.add_output_converter(SQL_SS_UDT, passthrough_or_hex)
    return conn


# Statement execution + result streaming is NOT duplicated here: the executor's
# _run_mssql reuses the cursor-agnostic _execute_main_statement (which streams
# to CSV/XLSX with PII masking + row/size caps) by passing it a pyodbc cursor,
# so SQL Server results go through the exact same shared path as Postgres.


# --- Availability Group topology discovery ---------------------------------
# The target host is an AG LISTENER (a single VNN/VIP that routes to whichever
# replica is primary, and — with ApplicationIntent=ReadOnly — to a readable
# secondary). Given the listener + a login, enumerate the replicas so
# onboarding can confirm the topology + that read-only routing is configured.
# Read-only catalog/DMV query; run it WITHOUT ApplicationIntent so it lands on
# the primary, where the *_states DMVs are fully populated.
_AG_TOPOLOGY_SQL = """
SELECT ag.name                                   AS ag_name,
       ar.replica_server_name                    AS replica,
       ars.role_desc                             AS role,
       ar.availability_mode_desc                 AS availability_mode,
       ar.secondary_role_allow_connections_desc  AS readable_secondary,
       arl.dns_name                              AS listener,
       arl.port                                  AS listener_port
  FROM sys.availability_groups ag
  JOIN sys.availability_replicas ar
       ON ar.group_id = ag.group_id
  JOIN sys.dm_hadr_availability_replica_states ars
       ON ars.replica_id = ar.replica_id
  LEFT JOIN sys.availability_group_listeners arl
       ON arl.group_id = ag.group_id
 ORDER BY ars.role_desc DESC, ar.replica_server_name
"""


def discover_ag_topology(host, port, user, password, *,
                         database: str = "master", timeout_sec: int = 15) -> list[dict]:
    """Enumerate the AG replicas behind a listener, e.g.
    [{ag_name, replica, role, availability_mode, readable_secondary,
      listener, listener_port}]. Connects to the PRIMARY (no ApplicationIntent)
    since the HADR state DMVs are authoritative there. Ready for host-arrival:
    needs a login + pyodbc + the ODBC driver installed."""
    conn = connect(host, port, database, user, password,
                   timeout_sec=timeout_sec, read_only=False)
    try:
        cur = conn.cursor()
        cur.execute(_AG_TOPOLOGY_SQL)
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]
    finally:
        conn.close()


# --- Bot-DB IP map + read-only routing (no /etc/hosts) ---------------------

def load_host_map() -> dict[str, str]:
    """AG replica server-name → bot-reachable IP, from the bot DB
    (mssql_host_map, migration 069). Empty if the table is missing or empty.
    Keyed by the name as it appears in the AG DMVs (short NetBIOS name)."""
    try:
        rows = db.fetch_all("SELECT server_name, ip FROM mssql_host_map")
    except Exception:
        log.exception("mssql_host_map read failed; treating as empty")
        return {}
    return {r["server_name"].strip().lower(): r["ip"] for r in rows if r.get("ip")}


# Find the readable secondary that holds the connected database. The session
# is on the primary, in the database of the request. A database that is not in
# an availability group has no row here, so the read stays on the primary: the
# secondary does not hold that database, and a connect to it fails with error
# 4060. A copy that is suspended or does not synchronize gives no row either.
_RO_SECONDARY_SQL = """
SELECT TOP 1 ar.replica_server_name
  FROM sys.databases d
  JOIN sys.dm_hadr_database_replica_states drs
    ON drs.group_database_id = d.group_database_id
  JOIN sys.dm_hadr_availability_replica_states s ON s.replica_id = drs.replica_id
  JOIN sys.availability_replicas ar ON ar.replica_id = s.replica_id
 WHERE d.database_id = DB_ID()
   AND s.is_local = 0
   AND s.role_desc = 'SECONDARY'
   AND ar.secondary_role_allow_connections_desc IN ('ALL', 'READ_ONLY')
   AND drs.is_suspended = 0
   AND drs.synchronization_state_desc IN ('SYNCHRONIZED', 'SYNCHRONIZING')
 ORDER BY ar.replica_server_name
"""


def resolve_ro_endpoint(listener_host: str, port: int, database: str,
                        user: str, password: str, *, timeout_sec: int = 15):
    """Return (ip, port) of the CURRENT readable secondary for read-only
    routing, resolved via the bot-DB IP map — or None to fall back to the
    primary. Connects to the listener (→ primary), asks the AG DMVs which
    replica is the readable secondary, and maps that server name to an IP in
    mssql_host_map. Does the routing the driver's FQDN redirect would, but
    using the bot DB instead of /etc/hosts, so it survives a host rebuild and
    tracks failover (the secondary is discovered live each time).

    The lookup runs in `database`, and it returns None when that database is
    not in the availability group. The read then runs on the primary."""
    host_map = load_host_map()
    if not host_map:
        return None
    try:
        conn = connect(listener_host, port, database, user, password,
                       timeout_sec=timeout_sec, read_only=False)
        try:
            cur = conn.cursor()
            cur.execute(_RO_SECONDARY_SQL)
            row = cur.fetchone()
        finally:
            conn.close()
    except Exception:
        log.exception("MSSQL read-routing discovery failed; falling back to primary")
        return None
    if not row or not row[0]:
        return None
    ip = host_map.get(str(row[0]).strip().lower())
    if not ip:
        log.warning("MSSQL replica %s has no mssql_host_map IP; RO falls back "
                    "to the primary (no read offload).", row[0])
        return None
    return ip, port


# --- Schema catalog (metadata snapshot) ------------------------------------
# schema_catalog.py is engine-dispatched: for a SQL Server target it calls
# these to enumerate databases + read each one's table/column catalog, and
# they return rows shaped EXACTLY like the Postgres reader so schema_catalog's
# shared write phase stores them unchanged. Catalog reads run on the PRIMARY
# (read_only=False, no read-only routing): the primary sees every database
# (incl. non-AG ones a readable secondary wouldn't have), and an hourly
# metadata scan is negligible load.

# User databases the login can actually open. System DBs (master=1, tempdb=2,
# model=3, msdb=4) are excluded — the analogue of hiding rdsadmin/postgres.
_CATALOG_DATABASES_SQL = """
SELECT name
  FROM sys.databases
 WHERE database_id > 4
   AND state_desc = 'ONLINE'
   AND HAS_DBACCESS(name) = 1
 ORDER BY name
"""

# Tables + views in the connected database, with best-effort row count / size
# (views and empty heaps -> NULL). is_ms_shipped filters system objects.
_CATALOG_TABLES_SQL = """
SELECT s.name AS schema_name,
       o.name AS table_name,
       CASE o.type WHEN 'V' THEN 'view' ELSE 'table' END AS relkind,
       sz.row_count AS row_estimate,
       sz.total_bytes AS total_bytes,
       CAST(ep.value AS nvarchar(4000)) AS comment
  FROM sys.objects o
  JOIN sys.schemas s ON s.schema_id = o.schema_id
  LEFT JOIN sys.extended_properties ep
         ON ep.class = 1
        AND ep.major_id = o.object_id
        AND ep.minor_id = 0
        AND ep.name = 'MS_Description'
  OUTER APPLY (
      SELECT SUM(CASE WHEN p.index_id IN (0, 1) THEN p.rows END) AS row_count,
             SUM(a.used_pages) * 8 * 1024                        AS total_bytes
        FROM sys.partitions p
        JOIN sys.allocation_units a ON a.container_id = p.partition_id
       WHERE p.object_id = o.object_id
  ) sz
 WHERE o.type IN ('U', 'V')
   AND o.is_ms_shipped = 0
 ORDER BY s.name, o.name
"""

# Columns for every table/view. data_type carries the length/precision modifier
# (varchar(50), decimal(18,2), nvarchar(max)); is_pk = in a primary key,
# in_index = in ANY index. nvarchar/nchar max_length is bytes → /2 for chars.
_CATALOG_COLUMNS_SQL = """
SELECT s.name         AS schema_name,
       o.name         AS table_name,
       c.column_id    AS ordinal,
       c.name         AS column_name,
       ty.name + CASE
         WHEN ty.name IN ('varchar', 'char', 'varbinary', 'binary')
           THEN '(' + CASE WHEN c.max_length = -1 THEN 'max'
                           ELSE CONVERT(varchar(11), c.max_length) END + ')'
         WHEN ty.name IN ('nvarchar', 'nchar')
           THEN '(' + CASE WHEN c.max_length = -1 THEN 'max'
                           ELSE CONVERT(varchar(11), c.max_length / 2) END + ')'
         WHEN ty.name IN ('decimal', 'numeric')
           THEN '(' + CONVERT(varchar(11), c.precision) + ', '
                    + CONVERT(varchar(11), c.scale) + ')'
         WHEN ty.name IN ('datetime2', 'time', 'datetimeoffset')
           THEN '(' + CONVERT(varchar(11), c.scale) + ')'
         ELSE '' END                                        AS data_type,
       CASE WHEN c.is_nullable = 0 THEN 1 ELSE 0 END        AS not_null,
       object_definition(c.default_object_id)               AS default_expr,
       CASE WHEN EXISTS (SELECT 1 FROM sys.index_columns kc
                           JOIN sys.indexes ki ON ki.object_id = kc.object_id
                                              AND ki.index_id = kc.index_id
                          WHERE kc.object_id = c.object_id
                            AND kc.column_id = c.column_id
                            AND ki.is_primary_key = 1) THEN 1 ELSE 0 END AS is_pk,
       CASE WHEN EXISTS (SELECT 1 FROM sys.index_columns ic
                          WHERE ic.object_id = c.object_id
                            AND ic.column_id = c.column_id) THEN 1 ELSE 0 END AS in_index,
       CAST(ep.value AS nvarchar(4000))                     AS comment
  FROM sys.columns c
  JOIN sys.objects o  ON o.object_id = c.object_id
  JOIN sys.schemas s  ON s.schema_id = o.schema_id
  JOIN sys.types ty   ON ty.user_type_id = c.user_type_id
  LEFT JOIN sys.extended_properties ep
         ON ep.class = 1
        AND ep.major_id = c.object_id
        AND ep.minor_id = c.column_id
        AND ep.name = 'MS_Description'
 WHERE o.type IN ('U', 'V')
   AND o.is_ms_shipped = 0
 ORDER BY s.name, o.name, c.column_id
"""

# Per-table index list -> [{name, def}], matching the Postgres reader's jsonb
# shape. def = "(keys)[ INCLUDE (cols)][ UNIQUE][ PRIMARY KEY]", for example
# "(customer_id, created_at) INCLUDE (total, status) UNIQUE".
# web/mapping.parse_index reads it. A def without INCLUDE (written before
# 2026-11-20) has the same form. FOR XML PATH concatenates the columns;
# TYPE + .value() keeps special characters intact. With no included column
# the INCLUDE subquery is NULL, so ISNULL gives ''.
_CATALOG_INDEXES_SQL = """
SELECT s.name AS schema_name, o.name AS table_name, i.name AS name,
       '(' + STUFF((SELECT ', ' + c2.name
                      FROM sys.index_columns ic2
                      JOIN sys.columns c2 ON c2.object_id = ic2.object_id
                                         AND c2.column_id = ic2.column_id
                     WHERE ic2.object_id = i.object_id
                       AND ic2.index_id = i.index_id
                       AND ic2.is_included_column = 0
                     ORDER BY ic2.key_ordinal
                       FOR XML PATH(''), TYPE).value('.', 'nvarchar(max)'), 1, 2, '')
       + ')'
       + ISNULL(' INCLUDE (' + STUFF((SELECT ', ' + c3.name
                      FROM sys.index_columns ic3
                      JOIN sys.columns c3 ON c3.object_id = ic3.object_id
                                         AND c3.column_id = ic3.column_id
                     WHERE ic3.object_id = i.object_id
                       AND ic3.index_id = i.index_id
                       AND ic3.is_included_column = 1
                     ORDER BY ic3.index_column_id
                       FOR XML PATH(''), TYPE).value('.', 'nvarchar(max)'), 1, 2, '') + ')', '')
       + CASE WHEN i.is_unique = 1 THEN ' UNIQUE' ELSE '' END
             + CASE WHEN i.is_primary_key = 1 THEN ' PRIMARY KEY' ELSE '' END AS def
  FROM sys.indexes i
  JOIN sys.objects o ON o.object_id = i.object_id
  JOIN sys.schemas s ON s.schema_id = o.schema_id
 WHERE o.type = 'U' AND o.is_ms_shipped = 0
   AND i.type > 0 AND i.name IS NOT NULL
 ORDER BY s.name, o.name, i.index_id
"""

# Per-table foreign keys -> [{name, def}] (def = "(cols) -> refschema.reftable").
_CATALOG_FKEYS_SQL = """
SELECT s.name AS schema_name, o.name AS table_name, fk.name AS name,
       '(' + STUFF((SELECT ', ' + pc.name
                      FROM sys.foreign_key_columns fkc
                      JOIN sys.columns pc ON pc.object_id = fkc.parent_object_id
                                         AND pc.column_id = fkc.parent_column_id
                     WHERE fkc.constraint_object_id = fk.object_id
                     ORDER BY fkc.constraint_column_id
                       FOR XML PATH(''), TYPE).value('.', 'nvarchar(max)'), 1, 2, '')
       + ') -> ' + rs.name + '.' + rt.name AS def
  FROM sys.foreign_keys fk
  JOIN sys.objects o   ON o.object_id = fk.parent_object_id
  JOIN sys.schemas s   ON s.schema_id = o.schema_id
  JOIN sys.objects rt  ON rt.object_id = fk.referenced_object_id
  JOIN sys.schemas rs  ON rs.schema_id = rt.schema_id
 WHERE o.is_ms_shipped = 0
 ORDER BY s.name, o.name, fk.name
"""


def _rows(cur) -> list[dict]:
    """pyodbc cursor -> list of dict rows (description[0] is the column name)."""
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, row)) for row in cur.fetchall()]


def catalog_databases(host, port, database, user, password, *,
                      timeout_sec: int = 15) -> list[str]:
    """User databases the RO login can open on the instance (system DBs
    excluded). Connects to the PRIMARY (no read-only routing) via `database`
    — the target's default DB, which the login is known to reach — and lists
    from sys.databases (visible fleet-wide via the default VIEW ANY DATABASE)."""
    conn = connect(host, port, database, user, password,
                   timeout_sec=timeout_sec, read_only=False)
    try:
        cur = conn.cursor()
        cur.execute(_CATALOG_DATABASES_SQL)
        return [r[0] for r in cur.fetchall()]
    finally:
        conn.close()


def catalog_rows(host, port, database, user, password, sql: str, *,
                 timeout_sec: int = 60) -> list[dict]:
    """Run one CATALOG query and return dict rows.

    For engine-supplied catalog SQL that lives on the EngineSpec rather than in
    this module — the routine scan, today. Deliberately generic and deliberately
    NOT reachable from a user request: the caller passes SQL from the spec, never
    from a query, so there is nothing to interpolate and nothing to escape.
    """
    conn = connect(host, port, database, user, password,
                   timeout_sec=timeout_sec, read_only=False)
    try:
        cur = conn.cursor()
        cur.execute(sql)
        return _rows(cur)
    finally:
        conn.close()


def catalog_rows_many(host, port, database, user, password,
                      queries: dict[str, str], *,
                      timeout_sec: int = 60) -> dict[str, list[dict] | None]:
    """Run several CATALOG queries on one connection. Returns {name: rows}, and
    None for a query that failed, so one failure does not cost the others.
    The SQL comes from the EngineSpec, never from a user request."""
    out: dict[str, list[dict] | None] = {}
    conn = connect(host, port, database, user, password,
                   timeout_sec=timeout_sec, read_only=False)
    try:
        for name, sql in queries.items():
            try:
                cur = conn.cursor()
                cur.execute(sql)
                out[name] = _rows(cur)
            except Exception as e:                  # noqa: BLE001
                log.warning("catalog scan %s failed: %s", name, type(e).__name__)
                out[name] = None
    finally:
        conn.close()
    return out


# One relation's columns, for the editor's `SELECT *` expansion when the
# hourly snapshot does not list the relation yet. OBJECT_ID resolves the name
# in the connected database (a one-part name through the login's default
# schema, then dbo) and returns NULL for no such object or no permission. The
# caller builds the name from at most two bracket-quoted parts, so OBJECT_ID
# never sees a database part and cannot read another database.
_LIVE_COLUMNS_SQL = """
SELECT c.name, TYPE_NAME(c.user_type_id)
  FROM sys.columns c
 WHERE c.object_id = OBJECT_ID(?)
 ORDER BY c.column_id
"""


def _bracket(part: str) -> str:
    """[part], with a ] inside written twice, as T-SQL quotes a name."""
    return "[" + part.replace("]", "]]") + "]"


def live_columns(host, port, database, user, password, schema: str | None,
                 table: str, *, timeout_sec: int = 3) -> list[tuple[str, str]]:
    """[(column, type)] of `schema.table` (or `table`) in `database`, in
    column order. An empty list when there is no such relation."""
    name = ".".join(_bracket(p) for p in ([schema] if schema else []) + [table])
    conn = connect(host, port, database, user, password,
                   timeout_sec=timeout_sec, read_only=False)
    try:
        cur = conn.cursor()
        cur.execute(_LIVE_COLUMNS_SQL, name)
        return [(r[0], r[1]) for r in cur.fetchall()]
    finally:
        conn.close()


# The CREATE script of one object (2026-11-12, Devart B5). A view, a procedure,
# a function and a trigger keep their own text (OBJECT_DEFINITION). A table
# has none, so this reader builds it from sys.columns and the primary key.
_OBJECT_SQL = """
SELECT o.type, OBJECT_DEFINITION(o.object_id), SCHEMA_NAME(o.schema_id), o.name
  FROM sys.objects o
 WHERE o.object_id = OBJECT_ID(?)
"""
_OBJECT_COLUMNS_SQL = """
SELECT c.name, TYPE_NAME(c.user_type_id), c.max_length, c.precision, c.scale,
       c.is_nullable, c.is_identity, dc.definition
  FROM sys.columns c
  LEFT JOIN sys.default_constraints dc ON dc.object_id = c.default_object_id
 WHERE c.object_id = OBJECT_ID(?)
 ORDER BY c.column_id
"""
_OBJECT_PK_SQL = """
SELECT k.name, col.name
  FROM sys.key_constraints k
  JOIN sys.index_columns ic ON ic.object_id = k.parent_object_id AND ic.index_id = k.unique_index_id
  JOIN sys.columns col ON col.object_id = ic.object_id AND col.column_id = ic.column_id
 WHERE k.parent_object_id = OBJECT_ID(?) AND k.type = 'PK'
 ORDER BY ic.key_ordinal
"""
_OBJECT_KINDS = {"U": "table", "V": "view", "P": "procedure", "FN": "function",
                 "IF": "function", "TF": "function", "TR": "trigger"}


def _mssql_type(name: str, max_length: int, precision: int, scale: int) -> str:
    """The type of a column as T-SQL writes it: nvarchar(50), decimal(12, 2)."""
    n = (name or "").lower()
    if n in ("varchar", "char", "varbinary", "binary", "nvarchar", "nchar"):
        if max_length == -1:
            return f"{name}(max)"
        return f"{name}({max_length // 2 if n in ('nvarchar', 'nchar') else max_length})"
    if n in ("decimal", "numeric"):
        return f"{name}({precision}, {scale})"
    if n in ("datetime2", "time", "datetimeoffset"):
        return f"{name}({scale})"
    return name


def object_ddl(host, port, database, user, password, schema: str | None,
               name: str, *, timeout_sec: int = 5) -> tuple[str, str | None, bool] | None:
    """(kind, script, built) for `schema.name` (or `name`) in `database`, or
    None when there is no such object. `built` is True when the script comes
    from the catalog and not from the object's own text. The script is None
    for a view, function, procedure or trigger whose text the login cannot
    read (no VIEW DEFINITION)."""
    ref = ".".join(_bracket(p) for p in ([schema] if schema else []) + [name])
    conn = connect(host, port, database, user, password,
                   timeout_sec=timeout_sec, read_only=False)
    try:
        cur = conn.cursor()
        cur.execute(_OBJECT_SQL, ref)
        row = cur.fetchone()
        if not row:
            return None
        otype, text, sch, obj = (row[0] or "").strip(), row[1], row[2], row[3]
        kind = _OBJECT_KINDS.get(otype)
        if kind is None:
            return None
        if kind != "table":
            # OBJECT_DEFINITION is NULL when the login sees the object but
            # has no VIEW DEFINITION on it. The script is None then, so the
            # caller can say why and does not report a missing object.
            return (kind, text.strip() if text else None, False)
        cur.execute(_OBJECT_COLUMNS_SQL, ref)
        cols = cur.fetchall()
        cur.execute(_OBJECT_PK_SQL, ref)
        pk = cur.fetchall()
    finally:
        conn.close()
    lines = []
    for c in cols:
        line = f"    {_bracket(c[0])} {_mssql_type(c[1], c[2], c[3], c[4])}"
        if c[6]:
            line += " IDENTITY"
        line += " NULL" if c[5] else " NOT NULL"
        if c[7]:
            line += f" DEFAULT {c[7]}"
        lines.append(line)
    if pk:
        lines.append(f"    CONSTRAINT {_bracket(pk[0][0])} PRIMARY KEY ("
                     + ", ".join(_bracket(r[1]) for r in pk) + ")")
    script = (f"CREATE TABLE {_bracket(sch)}.{_bracket(obj)} (\n"
              + ",\n".join(lines) + "\n);")
    return ("table", script, True)


# Live facts about one table for the schema tools (M13, 2026-11-14): the
# triggers and the statistics objects. Numbers only: no query here reads a
# histogram (DBCC SHOW_STATISTICS), because its steps hold real column values.
_FACTS_TRIGGERS_SQL = """
SELECT tr.name, OBJECT_DEFINITION(tr.object_id), tr.is_disabled
  FROM sys.triggers tr
 WHERE tr.parent_id = OBJECT_ID(?)
 ORDER BY tr.name
"""
_FACTS_ROWS_SQL = """
SELECT SUM(p.rows)
  FROM sys.partitions p
 WHERE p.object_id = OBJECT_ID(?) AND p.index_id IN (0, 1)
"""
_FACTS_STATS_SQL = """
SELECT s.stats_id, s.name, STATS_DATE(s.object_id, s.stats_id),
       sp.rows, sp.rows_sampled, sp.modification_counter
  FROM sys.stats s
  OUTER APPLY sys.dm_db_stats_properties(s.object_id, s.stats_id) sp
 WHERE s.object_id = OBJECT_ID(?)
 ORDER BY s.name
"""
_FACTS_STATS_COLUMNS_SQL = """
SELECT sc.stats_id, c.name
  FROM sys.stats_columns sc
  JOIN sys.columns c ON c.object_id = sc.object_id AND c.column_id = sc.column_id
 WHERE sc.object_id = OBJECT_ID(?)
 ORDER BY sc.stats_id, sc.stats_column_id
"""


def table_facts(host, port, database, user, password, schema: str, table: str,
                *, timeout_sec: int = 5) -> dict | None:
    """Triggers, row count and statistics objects of `schema.table` in
    `database`, or None when there is no such object. A statistics read that
    the login may not do leaves `stats` as None and keeps the rest."""
    ref = _bracket(schema) + "." + _bracket(table)
    conn = connect(host, port, database, user, password,
                   timeout_sec=timeout_sec, read_only=False)
    try:
        cur = conn.cursor()
        cur.execute("SELECT OBJECT_ID(?)", ref)
        row = cur.fetchone()
        if not row or row[0] is None:
            return None
        cur.execute(_FACTS_TRIGGERS_SQL, ref)
        triggers = [{"name": r[0], "def": (r[1] or "").strip() or None,
                     "enabled": not r[2]} for r in cur.fetchall()]
        cur.execute(_FACTS_ROWS_SQL, ref)
        rows = cur.fetchone()
        stats = None
        try:
            cur.execute(_FACTS_STATS_COLUMNS_SQL, ref)
            cols: dict[int, list[str]] = {}
            for sid, name in cur.fetchall():
                cols.setdefault(sid, []).append(name)
            cur.execute(_FACTS_STATS_SQL, ref)
            stats = [{"name": r[1], "columns": cols.get(r[0], []),
                      "lastUpdated": r[2].isoformat() if r[2] is not None else None,
                      "rows": r[3], "rowsSampled": r[4], "modifications": r[5]}
                     for r in cur.fetchall()]
        except Exception as e:                      # noqa: BLE001
            # dm_db_stats_properties needs SELECT on the columns. Without it
            # the triggers and the row count are still worth returning.
            log.info("table_facts: statistics of %s unreadable: %s", ref, type(e).__name__)
    finally:
        conn.close()
    return {"triggers": triggers,
            "rows": int(rows[0]) if rows and rows[0] is not None else None,
            "stats": stats}


def catalog_snapshot(host, port, database, user, password, *,
                     timeout_sec: int = 120) -> tuple[list[dict], list[dict]]:
    """Read one database's table + column catalog, returning (tables, columns)
    dicts shaped like schema_catalog's Postgres reader so the shared write
    phase stores them unchanged. Indexes / foreign_keys are [{name, def}] lists
    (or None); SQL Server has no matview / foreign-table / declarative-partition
    concepts we surface, so partition_count / partition_key stay None."""
    from collections import defaultdict
    conn = connect(host, port, database, user, password,
                   timeout_sec=timeout_sec, read_only=False)
    try:
        cur = conn.cursor()
        cur.execute(_CATALOG_TABLES_SQL)
        traw = _rows(cur)
        cur.execute(_CATALOG_COLUMNS_SQL)
        craw = _rows(cur)
        cur.execute(_CATALOG_INDEXES_SQL)
        iraw = _rows(cur)
        cur.execute(_CATALOG_FKEYS_SQL)
        fraw = _rows(cur)
    finally:
        conn.close()

    idx_by: dict = defaultdict(list)
    fk_by: dict = defaultdict(list)
    for r in iraw:
        idx_by[(r["schema_name"], r["table_name"])].append(
            {"name": r["name"], "def": r["def"]})
    for r in fraw:
        fk_by[(r["schema_name"], r["table_name"])].append(
            {"name": r["name"], "def": r["def"]})

    tables = [{
        "schema_name": t["schema_name"],
        "table_name": t["table_name"],
        "relkind": t["relkind"],
        "row_estimate": t["row_estimate"],
        "total_bytes": t["total_bytes"],
        "partition_count": None,
        "partition_key": None,
        "indexes": idx_by.get((t["schema_name"], t["table_name"])) or None,
        "foreign_keys": fk_by.get((t["schema_name"], t["table_name"])) or None,
        "comment": t.get("comment"),
    } for t in traw]
    columns = [{
        "schema_name": c["schema_name"],
        "table_name": c["table_name"],
        "ordinal": c["ordinal"],
        "column_name": c["column_name"],
        "data_type": c["data_type"],
        "not_null": bool(c["not_null"]),
        "default_expr": c["default_expr"],
        "is_pk": bool(c["is_pk"]),
        "in_index": bool(c["in_index"]),
        "comment": c.get("comment"),
    } for c in craw]
    return tables, columns
