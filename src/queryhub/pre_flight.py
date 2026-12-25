"""Pre-flight EXPLAIN check before a /sql submission becomes a real request.

We connect to the target with the credentials that match the query's mode
(ro/rw/ddl) and ask Postgres to plan the query without executing it. This
catches the common "submitted, admin approved, executor exploded" loop:

    - typos that sqlparse/safety_analyzer accepts (e.g. column names)
    - references to tables/views the role doesn't see
    - relation missing on this target

Fail-OPEN on transport / auth errors: if we can't reach the target right
now, we don't block the user — they get the same error at execution time
anyway, and a flaky network shouldn't add a sharp UX wall in the modal.

Toggle via `bot_config.pre_flight_explain` (default 'on'). Plan capture
toggle is `bot_config.query_plan_logging` (default 'off')."""
from __future__ import annotations

import json
import logging
import re
import time

import psycopg
import sqlglot

from . import config as cfg
from . import engines
from . import errors
from . import targets

log = logging.getLogger(__name__)


def is_enabled() -> bool:
    return _truthy(cfg.get_setting("pre_flight_explain", "on"))


def is_plan_logging_enabled() -> bool:
    return _truthy(cfg.get_setting("query_plan_logging", "off"))


def _truthy(v: str | None) -> bool:
    return (v or "").strip().lower() in {"on", "true", "yes", "1"}


# Leading keywords Postgres cannot EXPLAIN. ALTER / CREATE (non-AS) /
# DROP / TRUNCATE / GRANT etc. yield a misleading "syntax error at or
# near ALTER" if we try. We skip pre-flight for these and the executor
# surfaces real errors at run time after approval.
_NON_EXPLAINABLE_LEADING = {
    "ALTER", "DROP", "TRUNCATE", "GRANT", "REVOKE", "COMMENT",
    "VACUUM", "ANALYZE", "REINDEX", "CLUSTER", "REFRESH", "REASSIGN",
    "SET", "RESET", "SHOW", "BEGIN", "COMMIT", "ROLLBACK", "CALL", "DO",
    # EXPLAIN itself can't be pre-EXPLAIN'd: wrapping "EXPLAIN ANALYZE
    # SELECT ..." in another EXPLAIN yields "EXPLAIN (...) EXPLAIN ..." →
    # a syntax error that would falsely reject a valid EXPLAIN submission.
    # Skip pre-flight for it; the executor surfaces real errors at run time.
    "EXPLAIN",
}


#: A line comment or a block comment, with the white space before it.
_LEADING_NOISE = re.compile(r"\s*(?:--[^\n]*(?:\n|$)|/\*.*?\*/)", re.DOTALL)


def _leading_word(query: str) -> str:
    """First keyword of a statement, upper-case. White space and comments in
    front of it do not count: `-- why\nUPDATE ...` starts with UPDATE.

    Reading `split()[0]` gave `--` for such a statement. A write with a comment
    in front never got its affected-rows estimate, and an EXPLAIN with one was
    wrapped in a second EXPLAIN and refused as a syntax error."""
    text = query or ""
    while True:
        match = _LEADING_NOISE.match(text)
        if not match or match.end() == 0:
            break
        text = text[match.end():]
    head = text.strip().split(None, 1)
    return head[0].upper().strip("(") if head else ""


def is_explainable(query: str) -> bool:
    """True if Postgres can EXPLAIN this statement. SELECT / WITH / INSERT
    / UPDATE / DELETE / MERGE / VALUES / TABLE plan fine; most DDL does
    not. CREATE TABLE AS / CREATE MATERIALIZED VIEW AS are explainable
    but we keep CREATE out of the allow-set to stay conservative."""
    leading = _leading_word(query)
    if not leading:
        return False
    return leading not in _NON_EXPLAINABLE_LEADING and leading != "CREATE"


#: `database "x" does not exist` — SQLSTATE 3D000. A connect failure the
#: caller caused, which no retry can fix: the one OperationalError that must
#: not fail open.
#:
#: Matched on the MESSAGE, not the code, because psycopg leaves `sqlstate`
#: None on a failure raised during connect — measured on this build, against a
#: real server, before relying on it. The code is still checked first in case
#: a later psycopg fills it in. Postgres's wording for 3D000 is a fixed
#: format string (`database "%s" does not exist`), so the pattern is as stable
#: as the code would have been.
_INVALID_CATALOG_NAME = "3D000"
_NO_SUCH_DATABASE_RE = re.compile(r'database "[^"]*" does not exist',
                                  re.IGNORECASE)


