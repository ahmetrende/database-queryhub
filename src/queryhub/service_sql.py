"""SQL through the service door: the rules, the try, the apply and their record.

`web/routes_service_sql.py` has the routes. An operator tool on a host sends
one SQL change. QueryHub runs it on the server as the DDL login of the
connection, in its admin role, shows the effect and rolls it back. The tool
needs no database password. docs/AUTH.md section 10.11 has the whole flow.

A try is a real run. It takes the same locks as the change, for at most
`TRY_TOTAL_SEC`. A statement that a rollback cannot undo is only shown, never
run.

One row of `service_sql_run` is one try (migration 249). The row keeps the
statements encrypted, because SQL can carry a password. An apply reads the
statements from the row, so the SQL that the operator saw is the SQL that runs.

An apply answers before the SQL ends: an index can take hours. The SQL runs in
a thread of the web process, and `GET /sql/runs/{id}` gives its state. The audit
row `opsql_apply_started` commits with the claim of the try, so with no audit
row no SQL runs. Each apply sends a DM to every super-admin.

Three forms are refused, as in the query screen, because PostgreSQL reads them
in another way than sqlparse: a block comment that holds another /*, a U&"..."
name, and a backslash before the quote that ends a quoted name.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import psycopg
import sqlparse
from psycopg import sql as pgsql
from psycopg.pq import TransactionStatus

from . import (
    admins,
    audit,
    crypto,
    db,
    errors,
    grants,
    lifecycle,
    local_users,
    query_safety,
    slack_client,
    targets,
)
from . import config as cfg
from .logging_setup import redact
from .service_keys import ACTOR_PREFIX, ServicePrincipal
from .service_writes import Refused

log = logging.getLogger(__name__)

#: The values of `service_sql_mode`. Any other value reads as off. `try` runs
#: the SQL and rolls it back. `on` also allows an apply.
MODES = ("off", "try", "on")

DEFAULT_MAX_PER_HOUR = 60
MAX_PER_HOUR_RANGE = (1, 1000)

#: The longest SQL text of one call. The parser holds the web process while it
#: reads the text.
SQL_MAX_CHARS = 200_000

#: How long a try allows an apply of the same SQL.
TRY_VALID_SEC = 3600
#: How long a row stays.
KEEP_DAYS = 7

STATEMENT_TIMEOUT_MS = 30_000
LOCK_TIMEOUT_MS = 2_000
#: The time limit of a whole try. `statement_timeout` limits one statement
#: only, and the SQL itself can change it.
TRY_TOTAL_SEC = 60
_CONNECT_TIMEOUT_SEC = 15
#: The statement timeout of an apply in one transaction. A statement that cannot
#: run in a transaction has no limit: CREATE INDEX CONCURRENTLY can take hours.
APPLY_STATEMENT_TIMEOUT_MS = 600_000

#: The tries that can run at the same time. A try holds a thread of the web
#: process, and the web pages use the same threads.
_SLOTS = threading.BoundedSemaphore(4)

#: The applies that can run at the same time, in a pool of their own: a long
#: index build must not hold a thread of the web pages or of the requests.
MAX_APPLIES = 4
_APPLY_SLOTS = threading.BoundedSemaphore(MAX_APPLIES)
_apply_pool = ThreadPoolExecutor(max_workers=MAX_APPLIES, thread_name_prefix="service-sql")
# One worker keeps the DMs in order, and a slow Slack never holds the SQL.
_dm_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="service-sql-dm")
_running_lock = threading.Lock()
_running: set[int] = set()

_MAX_STATEMENTS_KEPT = 200
_MAX_NOTICES = 100
_MAX_NOTICE_CHARS = 500
_SNIPPET_CHARS = 90

# Transaction control ends the transaction that a try rolls back.
_TXN_CONTROL = re.compile(
    r"^\s*(BEGIN|START\s+TRANSACTION|COMMIT|END|ROLLBACK|ABORT|PREPARE\s+TRANSACTION"
    r"|SAVEPOINT|RELEASE)\b", re.I)
# These functions act outside the transaction, so a rollback does not undo
# them. Searched in `_scan_text`.
_NOT_UNDONE_CALL = re.compile(
    r"\b(pg_(terminate|cancel)_backend|pg_(drop|create|copy)_\w*replication_slot"
    r"|pg_create_logical_replication_slot|pg_replication_slot_advance"
    r"|pg_logical_slot_\w+|pg_logical_emit_message|pg_reload_conf|pg_rotate_logfile"
    r"|pg_switch_wal|pg_promote|pg_wal_replay_\w+|pg_stat\w*_reset\w*"
    r"|pg_advisory_lock\w*|pg_try_advisory_lock\w*"
    r"|nextval|setval|dblink\w*|lo_export|http_\w+|aws_\w+)\s*\(", re.I)
# These statements are not undone either. Searched in the code only: a string
# that holds the word COPY is data.
_NOT_UNDONE_STATEMENT = re.compile(
    r"\bCREATE\s+SUBSCRIPTION\b|\bDROP\s+SUBSCRIPTION\b|\bCOPY\b|\bCALL\b", re.I)
# A logging setting of this session. `_silences_audit` finds the ALTER forms.
_SESSION_LOG = re.compile(
    r"^\s*SET\s+(?:SESSION\s+|LOCAL\s+)?(?P<set>log_\w+|logging_collector|pgaudit\s*\.\s*\w+)"
    r"|\bset_config\s*\(\s*E?'(?P<call>log_\w+|logging_collector|pgaudit\.\w+)'", re.I)
# The body of a DO block is a string. It can build the name of a function when
# it runs, so no search of the text is enough.
_DO_BLOCK = re.compile(r"^\s*DO\b", re.I)


# ---- the settings -------------------------------------------------------------

def mode() -> str:
    """`service_sql_mode`. An unset or unknown value reads as off."""
    try:
        val = (cfg.get_setting("service_sql_mode", "off") or "off").strip().lower()
    except Exception:
        log.warning("could not read service_sql_mode. Using off", exc_info=True)
        return "off"
    return val if val in MODES else "off"


def max_per_hour() -> int:
    """`service_sql_max_per_hour`, from 1 to 1000. Any other value is 60."""
    lo, hi = MAX_PER_HOUR_RANGE
    n = cfg.get_int("service_sql_max_per_hour", DEFAULT_MAX_PER_HOUR)
    if not lo <= n <= hi:
        log.warning("service_sql_max_per_hour is %r, outside %s to %s. Using %s",
                    n, lo, hi, DEFAULT_MAX_PER_HOUR)
        return DEFAULT_MAX_PER_HOUR
    return n


def _networks(raw: str | None) -> tuple[list, list[str]]:
    """(the networks in the list, the parts that are not a network)."""
    good, bad = [], []
    for part in re.split(r"[,\s]+", (raw or "").strip()):
        if not part:
            continue
        try:
            good.append(ipaddress.ip_network(part))
        except ValueError:
            bad.append(part)
    return good, bad


def sources_problem(raw: str | None) -> str | None:
    """Why `raw` is not a valid `service_sql_allowed_sources`, or None."""
    bad = _networks(raw)[1]
    if bad:
        return (f"service_sql_allowed_sources: {bad[0]} is not an IP address or "
                "a network such as 192.0.2.0/24.")
    return None


def source_allowed(peer: str | None) -> bool:
    """Whether the address of the TCP connection can send SQL. An empty list,
    an unknown address and a list that cannot be read allow nothing."""
    try:
        address = ipaddress.ip_address(peer or "")
        nets, bad = _networks(cfg.get_setting("service_sql_allowed_sources", ""))
    except Exception:
        return False
    if bad:
        log.warning("service_sql_allowed_sources has a part that is not a "
                    "network. That part allows nothing")
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        address = mapped
    return any(address in net for net in nets)


# ---- the connections ------------------------------------------------------------

_TARGET_SQL = (
    "SELECT id, alias, host, port, default_database, super_ddl_role, username_ddl, "
    "       enabled, replica_of, COALESCE(engine, 'postgres') AS engine "
    "  FROM target_servers WHERE deleted_at IS NULL")


def _holds_metadata(row: dict, control: set[int]) -> bool:
    """True when the server of `row` holds QueryHub's own database. The
    address counts too: the caller names the database, so each connection to
    that server reaches it."""
    if row["id"] in control:
        return True
    host = (getattr(cfg.ENV, "bot_db_host", "") or "").strip().lower()
    port = int(getattr(cfg.ENV, "bot_db_port", 5432) or 5432)
    return (row["host"] or "").strip().lower() == host and int(row["port"]) == port


def connections() -> list[dict]:
    """The connections that a try accepts: name and default database."""
    control = grants.control_plane_target_ids()
    return [{"name": r["alias"], "defaultDatabase": r["default_database"]}
            for r in db.fetch_all(_TARGET_SQL + " ORDER BY alias")
            if r["engine"] == "postgres" and r["enabled"] and not r["replica_of"]
            and r["super_ddl_role"] and r["username_ddl"]
            and not _holds_metadata(r, control)]


def find_target(alias: str) -> dict:
    row = db.fetch_one(_TARGET_SQL + " AND alias = %s", (alias,))
    if row is None:
        raise Refused(404, "not_found", "Refused: no such connection.")
    if row["engine"] != "postgres":
        raise Refused(400, "bad_request",
                      "This connection is not PostgreSQL. Use a PostgreSQL connection.")
    if _holds_metadata(row, grants.control_plane_target_ids()):
        raise Refused(403, "forbidden",
                      "Refused: the server of that connection holds QueryHub's "
                      "own database.")
    if row["replica_of"]:
        raise Refused(400, "bad_request",
                      "This connection is a read replica. Use its primary connection.")
    if not (row["enabled"] and row["super_ddl_role"] and row["username_ddl"]):
        raise Refused(403, "forbidden",
                      "Refused: that connection is disabled or has no admin role "
                      "in QueryHub.")
    return row


# ---- the SQL --------------------------------------------------------------------

def _mask(sql: str) -> str:
    """`sql` with each password hidden. `redact` adds the dollar-quoted form."""
    return redact(query_safety.mask_password_literals(sql))


def _snippet(sql: str) -> str:
    s = " ".join(_mask(sql).split())
    return s if len(s) <= _SNIPPET_CHARS else s[:_SNIPPET_CHARS - 3] + "..."


def _code_text(sql: str) -> str:
    """`sql` with its comments and string literals blank. `code_text` of
    query_safety gives the first statement only. This one reads all of the
    text, so a statement that the splitter missed is searched too."""
    return "".join(
        " " * len(value) if (ttype in sqlparse.tokens.Comment
                             or ttype in sqlparse.tokens.String) else value
        for ttype, value in sqlparse.lexer.tokenize(sql))


def _scan_text(sql: str) -> str:
    """`sql` without its comments and without the quotes of quoted names.

    String literals and dollar-quoted bodies stay. PostgreSQL can run the text
    in them: EXECUTE, a function body, dblink. `"pg_terminate_backend"(1)` is
    the same call as `pg_terminate_backend(1)`, so the quotes go."""
    kept = [" " if ttype in sqlparse.tokens.Comment else value
            for ttype, value in sqlparse.lexer.tokenize(sql)]
    return "".join(kept).replace('"', "")


def _sql_refused(message: str) -> Refused:
    return Refused(400, "sql_refused", message)


def _refuse_parser_differences(text: str) -> None:
    """Refuse the text that PostgreSQL and sqlparse split in different ways.
    With such text the checks read one SQL and the server runs another."""
    if query_safety.has_nested_block_comment(text):
        raise _sql_refused("Remove the block comment that holds another /*. "
                           "PostgreSQL reads it as one comment, QueryHub does not.")
    if query_safety.has_unicode_escape_identifier(text):
        raise _sql_refused('Write the name without U&"...". PostgreSQL decodes it '
                           "to another name than QueryHub reads.")
    if query_safety._backslash_before_quote_in_name(text):
        raise _sql_refused("Remove the backslash before the quote that ends a "
                           "name. PostgreSQL ends the name there, QueryHub does not.")


def statements(text: str) -> list[str]:
    """The statements of `text`, or Refused."""
    if "\x00" in text:
        raise _sql_refused("Remove the NUL character from the SQL.")
    _refuse_parser_differences(text)
    parts = [s.strip().rstrip(";").strip() for s in sqlparse.split(text)]
    parts = [p for p in parts if _code_text(p).strip(" ;\n\t")]
    if not parts:
        raise _sql_refused("There is no SQL to run.")
    for p in parts:
        if _TXN_CONTROL.search(_code_text(p)):
            raise _sql_refused("Remove BEGIN, COMMIT and ROLLBACK. QueryHub runs "
                               "the SQL in its own transaction.")
        session = _SESSION_LOG.search(_scan_text(p))
        param = query_safety._silences_audit(p) or (
            session and (session["set"] or session["call"]))
        if param:
            raise _sql_refused(f"This SQL changes the logging setting '{param}'. "
                               "QueryHub does not run it.")
        if query_safety.has_masked_password(p):
            raise _sql_refused("The SQL sets a password to the text that hides a "
                               "password. Write the real password.")
    return parts


@dataclass(frozen=True)
class Plan:
    """The SQL of one call, after the checks."""

    parts: list[str]
    autocommit: bool
    only_shown: bool

    @property
    def masked(self) -> str:
        return ";\n".join(_mask(p) for p in self.parts)


def plan(text: str) -> Plan:
    parts = statements(text)
    autocommit = any(query_safety.TXN_INCOMPATIBLE_RE.search(_code_text(p))
                     for p in parts)
    return Plan(parts, autocommit, autocommit or any(_not_undone(p) for p in parts))


def _not_undone(part: str) -> bool:
    """True when a rollback does not undo all that the statement does."""
    code = _code_text(part)
    return bool(_DO_BLOCK.search(code) or _NOT_UNDONE_STATEMENT.search(code)
                or _NOT_UNDONE_CALL.search(_scan_text(part)))


def mac(parts: list[str]) -> str:
    """The HMAC that matches an apply to its try."""
    text = "service_sql_run\n" + json.dumps(parts)
    return hmac.new(crypto.read_keys()[0], text.encode(), hashlib.sha256).hexdigest()


# ---- the run --------------------------------------------------------------------

class RunFailed(Exception):
    """The server refused a statement, or the try took too long."""

    def __init__(self, message: str, statement: int | None = None,
                 sqlstate: str | None = None):
        super().__init__(message)
        self.message = message
        self.statement = statement
        self.sqlstate = sqlstate


class LeftTransaction(RunFailed):
    """The SQL ended the transaction that QueryHub opened for it."""


def _connect(target: dict, database: str, *, autocommit: bool = False,
             statement_ms: int = STATEMENT_TIMEOUT_MS,
             name: str = "try") -> psycopg.Connection:
    from . import executor  # it loads the Slack app, which not each profile has
    user, password = targets.get_credentials(target["id"], "ddl")
    # As connection options, these values win over ALTER ROLE ... SET and
    # ALTER DATABASE ... SET.
    options = (f"-c statement_timeout={statement_ms} "
               f"-c lock_timeout={LOCK_TIMEOUT_MS} "
               f"-c search_path={executor.search_path_for('ddl')}")
    return psycopg.connect(
        host=target["host"], port=target["port"], dbname=database, user=user,
        password=password, connect_timeout=_CONNECT_TIMEOUT_SEC,
        application_name=f"queryhub:service-sql-{name}", options=options,
        autocommit=autocommit, keepalives=1, keepalives_idle=30,
        keepalives_interval=10, keepalives_count=6,
        **cfg.target_ssl_kwargs(target["host"]))


def _run_statements(conn, target: dict, parts: list[str], done: list[dict],
                    notices: list[dict], deadline: float | None = None) -> None:
    """Enter the admin role and run each statement alone. `done` gets one entry
    for each statement that ended, so the caller knows where a failure was.

    The rows of a SELECT or RETURNING are counted, not returned: they would
    skip the masking."""

    def on_notice(diag) -> None:
        if len(notices) < _MAX_NOTICES:
            notices.append({"statement": len(done) + 1,
                            "severity": diag.severity_nonlocalized or "NOTICE",
                            "text": _mask(diag.message_primary or "")[:_MAX_NOTICE_CHARS]})

    conn.add_notice_handler(on_notice)
    with conn.cursor() as cur:
        cur.execute(pgsql.SQL("SET ROLE {}").format(
            pgsql.Identifier(target["super_ddl_role"])))
        for p in parts:
            if deadline is not None and time.monotonic() >= deadline:
                raise RunFailed(_too_long(), len(done) + 1)
            # prepare=True sends one statement alone. A second command that
            # the splitter did not see is then an error, not a hidden COMMIT.
            cur.execute(p, prepare=True)
            if not conn.autocommit and (
                    conn.info.transaction_status != TransactionStatus.INTRANS):
                log.error("a service SQL run left its transaction on target %s",
                          target["id"])
                raise LeftTransaction(
                    "The SQL ended the transaction of the run. A change can be "
                    "permanent. Check the server.", len(done) + 1)
            done.append({"sql": _snippet(p), "result": cur.statusmessage or "done"})


def _close(conn) -> None:
    """Roll back and close. A close without a commit is a rollback too, so a
    lost connection changes nothing here."""
    try:
        conn.rollback()
    except psycopg.Error:
        pass
    conn.close()


def run_and_roll_back(target: dict, database: str, parts: list[str]) -> dict:
    """Run the statements in one transaction and roll it back.

    Returns {statements: [{sql, result}], notices: [...]}."""
    text = ";\n".join(parts)
    done: list[dict] = []
    notices: list[dict] = []
    try:
        conn = _connect(target, database)
    except (psycopg.Error, LookupError) as e:
        raise RunFailed(_mask(errors.scrub(e, query=text))) from None
    deadline = time.monotonic() + TRY_TOTAL_SEC
    timer = threading.Timer(TRY_TOTAL_SEC, conn.cancel_safe, kwargs={"timeout": 10})
    timer.daemon = True
    timer.start()
    try:
        _run_statements(conn, target, parts, done, notices, deadline)
    except psycopg.Error as e:
        if time.monotonic() >= deadline:
            raise RunFailed(_too_long(), len(done) + 1, e.sqlstate) from None
        raise RunFailed(_mask(errors.scrub(e, query=text)), len(done) + 1,
                        e.sqlstate) from None
    finally:
        timer.cancel()
        _close(conn)
    return {"statements": done, "notices": notices}


def _too_long() -> str:
    return (f"The try took more than {TRY_TOTAL_SEC} seconds. QueryHub stopped it "
            "and rolled it back.")


# ---- the record -------------------------------------------------------------------

def _reserve(svc: ServicePrincipal, target: dict, database: str, p: Plan,
             details: dict) -> int | None:
    """Write the row of this try and its audit row. Returns the row id, or
    None when the service is at its limit.

    The row comes before the run. So the limit counts attempts, and it holds
    when two calls race. The lock and the count use the service name, because
    two live keys of one service share the limit."""
    with db.transaction() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                    (f"service-sql:{svc.name}",))
        cur.execute("SELECT count(*) AS n FROM service_sql_run "
                    " WHERE service_name = %s AND created_at > NOW() - interval '1 hour'",
                    (svc.name,))
        if int(cur.fetchone()["n"]) >= max_per_hour():
            return None
        cur.execute(
            "INSERT INTO service_sql_run "
            "  (service_name, service_principal_id, target_id, database_name, "
            "   login_role, admin_role, sql_mac, sql_masked, autocommit, only_shown) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (svc.name, svc.id, target["id"], database, target["username_ddl"],
             target["super_ddl_role"], mac(p.parts), p.masked, p.autocommit,
             p.only_shown))
        run_id = int(cur.fetchone()["id"])
        audit.log_in(cur, None, svc.actor_id, f"{svc.name} (service)", "opsql_try",
                     {**details, "run_id": run_id})
    return run_id


def _finish(run_id: int, status: str, result: dict | None,
            parts: list[str] | None = None):
    """Close the try. `parts` are kept, encrypted, only for a try that worked.
    Returns the end of the hour in which it allows an apply."""
    secret = crypto.encrypt(json.dumps(parts)) if parts is not None else None
    with db.transaction() as cur:
        cur.execute(
            "UPDATE service_sql_run "
            "   SET status = %s, result = %s::jsonb, sql_secret = %s, "
            "       expires_at = CASE WHEN %s::text IS NULL THEN NULL "
            "                         ELSE NOW() + make_interval(secs => %s) END "
            " WHERE id = %s RETURNING expires_at",
            (status, json.dumps(result) if result else None, secret, secret,
             TRY_VALID_SEC, run_id))
        row = cur.fetchone()
    return (row or {}).get("expires_at")


def try_sql(svc: ServicePrincipal, target: dict, database: str, p: Plan,
            details: dict) -> dict:
    """One try, from the limit to its record. Refused at a limit, RunFailed
    when the server refuses the SQL."""
    if not _SLOTS.acquire(blocking=False):
        raise Refused(429, "busy",
                      "Refused: too many SQL tries run now. Try again in one minute.")
    try:
        run_id = _reserve(svc, target, database, p, details)
        if run_id is None:
            raise Refused(429, "rate_limited",
                          "Refused: this service sent too many SQL tries in the last "
                          "hour. Try again later, or increase service_sql_max_per_hour.")
        result: dict = {"statements": [{"sql": _snippet(s), "result": None}
                                       for s in p.parts], "notices": []}
        if not p.only_shown:
            try:
                result = run_and_roll_back(target, database, p.parts)
            except RunFailed as e:
                _finish(run_id, "try_failed", {"error": e.message, "sqlstate": e.sqlstate,
                                               "statement": e.statement})
                raise
            except Exception as e:
                _finish(run_id, "try_failed", {"error": type(e).__name__})
                raise
        expires_at = _finish(run_id, "tried", result, p.parts)
    finally:
        _SLOTS.release()
    return {"runId": run_id, "ran": not p.only_shown, "autocommit": p.autocommit,
            "sql": p.masked, "expiresAt": expires_at.isoformat() if expires_at else None,
            **result}


# ---- the apply -----------------------------------------------------------------------

#: The states of a run that did not end in a known way, and of one that did.
UNKNOWN = "unknown"


@dataclass(frozen=True)
class Claim:
    """A try that an apply took. No other apply can take it."""

    run_id: int
    parts: list[str]
    autocommit: bool


def running_count() -> int:
    """The applies that run in this process now. /readyz shows it, so that a
    deploy script can wait for them."""
    with _running_lock:
        return len(_running)


def _claim(svc: ServicePrincipal, target: dict, database: str, p: Plan,
           details: dict) -> Claim | None:
    """Take the newest open try of this SQL, or None. The claim and the audit
    row commit together, so an apply with no audit row does not start.

    The other open tries of the same SQL close too: one yes of the operator
    allows one apply."""
    with db.transaction() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                    (f"service-sql:{svc.name}",))
        cur.execute(
            "SELECT id, sql_secret, autocommit FROM service_sql_run "
            " WHERE service_name = %s AND target_id = %s AND database_name = %s "
            "   AND login_role = %s AND admin_role = %s AND sql_mac = %s "
            "   AND status = 'tried' AND used_at IS NULL "
            "   AND sql_secret IS NOT NULL AND expires_at > NOW() "
            " ORDER BY id DESC FOR UPDATE",
            (svc.name, target["id"], database, target["username_ddl"],
             target["super_ddl_role"], mac(p.parts)))
        rows = cur.fetchall()
        if not rows:
            return None
        run_id = int(rows[0]["id"])
        parts = json.loads(crypto.decrypt(rows[0]["sql_secret"]))
        # The text is in memory now. So a crash leaves no secret in the row.
        cur.execute("UPDATE service_sql_run SET status = 'running', used_at = NOW(), "
                    "       result = NULL, sql_secret = NULL WHERE id = %s", (run_id,))
        cur.execute("UPDATE service_sql_run SET sql_secret = NULL, expires_at = NOW() "
                    " WHERE id = ANY(%s)", ([int(r["id"]) for r in rows[1:]],))
        audit.log_in(cur, None, svc.actor_id, f"{svc.name} (service)",
                     "opsql_apply_started", {**details, "run_id": run_id})
    return Claim(run_id, parts, bool(rows[0]["autocommit"]))


def start_apply(svc: ServicePrincipal, target: dict, database: str, p: Plan,
                details: dict) -> int:
    """Claim the try and start the SQL. Returns the run id at once."""
    if lifecycle.is_draining():
        raise Refused(503, "restarting",
                      "Refused: QueryHub restarts now. Try again in one minute.")
    mark_lost_runs_once()
    if not _APPLY_SLOTS.acquire(blocking=False):
        raise Refused(429, "busy",
                      f"Refused: {MAX_APPLIES} SQL applies run now. Try again when "
                      "one ends.")
    try:
        claim = _claim(svc, target, database, p, details)
        if claim is None:
            raise Refused(409, "no_try",
                          "Refused: no open try of this SQL on this connection and "
                          "database. Try the SQL first. A try is open for one hour "
                          "and allows one apply.")
        with _running_lock:
            _running.add(claim.run_id)
        try:
            _apply_pool.submit(_apply, svc, target, database, claim, details)
        except BaseException:
            with _running_lock:
                _running.discard(claim.run_id)
            _end(svc, claim.run_id, "failed",
                 {"error": "QueryHub could not start the SQL. Nothing ran."}, details)
            raise
    except BaseException:
        _APPLY_SLOTS.release()
        raise
    return claim.run_id


def _apply(svc: ServicePrincipal, target: dict, database: str, claim: Claim,
           details: dict) -> None:
    """The thread of one apply: the first DM, the SQL, the record, the last DM."""
    started = time.monotonic()
    try:
        _dm_pool.submit(_dm, svc.name, claim.run_id, _start_text(claim, details))
        try:
            status, result = run_and_commit(target, database, claim.parts,
                                            claim.autocommit)
        except Exception as e:  # noqa: BLE001 -- the row must not stay `running`
            log.exception("service SQL apply %s stopped on an error", claim.run_id)
            status, result = UNKNOWN, {
                "error": f"QueryHub stopped on an internal error "
                         f"({type(e).__name__}). Check the server."}
        result["seconds"] = round(time.monotonic() - started, 1)
        _end(svc, claim.run_id, status, result, details)
        _dm_pool.submit(_dm, svc.name, claim.run_id,
                        _end_text(claim.run_id, status, result))
    except Exception:
        log.exception("service SQL apply %s: could not record the end", claim.run_id)
    finally:
        with _running_lock:
            _running.discard(claim.run_id)
        _APPLY_SLOTS.release()


def run_and_commit(target: dict, database: str, parts: list[str],
                   autocommit: bool) -> tuple[str, dict]:
    """Run the statements for real. Returns (status, result).

    `failed` says that the server kept nothing of the failed statement, and
    nothing at all when the SQL ran in one transaction. `unknown` says that
    QueryHub cannot know: the connection ended while a statement or the commit
    ran."""
    text = ";\n".join(parts)
    done: list[dict] = []
    notices: list[dict] = []

    def result(error: str | None = None, sqlstate: str | None = None) -> dict:
        out: dict = {"statements": done[:_MAX_STATEMENTS_KEPT], "notices": notices}
        if error is not None:
            out.update(error=error, sqlstate=sqlstate, statement=len(done) + 1)
            if autocommit and done:
                out["error"] += " The statements before it stay committed."
        return out

    try:
        conn = _connect(target, database, autocommit=autocommit, name="apply",
                        statement_ms=0 if autocommit else APPLY_STATEMENT_TIMEOUT_MS)
    except (psycopg.Error, LookupError) as e:
        return "failed", result(_mask(errors.scrub(e, query=text)))
    pid = conn.info.backend_pid
    xid: str | None = None
    committing = False
    try:
        _run_statements(conn, target, parts, done, notices)
        if not autocommit:
            row = conn.execute("SELECT txid_current_if_assigned()::text").fetchone()
            xid = row[0] if row else None
            committing = True
            conn.commit()
        return "ok", result()
    except LeftTransaction as e:
        return UNKNOWN, result(e.message)
    except psycopg.Error as e:
        said = _mask(errors.scrub(e, query=text))
        if not conn.broken:
            return "failed", result(said, e.sqlstate)
        # The connection ended, so the error says nothing about the change.
        return _after_lost_connection(target, database, pid, xid, committing,
                                      autocommit, result, said)
    finally:
        _close(conn)


def _after_lost_connection(target: dict, database: str, pid: int, xid: str | None,
                           committing: bool, autocommit: bool, result,
                           said: str) -> tuple[str, dict]:
    """What a second connection can tell about a run that lost its own."""
    try:
        conn = _connect(target, database, autocommit=True, name="check")
        try:
            alive = conn.execute("SELECT 1 FROM pg_stat_activity WHERE pid = %s "
                                 "   AND application_name = %s",
                                 (pid, "queryhub:service-sql-apply")).fetchone()
            state = (conn.execute("SELECT txid_status(%s::bigint)", (xid,)).fetchone()
                     if committing and xid else None)
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 -- the server can be down
        return UNKNOWN, result(f"{said} QueryHub lost the connection and could not "
                               "connect again. Check the server.")
    if alive:
        return UNKNOWN, result(f"{said} QueryHub lost the connection, and the SQL "
                               f"still runs on the server as process {pid}. Check "
                               "the server.")
    if state and state[0] == "committed":
        return "ok", result()
    if not autocommit and (not committing or (state and state[0] == "aborted")):
        return "failed", result(f"{said} The server rolled back the change.")
    return UNKNOWN, result(f"{said} QueryHub lost the connection. The last statement "
                           "can be complete or not. Check the server.")


def _end(svc: ServicePrincipal, run_id: int, status: str, result: dict,
         details: dict) -> None:
    """Record the end, with its audit row in the same transaction. The row can
    be `unknown` already: another process marks it at its start.

    The metadata db can be away when a long run ends, so this tries again."""
    for wait in (0, 2, 10, 30):
        time.sleep(wait)
        try:
            with db.transaction() as cur:
                cur.execute(
                    "UPDATE service_sql_run SET status = %s, result = %s::jsonb, "
                    "       finished_at = NOW() "
                    " WHERE id = %s AND status IN ('running', 'unknown')",
                    (status, json.dumps(result), run_id))
                audit.log_in(cur, None, svc.actor_id, f"{svc.name} (service)",
                             "opsql_apply",
                             {**details, "run_id": run_id, "result": status,
                              **{k: v for k, v in result.items() if k != "statements"},
                              "statements": result.get("statements", [])[:50]})
            return
        except Exception:
            log.exception("could not record the end of service SQL apply %s", run_id)
    log.error("service SQL apply %s ended as %s, and no row says it", run_id, status)


def run_state(svc: ServicePrincipal, run_id: int) -> dict | None:
    """The state of one run of this service, or None."""
    mark_lost_runs_once()
    row = db.fetch_one(
        "SELECT r.id, r.status, r.database_name, r.sql_masked, r.autocommit, r.result, "
        "       r.used_at, r.finished_at, t.alias "
        "  FROM service_sql_run r JOIN target_servers t ON t.id = r.target_id "
        " WHERE r.id = %s AND r.service_name = %s", (run_id, svc.name))
    if row is None:
        return None
    result = row["result"] or {}
    return {"runId": row["id"], "status": row["status"], "connection": row["alias"],
            "database": row["database_name"], "sql": row["sql_masked"],
            "autocommit": row["autocommit"],
            "startedAt": row["used_at"].isoformat() if row["used_at"] else None,
            "finishedAt": row["finished_at"].isoformat() if row["finished_at"] else None,
            "statements": result.get("statements", []),
            "notices": result.get("notices", []),
            "error": result.get("error"), "statement": result.get("statement"),
            "sqlstate": result.get("sqlstate"), "seconds": result.get("seconds")}


_lost_marked = threading.Event()


def mark_lost_runs_once() -> None:
    """`mark_lost_runs` until it works one time in this process. The web start
    calls it, and each apply and state call does too: the metadata db can be
    away at the start."""
    if _lost_marked.is_set():
        return
    try:
        lost = mark_lost_runs()
    except Exception:
        log.exception("could not mark the lost service SQL runs")
        return
    _lost_marked.set()
    if lost:
        log.warning("%d service SQL run(s) have an unknown result", lost)


def mark_lost_runs() -> int:
    """A run that is `running`, and not in this process, lost the process that
    ran it. QueryHub does not run it again.

    With two web processes, this can mark a live run of the other one. That
    run writes its real end over the mark (`_end`)."""
    note = ("QueryHub stopped before this SQL ended. The SQL can be complete, rolled "
            "back or still in progress. Check the server.")
    with _running_lock:
        own = list(_running)
    with db.transaction() as cur:
        cur.execute("UPDATE service_sql_run SET status = 'unknown', finished_at = NOW(), "
                    "       result = %s::jsonb "
                    " WHERE status = 'running' AND NOT (id = ANY(%s)) "
                    "RETURNING id, service_name", (json.dumps({"error": note}), own))
        rows = cur.fetchall()
        for r in rows:
            audit.log_in(cur, None, f"{ACTOR_PREFIX}{r['service_name']}",
                         f"{r['service_name']} (service)", "opsql_apply",
                         {"run_id": r["id"], "result": UNKNOWN, "error": note})
    for r in rows:
        _dm_pool.submit(_dm, r["service_name"], r["id"],
                        _end_text(r["id"], UNKNOWN, {"error": note}))
    return len(rows)


def shutdown() -> None:
    """Wait for the applies that run. systemd limits the wait."""
    _apply_pool.shutdown(wait=True)
    _dm_pool.shutdown(wait=True)


# ---- the DM ---------------------------------------------------------------------------

#: The DMs of one service go in one thread for this long. A night with fifty
#: applies is then one message for each super-admin, not fifty.
_THREAD_SEC = 3600
#: The sender name of these DMs. With the name of the bot, a reader takes the DM
#: for a request in QueryHub.
_SENDER = "opsql"
_DM_SQL_CHARS = 1500
#: A role change is a step of the SQL and changes no data. The DM leaves it out.
_ROLE_STEP = re.compile(r'^\s*SET\s+LOCAL\s+ROLE\s+("[^"]+"|\w+)\s*$', re.I)
# (service, user) -> (channel, ts of the first DM, when). Read by one worker.
_threads: dict[tuple[str, str], tuple[str, str, float]] = {}


def _plain(text: str) -> str:
    """`text` for Slack: the three characters that Slack reads as markup, and
    no code fence that ends the block early."""
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return text.replace("```", "` ` `")


def _start_text(claim: Claim, details: dict) -> str:
    """The server, the database and the SQL. The key and the caller are in the
    audit row of the run."""
    parts = [p for p in claim.parts if not _ROLE_STEP.match(p)] or claim.parts
    sql = ";\n".join(_mask(p) for p in parts)
    if len(sql) > _DM_SQL_CHARS:
        sql = sql[:_DM_SQL_CHARS] + "\n..."
    return (f"Run {claim.run_id} started on *{_plain(str(details.get('connection')))}* / "
            f"{_plain(str(details.get('database')))}\n"
            f"```{_plain(sql)}```")


def _end_text(run_id: int, status: str, result: dict) -> str:
    head = {"ok": f":white_check_mark: Run {run_id} is done.",
            "failed": f":x: Run {run_id} failed.",
            UNKNOWN: f":warning: The result of run {run_id} is unknown."}[status]
    said = f"\n{_plain(result['error'])}" if result.get("error") else ""
    return f"{head}{said}"


def _dm(service: str, run_id: int, text: str) -> None:
    """DM every super-admin. Best effort: Slack never stops an apply."""
    if not getattr(cfg.ENV, "slack_enabled", True):
        return
    try:
        users = [a["slack_user_id"] for a in admins.list_active()
                 if local_users.has_slack(a["slack_user_id"])
                 and admins.is_super_admin(a["slack_user_id"])]
        client = slack_client.make(token=cfg.ENV.slack_bot_token, timeout=10)
    except Exception:
        log.exception("service SQL run %s: no DM", run_id)
        return
    for user in users:
        try:
            channel, ts, at = _threads.get((service, user), ("", "", 0.0))
            if not ts or time.monotonic() - at > _THREAD_SEC:
                channel = client.conversations_open(users=user)["channel"]["id"]
                sent = client.chat_postMessage(channel=channel, username=_SENDER, text=text)
                _threads[(service, user)] = (channel, sent["ts"], time.monotonic())
            else:
                client.chat_postMessage(channel=channel, thread_ts=ts,
                                        username=_SENDER, text=text)
        except Exception as e:  # noqa: BLE001 -- the text can hold SQL: no traceback
            log.warning("service SQL run %s: DM to %s failed (%s)", run_id, user,
                        type(e).__name__)


def sweep() -> int:
    """Remove the encrypted SQL of each try whose hour ended, and each row
    older than `KEEP_DAYS`. Returns the number of rows changed. The scheduler
    loop calls it."""
    with db.transaction() as cur:
        cur.execute("UPDATE service_sql_run SET sql_secret = NULL "
                    " WHERE status = 'tried' AND sql_secret IS NOT NULL "
                    "   AND expires_at <= NOW()")
        n = cur.rowcount
        cur.execute("DELETE FROM service_sql_run "
                    " WHERE created_at < NOW() - make_interval(days => %s) "
                    "   AND status <> 'running'", (KEEP_DAYS,))
        return n + cur.rowcount