def _is_missing_database(exc: Exception) -> bool:
    """True when the server said the database does not exist."""
    if getattr(exc, "sqlstate", None) == _INVALID_CATALOG_NAME:
        return True
    return bool(_NO_SUCH_DATABASE_RE.search(str(exc)))


def _set_search_path_sql(default_schema: str | None = None) -> str:
    """The SET LOCAL search_path for a submit-time EXPLAIN.

    Same order as the executor for ro/rw, so the plan the approver sees
    resolves names like the run does. Without a default schema the text is
    the same as it always was."""
    if not default_schema:
        return "SET LOCAL search_path = pg_catalog, public"
    from . import query_safety  # local: keep this module's imports light
    if not query_safety.valid_default_schema(default_schema):
        # The submit path refuses such a name first. Never put it in SQL.
        raise ValueError("default schema is not one plain schema name")
    return ("SET LOCAL search_path = pg_catalog, "
            + query_safety.quote_schema(default_schema) + ", public")


def explain(
    target_id: int,
    database: str,
    mode: str,
    query: str,
    *,
    summary: bool = False,
    allow_write: bool = False,
    tag: str = "",
    default_schema: str | None = None,
) -> tuple[bool, str | None, list | None]:
    """Run EXPLAIN against the target. Returns (ok, error, plan).
      ok=True,  error=None, plan=list-or-None  → query parses+plans cleanly.
      ok=False, error=str,  plan=None          → surfaceable error to user.

    Plan is the JSON output of `EXPLAIN (FORMAT JSON ...)` (a list with a
    single dict, per Postgres convention). We always run with FORMAT JSON
    for parseability — it's cheap.

    RO ONLY. The caller must pass mode='ro'; any other mode is skipped
    (returns ok=True, plan=None) because:
      - `EXPLAIN INSERT/UPDATE/DELETE` is rejected in a READ ONLY
        transaction and would EXECUTE if run read-write — and only the
        first statement of a multi-statement payload gets the EXPLAIN
        prefix, so the rest would run before approval.
      - DDL can't be EXPLAIN'd by Postgres at all.

    Multi-statement queries are also skipped: EXPLAIN prefixes only the
    first statement, so the rest would execute. We only EXPLAIN a single
    RO statement.

    A 2s statement_timeout keeps the whole pre-flight inside Slack's 3s
    ack() deadline and blocks planner-bomb DoS via long-planning queries.
    """
    # The Slack submit path only pre-EXPLAINs a single RO statement
    # (allow_write=False). The web /explain opts in with allow_write=True to
    # also plan a single RW statement: EXPLAIN runs with ANALYZE OFF, so the
    # write is planned but NEVER executed — it just needs a read-WRITE session
    # (a read-only txn rejects a data-modifying statement even under EXPLAIN).
    # DDL is never explainable and is filtered by the caller + is_explainable.
    if mode == "ro":
        session_read_only = True
    elif mode == "rw" and allow_write:
        session_read_only = False
    else:
        return True, None, None
    try:
        stmts = [s for s in sqlglot.parse(query, read="postgres") if s is not None]
        if len(stmts) != 1:
            return True, None, None  # multi-statement / empty → skip
    except Exception:
        # Parse trouble — let the real EXPLAIN below surface any error.
        pass

    target = targets.get(target_id)
    if target is None:
        return False, f"QueryHub found no target with id {target_id}.", None

    # Pre-flight EXPLAIN (FORMAT JSON ...) is Postgres syntax. For an engine
    # that doesn't support it (SQL Server, ClickHouse), no-op (fail-open) —
    # the engine-aware safety layer is the real guard, and running a PG
    # EXPLAIN against a T-SQL target would just error.
    if not engines.spec(target.engine).supports_explain:
        return True, None, None

    try:
        db_user, password = targets.get_credentials(target_id, mode)
    except LookupError as e:
        return False, str(e), None

    # SUMMARY ON adds "Planning Time" without executing (the web plan view
    # shows it); it is off by default so the Slack submit path is byte-for-
    # byte unchanged. ANALYZE stays OFF either way — nothing runs.
    _summary = ", SUMMARY ON" if summary else ""
    # `tag` is the audit comment (see `sql_audit_comment`), or "".
    explain_sql = (
        tag
        + f"EXPLAIN (FORMAT JSON, ANALYZE OFF, COSTS ON, BUFFERS OFF{_summary}) "
        + query
    )

    try:
        with psycopg.connect(
            host=target.host,
            port=target.port,
            dbname=database,
            user=db_user,
            password=password,
            connect_timeout=2,
            **cfg.target_ssl_kwargs(target.host),
            application_name=f"queryhub:explain target={target.alias}"[:63],
            # Tight 2s caps so the whole pre-flight fits inside Slack's
            # 3s ack() deadline on view_submission. Planner-slow queries
            # (e.g. heavily-partitioned tables) trip statement_timeout
            # and fail-open below — request still gets through, just
            # without the typo / missing-relation early-warning.
            options="-c statement_timeout=2000 -c idle_in_transaction_session_timeout=3000",
        ) as conn, conn.cursor() as cur:
            # Belt-and-suspenders: for an RO statement pin the transaction
            # read-only too (RO creds already can't write). An RW plan preview
            # (allow_write) must stay read-WRITE so EXPLAIN accepts the
            # statement type — ANALYZE OFF still means nothing executes.
            if session_read_only:
                cur.execute("SET TRANSACTION READ ONLY")
            # Pin search_path so the planner doesn't resolve unqualified
            # identifiers via attacker-controlled schemas during EXPLAIN.
            # MUST match the executor's order (pg_catalog FIRST) — with
            # `public` first, a same-named object in a writable schema can
            # shadow a built-in (CVE-2018-1058 class), and, worse, submit-time
            # EXPLAIN would resolve a name differently from the run that the
            # admin then approves.
            cur.execute(_set_search_path_sql(default_schema))
            # prepare=True sends the text with the extended protocol, where the
            # SERVER refuses more than one statement. See the note "Why every EXPLAIN here" below.
            cur.execute(explain_sql, prepare=True)
            row = cur.fetchone()
            plan = row[0] if row else None
            return True, None, plan
    except psycopg.OperationalError as e:
        # Network / auth / timeout — fail-open. User isn't punished for our
        # transport problems; if it's still broken at execution time the
        # executor will surface the real error.
        #
        # EXCEPT when the server told us the request itself is impossible.
        # `3D000 invalid_catalog_name` means the database does not exist: not
        # a transport problem, not transient, and it will never succeed no
        # matter how long anybody waits. Request 7596 rode this open door —
        # a database from a DIFFERENT server reached submit, this branch
        # swallowed `database "atlas" does not exist` as if it were a
        # timeout, an approver spent 45 minutes on it, and it failed at
        # execution with the same message. Only that one code is surfaced:
        # an auth failure is OUR bad credential and still fails open,
        # because telling a requester about it helps nobody.
        if _is_missing_database(e):
            return False, errors.scrub(e, query=query), None
        log.warning(
            "pre-flight EXPLAIN fail-open on operational error "
            "(target=%s db=%s mode=%s): %s",
            target.alias, database, mode, e,
        )
        return True, None, None
    except psycopg.Error as e:
        # Real SQL-level error: syntax / permission / missing-relation /
        # invalid type. Surface it. The requester wrote every value in the
        # message, so `query` lets scrub() keep them.
        return False, errors.scrub(e, query=query), None


# Leading keywords whose affected-row count an admin wants before
# approving — these all produce a `ModifyTable` plan node.
_WRITE_LEADING = {"UPDATE", "DELETE", "INSERT", "MERGE"}


def explain_write_estimate(
    target_id: int,
    database: str,
    mode: str,
    query: str,
    *,
    tag: str = "",
    default_schema: str | None = None,
) -> str | None:
    """Estimated affected-row hint for a single data-modifying statement
    (UPDATE / DELETE / INSERT / MERGE), or None when unavailable.

    The estimate matters most for exactly the queries `explain()` skips:
    a reviewer approving a DELETE wants "~X rows affected" up front. We
    get it without running the write:

      - `EXPLAIN` WITHOUT `ANALYZE` only PLANS; it never executes the
        statement. The top `ModifyTable` node carries `Plan Rows` =
        estimated affected rows.
      - We use the rw credential (it has the privilege to *plan* the
        write; the ro role would hit "permission denied") but pin the
        transaction `READ ONLY`, so even an accidental write-path — or
        the tail of a multi-statement payload, which only the first
        statement's EXPLAIN prefix would spare — is rejected by Postgres
        rather than executed.
      - Single statement only (belt to the READ ONLY suspenders).
      - Fail-OPEN on any trouble: a missing hint must never block a
        submission.
    """
    if mode != "rw":
        return None
    try:
        stmts = [s for s in sqlglot.parse(query, read="postgres") if s is not None]
        if len(stmts) != 1:
            return None
    except Exception:
        return None
    verb = _leading_word(query)
    if verb not in _WRITE_LEADING:
        return None

    target = targets.get(target_id)
    if target is None:
        return None
    try:
        db_user, password = targets.get_credentials(target_id, "rw")
    except LookupError:
        return None

    explain_sql = (tag + "EXPLAIN (FORMAT JSON, ANALYZE OFF, COSTS ON, BUFFERS OFF) "
                   + query)
    try:
        with psycopg.connect(
            host=target.host,
            port=target.port,
            dbname=database,
            user=db_user,
            password=password,
            connect_timeout=2,
            **cfg.target_ssl_kwargs(target.host),
            application_name=f"queryhub:explain-write target={target.alias}"[:63],
            options="-c statement_timeout=2000 -c idle_in_transaction_session_timeout=3000",
        ) as conn, conn.cursor() as cur:
            # The write never executes: EXPLAIN-only plus a READ ONLY txn.
            cur.execute("SET TRANSACTION READ ONLY")
            # Same order as the executor (pg_catalog first) — see the note on
            # the read path above.
            cur.execute(_set_search_path_sql(default_schema))
            cur.execute(explain_sql, prepare=True)  # see "Why every EXPLAIN here"
            row = cur.fetchone()
            plan = row[0] if row else None
    except psycopg.Error as e:
        # Includes the READ ONLY rejection if a multi-statement tail ever
        # reached here — fail-open, the executor surfaces real errors later.
        log.warning("write-estimate fail-open (target=%s db=%s): %s",
                    target.alias, database, e)
        return None

    return _write_estimate_text(verb, plan)


def _write_estimate_text(verb: str, plan: list | None) -> str | None:
    """The one-line "~N rows affected" hint for a planned write, or None."""
    rows = _affected_rows(plan)
    if rows is None:
        return None
    return f":pencil2: Estimate: ~{_fmt_int(rows)} rows affected ({verb.title()})"


def _affected_rows(plan: list | None) -> int | None:
    """Estimated affected-row count from an EXPLAIN plan of a write, or
    None if the plan is unparseable.

    A ModifyTable node reports 0 output rows without RETURNING, so the
    estimate is the rows its child scan feeds it. With RETURNING the root
    carries the count, so we fall back to the root estimate."""
    if not plan or not isinstance(plan, list) or not isinstance(plan[0], dict):
        return None
    root = plan[0].get("Plan") or {}
    rows = int(root.get("Plan Rows") or 0)
    if root.get("Node Type") == "ModifyTable":
        child_rows = sum(int(ch.get("Plan Rows") or 0)
                         for ch in (root.get("Plans") or []))
        if child_rows:
            rows = child_rows
    return rows


# ---------------------------------------------------------------------------
# Whole-request validation: plan EVERY statement, run none.
# ---------------------------------------------------------------------------
#
# `explain()` plans one read-only statement and skips the rest.
# `explain_write_estimate()` plans one write but throws its errors away. So a
# typo in an UPDATE, or in the third SELECT of a script, went to an approver,
# was approved, and the requester met the error only when it ran. Over 90 days
# 65 requests failed after approval with a typo-class error. 40 were
# multi-statement RO, 11 were RW, and in 61 of the 65 the same person ran a
# corrected query on the same target within a day.
#
# `validate_statements()` closes that gap: one connection, one READ ONLY
# transaction, one EXPLAIN per statement. EXPLAIN without ANALYZE plans a
# statement and never executes it, and the transaction is read-only on top of
# that, so a statement that slipped past the planner still cannot write.

# Why every EXPLAIN here is sent with `prepare=True`.
#
# psycopg sends a text without parameters with the SIMPLE query protocol, and the
# server then runs every statement in it. A READ ONLY transaction does not stop a
# tail such as `ROLLBACK; DELETE ...`, `COMMIT; DELETE ...` or `END; DELETE ...`:
# the tail ends the transaction, and the DELETE runs in a new, writable one. That
# is how an EXPLAIN in front of a multi-statement payload once ran its tail
# before approval (13c53ff). Measured on PostgreSQL 18: the row was deleted.
#
# The EXTENDED protocol parses one statement per message, and the server refuses a
# text with more than one ("cannot insert multiple commands into a prepared
# statement"). So a hidden tail cannot run, even if the statement split that fed
# this module disagreed with PostgreSQL about where a statement ends. The same
# five tails, sent this way, all stay out.

#: SQLSTATE classes that mean "this request is wrong". 42 = syntax error or
#: access rule violation (unknown column, table or function, bad grouping,
#: ambiguous name, wrong type). 22 = data exception raised while planning a
#: literal, such as `'abc'::int`.
_BLOCKING_SQLSTATE_CLASSES = ("42", "22")
#: Feature not supported: the statement can never run as written.
_BLOCKING_SQLSTATES = frozenset({"0A000"})
#: The one class-42 code that is not a mistake in the request. The executor can
#: run a request under a team role (`SET LOCAL ROLE`), and that role can hold
#: other privileges than the login planned with here. A privilege complaint from
#: the login proves nothing about the run, and an editor cannot fix it. It fails
#: open.
_NOT_BLOCKING_SQLSTATES = frozenset({"42501"})

#: Time for the whole validation, connect included. The Slack modal must ack
#: within 3 s, so a slow target costs the check, never the submission.
_VALIDATE_BUDGET_S = 2.0
#: Below this much budget left, stop planning and let the request through.
_MIN_STATEMENT_MS = 150


def script_validation_enabled() -> bool:
    """Runtime kill switch for validate_statements(). On by default."""
    return _truthy(cfg.get_setting("pre_flight_validate_scripts", "on"))


def _leading_is_explainable(leading: str) -> bool:
    """Same rule as is_explainable(), on a classified leading word."""
    return leading not in _NON_EXPLAINABLE_LEADING and leading != "CREATE"


def validate_statements(
    target_id: int,
    database: str,
    mode: str,
    statements: list,
    *,
    budget_s: float = _VALIDATE_BUDGET_S,
    tag: str = "",
    default_schema: str | None = None,
) -> tuple[bool, str | None, str | None]:
    """Plan every statement of a request. Returns (ok, error, hint).

      ok=False, error=str  → a statement is wrong; `error` is safe to show.
      ok=True,  hint=str   → one data-modifying statement: the same
                             "~N rows affected" line explain_write_estimate gives.
      ok=True,  hint=None  → nothing wrong found, or nothing checkable.

    `statements` are the StatementInfo items from query_safety.analyze: the
    split the executor will run. SET statements are skipped. They cannot
    change what a name resolves to, and a `statement_timeout = 0` among them
    would remove the cap this function relies on. Checking stops at the first
    DDL statement, because a schema change can alter what later statements
    resolve to.

    Fails OPEN on every environment problem: an unreachable target, a
    timeout, a lock wait, an unexpected SQLSTATE, a spent budget. A missing
    check must never block a submission. The one exception is a database that
    does not exist, which is the requester's mistake and is surfaced.

    RO and RW only, and only for engines with a PostgreSQL-style EXPLAIN.
    """
    if mode not in ("ro", "rw"):
        return True, None, None

    main = [s for s in statements if getattr(s, "kind", "") != "set"]
    plannable: list[tuple[int, str, str]] = []  # (position, leading word, sql)
    for position, stmt in enumerate(main, start=1):
        if stmt.kind == "ddl":
            break
        leading = (stmt.leading or "").upper()
        if _leading_is_explainable(leading) and (stmt.rewritten or "").strip():
            plannable.append((position, leading, stmt.rewritten))
    if not plannable:
        return True, None, None

    target = targets.get(target_id)
    if target is None or not engines.spec(target.engine).supports_explain:
        return True, None, None
    try:
        db_user, password = targets.get_credentials(target_id, mode)
    except LookupError:
        # No credential for this tier. The submit path has its own checks and
        # the executor says so at run time.
        return True, None, None

    started = time.monotonic()
    current = plannable[0][0]
    current_sql = plannable[0][2]
    first_plan = None
    try:
        with psycopg.connect(
            host=target.host,
            port=target.port,
            dbname=database,
            user=db_user,
            password=password,
            connect_timeout=2,
            **cfg.target_ssl_kwargs(target.host),
            application_name=f"queryhub:validate target={target.alias}"[:63],
            # A planned write takes a brief row-exclusive lock on its table.
            # Do not queue behind DDL for longer than a second, and do not hold
            # an idle transaction open if this process stalls.
            options="-c lock_timeout=1000 -c idle_in_transaction_session_timeout=3000",
        ) as conn, conn.cursor() as cur:
            # Nothing here may write, whatever the statement says.
            cur.execute("SET TRANSACTION READ ONLY")
            # Same order as the executor (pg_catalog first): see explain().
            cur.execute(_set_search_path_sql(default_schema))
            for index, (position, _leading, sql) in enumerate(plannable):
                left_ms = int((budget_s - (time.monotonic() - started)) * 1000)
                if left_ms < _MIN_STATEMENT_MS:
                    log.info(
                        "pre-flight validation out of time after %d of %d "
                        "statements (target=%s); letting the request through",
                        index, len(plannable), target.alias)
                    break
                current = position
                current_sql = sql
                cur.execute(f"SET LOCAL statement_timeout = {min(left_ms, 2000)}")
                cur.execute(
                    tag + "EXPLAIN (FORMAT JSON, ANALYZE OFF, COSTS ON, BUFFERS OFF) "
                    + sql, prepare=True)  # see "Why every EXPLAIN here"
                row = cur.fetchone()
                if index == 0:
                    first_plan = row[0] if row else None
    except psycopg.OperationalError as e:
        # Network, auth, timeout, lock wait: fail open. A database that does
        # not exist is not one of those; see explain() for the story.
        if _is_missing_database(e):
            return False, errors.scrub(e, query=current_sql), None
        log.warning(
            "pre-flight validation fail-open on operational error "
            "(target=%s db=%s mode=%s): %s", target.alias, database, mode, e)
        return True, None, None
    except psycopg.Error as e:
        state = getattr(e, "sqlstate", None) or ""
        if "multiple commands" in str(e):
            # One statement of the request holds more than one command for
            # PostgreSQL. The statement split disagreed with the server.
            log.warning(
                "pre-flight: a statement holds more than one command "
                "(target=%s db=%s mode=%s); refused", target.alias, database, mode)
        blocking = (state[:2] in _BLOCKING_SQLSTATE_CLASSES
                    or state in _BLOCKING_SQLSTATES)
        if blocking and state not in _NOT_BLOCKING_SQLSTATES:
            where = f"Statement {current} of {len(main)}: " if len(main) > 1 else ""
            return False, where + errors.scrub(e, query=current_sql), None
        log.warning(
            "pre-flight validation fail-open on sqlstate %r "
            "(target=%s db=%s mode=%s): %s",
            state, target.alias, database, mode, e)
        return True, None, None

    hint = None
    if (mode == "rw" and len(main) == 1 and plannable[0][1] in _WRITE_LEADING
            and first_plan is not None):
        hint = _write_estimate_text(plannable[0][1], first_plan)
    return True, None, hint


# ---------------------------------------------------------------------------
# Risk analysis — turn an EXPLAIN plan into a short admin-facing hint.
# ---------------------------------------------------------------------------


def _walk_plan_nodes(node: dict):
    """Yield every plan node depth-first, starting at `node`."""
    if not isinstance(node, dict):
        return
    yield node
    for child in node.get("Plans", []) or []:
        yield from _walk_plan_nodes(child)


def analyze_plan(plan: list | None) -> dict | None:
    """Reduce an EXPLAIN (FORMAT JSON) plan to a risk summary dict:

        {
          "total_cost":  float,    # top node Total Cost
          "est_rows":    int,      # top node Plan Rows (estimated output)
          "seq_scans":   [(relation, est_rows), ...],  # all Seq Scan nodes
          "flags":       ["seq_scan_large", "high_cost"],
          "has_risk":    bool,
        }

    Returns None when the plan is missing or unparseable (caller treats
    that as 'no hint available'). Thresholds come from bot_config so an
    operator can tune sensitivity without a redeploy."""
    if not plan or not isinstance(plan, list):
        return None
    root = plan[0].get("Plan") if isinstance(plan[0], dict) else None
    if not isinstance(root, dict):
        return None

    seq_rows_threshold = cfg.get_int("risk_seq_scan_rows", 100000)
    high_cost_threshold = cfg.get_int("risk_high_cost", 50000)

    total_cost = float(root.get("Total Cost") or 0.0)
    est_rows = int(root.get("Plan Rows") or 0)
    est_width = int(root.get("Plan Width") or 0)   # bytes per output row
    est_bytes = est_rows * est_width               # estimated result size

    seq_scans: list[tuple[str, int]] = []
    for n in _walk_plan_nodes(root):
        if n.get("Node Type") == "Seq Scan":
            rel = n.get("Relation Name") or "?"
            rows = int(n.get("Plan Rows") or 0)
            seq_scans.append((rel, rows))

    flags: list[str] = []
    if any(rows >= seq_rows_threshold for _, rows in seq_scans):
        flags.append("seq_scan_large")
    if total_cost >= high_cost_threshold:
        flags.append("high_cost")

    return {
        "total_cost": total_cost,
        "cost_band": _cost_band(total_cost),
        "est_rows": est_rows,
        "est_bytes": est_bytes,
        "seq_scans": seq_scans,
        "flags": flags,
        "has_risk": bool(flags),
    }


def plan_estimate(plan) -> tuple[int | None, list[str]]:
    """(estimated rows, tables) of a stored plan, for the approval queue.

    `plan` is `requests.explain_plan`: the list that `EXPLAIN (FORMAT JSON)`
    gives, with the node tree under "Plan". The submit path stores it when
    `pre_flight_explain` and `query_plan_logging` are both on.

      rows    the estimate of the top node. For a write (ModifyTable), the
              rows its input gives it, the same number as the "~N rows
              affected" hint.
      tables  each "Relation Name" in the tree, in plan order, once each.

    (None, []) when there is no plan, for the 64 KB truncation marker, and
    for any shape that is not a PostgreSQL plan. Pure: no I/O."""
    if isinstance(plan, str):
        try:
            plan = json.loads(plan)
        except ValueError:
            return None, []
    if not isinstance(plan, list) or not plan or not isinstance(plan[0], dict):
        return None, []
    root = plan[0].get("Plan")
    if not isinstance(root, dict) or "Plan Rows" not in root:
        return None, []
    try:
        rows = _affected_rows(plan)
        tables: list[str] = []
        for node in _walk_plan_nodes(root):
            name = node.get("Relation Name")
            if isinstance(name, str) and name and name not in tables:
                tables.append(name)
    except (AttributeError, TypeError, ValueError):
        return None, []
    return rows, tables


def _fmt_int(n: int) -> str:
    """Compact human count: 1234 → 1.2K, 5200000 → 5.2M."""
    if n is None:
        return "?"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}K"
    return str(n)


def _fmt_bytes(n: int) -> str:
    """Compact human size: 2048 → 2 KB, 357000000 → 340 MB."""
    if not n:
        return "0 B"
    units = ["B", "KB", "MB", "GB", "TB"]
    size = float(n)
    i = 0
    while size >= 1024 and i < len(units) - 1:
        size /= 1024
        i += 1
    if i == 0:
        return f"{int(size)} {units[i]}"
    return f"{size:.0f} {units[i]}" if size >= 10 else f"{size:.1f} {units[i]}"


def _cost_band(cost: float) -> str:
    """Translate the abstract planner cost into a t-shirt size.
    PostgreSQL cost has no real-world unit (it's relative to a single
    sequential page read = 1.0), so a size reads far better than the
    raw number. Boundaries: trivial point-lookups land in XS/S, big
    table scans in L/XL."""
    if cost < 100:
        return "XS"
    if cost < 1_000:
        return "S"
    if cost < 50_000:
        return "M"
    if cost < 1_000_000:
        return "L"
    return "XL"


def risk_summary_text(plan: list | None) -> str | None:
    """Build a one-line, Slack-mrkdwn risk hint from an EXPLAIN plan.
    Returns None when there's no plan (DDL / fail-open) so the caller
    can omit the line entirely rather than print a noisy placeholder.

    The abstract planner cost is never shown raw — it's translated into
    an estimated result size (rows × width) plus a weight band, both of
    which mean something to a human reviewer.

    Examples:
      :bar_chart: Index Scan · ~12 rows (~2 KB) · light
      :warning: Seq scan on `transactions` (~5.2M rows, ~340 MB) · very heavy
    """
    a = analyze_plan(plan)
    if a is None:
        return None

    rows_str = _fmt_int(a["est_rows"])
    size_str = _fmt_bytes(a["est_bytes"])
    band = a["cost_band"]
    # Raw planner cost kept as a trailing technical reference for DBAs
    # who read EXPLAIN output directly; the size + band carry the
    # human-readable meaning ahead of it.
    cost_ref = f"cost {_fmt_int(int(a['total_cost']))}"

    if a["has_risk"]:
        bits = []
        if "seq_scan_large" in a["flags"] and a["seq_scans"]:
            # Name the biggest seq-scanned relation.
            rel, rows = max(a["seq_scans"], key=lambda x: x[1])
            bits.append(f"Seq scan on `{rel}` (~{_fmt_int(rows)} rows, ~{size_str})")
        else:
            bits.append(f"~{rows_str} rows (~{size_str})")
        detail = " · ".join(bits)
        return f":warning: {detail} · size `{band}` ({cost_ref})"

    # Clean plan — still show the headline so the admin always has a
    # "what will this do" line (per the always-show decision).
    node_type = "Plan"
    if plan and isinstance(plan[0], dict):
        root = plan[0].get("Plan") or {}
        node_type = root.get("Node Type") or "Plan"
    return f":bar_chart: {node_type} · ~{rows_str} rows (~{size_str}) · size `{band}` ({cost_ref})"


# The stored hint lines that this module writes, as patterns. The Slack card
# shows a short form of each. `rows` is a count as `_fmt_int` writes it.
_SHORT_PLAN_RE = re.compile(
    r"^:bar_chart: .*? · ~(?P<rows>[\d.]+[KM]?) rows \(~[^)]*\) · "
    r"size `(?P<band>[A-Z]+)` \(cost [^)]*\)$")
_SHORT_SEQ_RE = re.compile(
    r"^:warning: Seq scan on `(?P<rel>[^`]+)` \(~(?P<rows>[\d.]+[KM]?) rows, "
    r"~[^)]*\) · size `(?P<band>[A-Z]+)` \(cost [^)]*\)$")
_SHORT_RISK_RE = re.compile(
    r"^:warning: ~(?P<rows>[\d.]+[KM]?) rows \(~[^)]*\) · "
    r"size `(?P<band>[A-Z]+)` \(cost [^)]*\)$")
_SHORT_WRITE_RE = re.compile(
    r"^:pencil2: Estimate: ~(?P<rows>[\d.]+[KM]?) rows affected \([A-Za-z]+\)$")


def _rows_word(rows: str) -> str:
    """`~1 row` or `~12 rows`, from a count that `_fmt_int` wrote."""
    return f"~{rows} row" if rows == "1" else f"~{rows} rows"


def risk_summary_short(text: str | None) -> str | None:
    """The short form of a stored hint, for one line of a Slack card.

    The card drops the plan node, the byte size and the raw cost. It keeps the
    row estimate, the size band and the name of a large table that the plan
    scans in full.

      :bar_chart: Sort · ~1 rows (~68 B) · size `XS` (cost 2)   ~1 row, size `XS`
      :warning: Seq scan on `t` (~5.2M rows, ~340 MB) · ...     :warning: Seq scan on `t`, ~5.2M rows, size `L`
      :pencil2: Estimate: ~3 rows affected (Update)             ~3 rows affected

    None for a hint that this module did not write, the Athena cost line for
    example. The caller shows that hint in full."""
    if not text:
        return None
    m = _SHORT_PLAN_RE.match(text)
    if m:
        return f"{_rows_word(m['rows'])}, size `{m['band']}`"
    m = _SHORT_SEQ_RE.match(text)
    if m:
        return (f":warning: Seq scan on `{m['rel']}`, {_rows_word(m['rows'])}, "
                f"size `{m['band']}`")
    m = _SHORT_RISK_RE.match(text)
    if m:
        return f":warning: {_rows_word(m['rows'])}, size `{m['band']}`"
    m = _SHORT_WRITE_RE.match(text)
    if m:
        return f"{_rows_word(m['rows'])} affected"
    return None
