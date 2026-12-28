"""Executes approved queries against target servers in a background worker pool.

Runs the query with a per-statement timeout, streams up to max_rows into a CSV,
uploads the CSV (or a status message) to the requester, and updates request +
admin DMs with the final outcome.
"""
from __future__ import annotations

import collections
import csv
import itertools
import functools
import json
import io
import logging
import os
import re
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
import dataclasses
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any

import psycopg
from psycopg import sql as pgsql

try:
    from slack_sdk.errors import SlackApiError
except ModuleNotFoundError:  # vanilla profile: the [slack] extra isn't installed
    class SlackApiError(Exception):  # type: ignore[no-redef]  # sentinel; Slack delivery paths don't run here
        pass

if TYPE_CHECKING:  # only a type hint — no runtime dependency on slack_sdk
    from slack_sdk.web import WebClient

from . import display_time
from . import access, admins, audit, auto_approve, cancellation, capped_admin, cell_format, core_submit, db, emergency, engines, errors, jr_dba, local_users, origins, owner_roles, pg_types, pii, pii_lineage, profile_sync, query_safety, query_secrets, ratings, replicas, requesters, row_limits, schema_catalog, sql_audit_comment, stmt_guard, tab_session, targets, teams
from . import config as cfg
from .slack_app import notifications

log = logging.getLogger(__name__)

_POOL_WORKERS = 4
_pool = ThreadPoolExecutor(max_workers=_POOL_WORKERS, thread_name_prefix="sql-exec")
# Per-person cap of submit(): running counts and wait lists, by requester id.
_person_running: dict[str, int] = {}
_person_waiting: dict[str, collections.deque] = {}
_person_lock = threading.Lock()
# There is deliberately no global write lock. The old one wrapped the ENTIRE CSV
# write ("guard CSV file writes if we ever share names"), so every
# result-producing query serialized behind it: the pool advertised 4 workers but
# delivered 1 for exactly the queries that take longest. Result paths are unique
# by construction — `req_<request_id>_q<n>_<utc-timestamp>` — and a request id is
# claimed by a single executor, so two writers cannot target the same file.

# Leading keywords whose statements only READ, so they can be streamed instead
# of materialised. DML is excluded on purpose: the server reports no rowcount
# for a streamed statement and the DML paths need it.
_STREAMABLE_LEADING = frozenset({"SELECT", "WITH", "VALUES", "TABLE", "EXPLAIN", "SHOW"})

# Header for the plan file when the plan did not arrive as a single named
# column (FORMAT JSON/YAML/XML, or a driver that names it something else).
_PLAN_COLUMN = "QUERY PLAN"
_NO_ROW = object()

def _results_dir() -> Path:
    """Where result files are written.

    Env-configurable, because it was a hardcoded absolute path and that made
    the app unrunnable anywhere the path did not exist — a container being the
    obvious case, where the first approved query wrote nothing and the request
    sat in 'executing' until the lease reconciler noticed.

    The default is unchanged so an existing install keeps finding its files;
    QH_RESULTS_DIR overrides it (docker sets it to a volume).
    """
    raw = (os.environ.get("QH_RESULTS_DIR") or "").strip()
    return Path(raw) if raw else Path("/var/lib/queryhub/results")


CSV_DIR = _results_dir()


def _fmt_count(n: int) -> str:
    """Thousand-separated integer, e.g. 6_990_295 -> '6,990,295'."""
    return f"{n:,}"


def _fmt_duration(seconds: float) -> str:
    """Human-readable elapsed time. Sub-second uses ms; sub-minute keeps
    one decimal; minutes and hours drop the smaller unit when zero."""
    if seconds < 1:
        return f"{seconds * 1000:.0f} ms"
    if seconds < 60:
        return f"{seconds:.1f} s"
    if seconds < 3600:
        m, s = divmod(int(round(seconds)), 60)
        return f"{m}m {s}s" if s else f"{m}m"
    h, rem = divmod(int(round(seconds)), 3600)
    m, _ = divmod(rem, 60)
    return f"{h}h {m}m" if m else f"{h}h"


def _approved_by(request: dict) -> str:
    """The start of an "Approved by ..." status line.

    A person is mentioned. QueryHub's own approval (a waiver, the fingerprint
    cache or a super-admin's access) has no Slack user to mention, and a
    mention of the AUTO marker shows as a broken user. It is named in words
    instead. The older ':' marker keeps the label that its row carries."""
    by = request.get("decided_by_slack_id")
    if by == auto_approve.AUTO_DECIDED_BY:
        return "*Auto-approved* by QueryHub"
    if by and ":" not in by:
        return f"*Approved* by <@{by}>"
    return f"*Approved* by {request.get('decided_by_name') or 'an admin'}"


def _fmt_approve_ts(request: dict) -> str:
    """Compact ', <time> <zone>' suffix for the admin's 'Approved by ...'
    line. Reads requests.decided_at when present; returns an empty string
    for auto-approved or older rows missing the column. Always the display
    timezone: admin DMs are broadcast (one shared block stream per request),
    so a single timezone keeps the message consistent across every admin's
    copy.

    The card carries the day of the request, so the time alone is enough for
    a decision on that day. A decision on a later day gets its date too."""
    dt = request.get("decided_at")
    if dt is None:
        return ""
    try:
        asked = display_time.to_display(request.get("created_at"))
        decided = display_time.to_display(dt)
    except (TypeError, ValueError):
        asked = decided = None
    if asked is not None and decided is not None and asked.date() == decided.date():
        return f", {display_time.stamp(dt, '%H:%M')}"
    return f", {display_time.stamp(dt)}"


def _decided_line(request: dict, emoji: str, outcome: str) -> str:
    """The last line of the approver card after a run.

    `:white_check_mark: *Approved* by <@U1>, 20:07 TR  ·  executed: 1 row, 113 ms`"""
    return f"{emoji} {_approved_by(request)}{_fmt_approve_ts(request)}  ·  {outcome}"


def _build_application_name(request: dict) -> str:
    """Identify the connection in pg_stat_activity / log_line_prefix.
    Pattern: `queryhub req=<id> by=<email-or-slack-id>`. Email is preferred
    (human-readable in logs); falls back to slack ID when the bot hasn't
    backfilled email yet. Truncated to Postgres' 63-byte application_name
    limit on the safe side (bytes ≠ chars for utf-8 emails). Don't bother
    raising on overflow — Postgres just truncates."""
    requester_id = request["requester_slack_id"]
    by = profile_sync.lookup_email(requester_id) or requester_id
    name = f"queryhub req={request['id']} by={by}"
    return name[:63]


def _super_role_for(principal_id: str, target_id: int,
                    mode: str | None = None) -> str | None:
    """The role a super-admin's session enters on this target, or None.

    ONLY for DDL. The role is a member of `rds_superuser`, and it was granted
    to all three logins because two RO requests (#4223, #4224) failed with
    "Permission denied to set role" — the SELECTs never ran, they died on the
    SET ROLE this function had asked for regardless of tier. Granting the
    membership fixed the symptom and made the shared read-only password a
    fleet-wide superuser credential.

    A read does not need it: the RO login inherits `pg_read_all_data`, and 42
    of the 48 elevated executions on record were RO ones that would have run
    unaided. A write does not need it either — the RW login holds explicit
    grants, and no RW request has ever been executed elevated. DDL is the case
    the role exists for: the bot's login owns nothing, so CREATE/ALTER fails
    with 42501 without it.

    The bot's login owns nothing on a target, so DDL fails with 42501 — and
    giving that login standing privileges would put them in every session it
    opens, for every user. Instead the connection of one request ENTERS the
    role: the executor gives it as the connection-time role (`-c role=`, see
    _role_at_connect), and the membership is granted WITH INHERIT FALSE so it
    is inert until entered.

    Read live and gated on is_super_admin here rather than passed in, for the same
    reason the tier re-check is: this runs at EXECUTION, and standing can have
    changed since the request was approved.

    Returns None when the requester is not a super-admin or the target names no
    role — both of which mean "run as the login, exactly as before".
    """
    if mode is not None and mode != "ddl":
        return None
    if not admins.is_super_admin(principal_id):
        return None
    row = db.fetch_one(
        "SELECT super_ddl_role FROM target_servers WHERE id = %s", (target_id,))
    return (row or {}).get("super_ddl_role") or None


_PLAIN_ROLE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")


def _role_at_connect(super_role: str | None) -> str | None:
    """The super role to give in the connection options, or None.

    `-c role=X` makes X the connection-time role. The session starts as X, and
    RESET ROLE returns to X, not to the ddl login. Membership is checked the
    same way as for SET ROLE: the login needs SET on X, which it has
    (docs/OPERATIONS.md, "Super-admin elevation"). Verified on Huawei and AWS
    targets on 2026-12-08.

    Only a plain name goes into the options string: the string has its own
    quoting rules. Any other name returns None, and the executor uses SET ROLE
    as before."""
    if super_role and _PLAIN_ROLE_NAME.match(super_role):
        return super_role
    return None


def _tab_session_for(request: dict, target, unrestricted: bool,
                    run_on) -> tuple[tuple | None, str | None, str | None]:
    """The tab session of this run: (key, connection role, why not).

    A key only when the run can use the session of its editor tab
    (tab_session.py): a super-admin, a PostgreSQL target with a super role,
    not a chosen replica, and the limits allow it. Otherwise the key is None
    and the third value says why, or is None when the request had no tab."""
    key = tab_session.key_of(request)
    if key is None:
        return None, None, None
    if not unrestricted or target.engine != tab_session.ENGINE:
        # Super-admin standing is read again for every run. A requester who
        # lost it runs on their own tier login, and the session connection
        # (DDL login, super role) closes now, not when it is idle.
        tab_session.drop(key)
        return None, None, None
    if not tab_session.enabled():
        tab_session.drop(key)
        return None, None, tab_session.SKIP_OFF
    if run_on.kind == "replica":
        return None, None, tab_session.SKIP_REPLICA
    role = _super_role_for(request["requester_slack_id"], target.id, "ddl")
    if not role or not _role_at_connect(role):
        tab_session.drop(key)
        return None, None, tab_session.SKIP_NO_ROLE
    if not tab_session.held_here(key):
        reason = tab_session.cap_refusal(
            tab_session.open_count(request["requester_slack_id"]),
            tab_session.open_count())
        if reason is not None:
            return None, None, reason
    return key, role, None


_TIERS = {"ro": 0, "rw": 1, "ddl": 2}

_JR_NO_BASIS = (
    "Not run: nothing allows this request now. The server is not free for a Jr "
    "DBA, no emergency session and no power grant is open, and no super-admin "
    "approved the request. Submit it again. A super-admin then approves it.")


def _jr_refusal(request: dict, target, mode: str, facts: dict,
                standing: jr_dba.Standing) -> str | None:
    """Why a request of a Jr DBA does not run, or None when it may.

    Above RO there is no fallback to the run of a plain admin: with no basis
    the request does not run. A read needs no basis, because it is masked and
    its session is read-only."""
    if jr_dba.touches_login(request["query"], jr_dba.login_names(target.id)):
        return jr_dba.LOGIN_MESSAGE
    stored = facts.get("required_tier") or "ro"
    if _TIERS[mode] > _TIERS[stored]:
        return (f"Not run: this request needs {mode.upper()}, and it was stored "
                f"as {stored.upper()}. Submit it again.")
    if mode != "ro" and standing.basis is None:
        return _JR_NO_BASIS
    return None


def _jr_role_for(standing: jr_dba.Standing, target_id: int, mode: str) -> str | None:
    """`_super_role_for` for a request of a Jr DBA: the DDL tier only, and only
    on a standing that elevates."""
    if mode != "ddl" or not standing.elevate:
        return None
    row = db.fetch_one(
        "SELECT super_ddl_role FROM target_servers WHERE id = %s", (target_id,))
    return (row or {}).get("super_ddl_role") or None


def _jr_unmask_details(standing: jr_dba.Standing, facts: dict) -> dict:
    if standing.basis == "test":
        return {"reason": "a Jr DBA got unmasked data on a free server"}
    if standing.basis == "power":
        return {"reason": "a Jr DBA got unmasked data on a power grant"}
    return {"reason": "a super-admin approved unmasked data for this run",
            "approved_by": facts.get("unmask_approved_by")}


def _team_role_for(principal_id: str, target_id: int) -> str | None:
    """If the user is a non-admin team member with a `target_role` set on
    their grant for this target, return that role name. The executor will
    `SET LOCAL ROLE <role>` before running the query so Postgres enforces
    the team's permissions on the target. Returns None for admins (they run
    as the bot's login user) or when no role is configured."""
    if admins.is_admin(principal_id):
        return None
    # Follows `access_model_v2` like every other authorization read. Nothing
    # visible changes today — `target_role` and its successor `db_role` are
    # NULL on every row in both models, so both branches answer None — but
    # this is the one place a role configured AFTER the cutover would have
    # been silently ignored, and a query then runs as the bot's login user
    # instead of the role the grant named. Wrong in the permissive direction,
    # and invisible.
    if teams.use_v2():
        got = access.resolve_target(principal_id, target_id)
        return (got or {}).get("db_role")
    row = db.fetch_one(
        "SELECT g.target_role "
        "FROM team_target_grants g "
        "JOIN team_members tm ON tm.team_id = g.team_id "
        "WHERE tm.slack_user_id = %s "
        "  AND g.target_server_id = %s "
        "  AND g.target_role IS NOT NULL "
        "ORDER BY g.team_id LIMIT 1",
        (principal_id, target_id),
    )
    return row["target_role"] if row else None


def submit(request: dict, client: WebClient) -> None:
    """Schedule background execution of an approved request.

    Refuses to start NEW work while the process is draining. Drain was only
    checked on the submit path, so an approval (or a scheduler dispatch)
    landing during a restart still started a query the shutdown was about to
    interrupt — which then had to be reconciled as orphaned. Leaving the row in
    'approved' is the better outcome: boot recovery picks it up in the next
    process, so the work is delayed rather than half-run. In-flight executions
    are unaffected; shutdown() still waits for them."""
    from . import lifecycle
    if lifecycle.is_draining():
        log.info("draining — not starting request %s now; it stays 'approved' "
                 "and the next process start will run it", request.get("id"))
        return
    # A fleet run goes through its own runners. A run that stops at its first
    # failure runs one item at a time, in position order. A run that continues
    # runs at most `fleet_max_parallel()` items at a time, so it never takes the
    # whole pool. Every other request keeps the parallel pool path.
    info = bundle_run_info(request)
    if info and info.get("kind") == "fleet":
        stop = info.get("on_failure") == "stop"
        _start_fleet_runners(int(request["bundle_id"]), client, stop=stop,
                             workers=1 if stop else fleet_max_parallel())
        return
    # A ThreadPoolExecutor keeps an escaped exception inside the Future, and
    # nobody was reading the Future — so anything raised outside _run's own
    # handler vanished completely: no log line, and the row left in 'executing'
    # until the lease reconciler timed it out fifteen minutes later. That is the
    # difference between a two-minute diagnosis and an afternoon. Found the hard
    # way: an unwritable results directory produced exactly this silence.
    #
    # One person runs at most `exec_max_running_per_person` requests at the
    # same time in this process. More wait here, in order, and stay
    # 'approved' meanwhile. So one person with many requests cannot take every
    # worker. A restart drops the wait list, and boot recovery re-submits the
    # rows, because they are still 'approved'.
    person = request.get("requester_slack_id")
    with _person_lock:
        cap = _person_cap()
        if person and cap > 0 and _person_running.get(person, 0) >= cap:
            _person_waiting.setdefault(person, collections.deque()).append(
                (request, client))
            log.info("request %s waits: %s already runs %s request(s) "
                     "(exec_max_running_per_person %s)", request.get("id"),
                     person, _person_running[person], cap)
            return
        if person:
            _person_running[person] = _person_running.get(person, 0) + 1
    _start_job(request, client, person)


def _person_cap() -> int:
    """`exec_max_running_per_person`; 0 or less turns the cap off."""
    try:
        return cfg.get_int("exec_max_running_per_person", 2)
    except Exception:  # noqa: BLE001 — a config read never blocks a run
        return 2


def _start_job(request: dict, client: WebClient, person: str | None) -> None:
    """Hand one request to the pool. The caller has counted it for `person`."""
    try:
        future = _pool.submit(_run_counted, request, client, person)
    except Exception:
        _person_done(person)
        raise
    future.add_done_callback(
        lambda f, rid=request.get("id"): _log_escaped_exception(rid, f))


def _run_counted(request: dict, client: WebClient, person: str | None) -> None:
    try:
        _execute(request, client)
    finally:
        _person_done(person)


def _person_done(person: str | None) -> None:
    """Count one request of `person` out, and start the next one that waits."""
    if not person:
        return
    from . import lifecycle
    with _person_lock:
        left = _person_running.get(person, 0) - 1
        if left > 0:
            _person_running[person] = left
        else:
            _person_running.pop(person, None)
        waiting = _person_waiting.get(person)
        if not waiting or lifecycle.is_draining():
            return
        nxt, nxt_client = waiting.popleft()
        if not waiting:
            _person_waiting.pop(person, None)
        _person_running[person] = _person_running.get(person, 0) + 1
    try:
        _start_job(nxt, nxt_client, person)
    except Exception:
        log.exception("request %s: could not start after waiting; it stays "
                      "'approved' until the next process start", nxt.get("id"))


def _execute(request: dict, client: WebClient) -> None:
    """Run one request: in a worker process (exec_worker), or in this thread
    when the mode is `thread`."""
    from . import exec_worker
    if exec_worker.mode() == exec_worker.PROCESS:
        exec_worker.run(request, client)
    else:
        _run(request, client)


def waiting_count() -> int:
    """How many requests wait for the per-person cap in this process."""
    with _person_lock:
        return sum(len(q) for q in _person_waiting.values())


def bundle_run_info(request: dict | None) -> dict | None:
    """The bundle kind and failure rule of a request, or None for no bundle.

    One query. Returns {"kind": "batch" | "fleet", "on_failure": ...}."""
    bundle_id = (request or {}).get("bundle_id")
    if not bundle_id:
        return None
    row = db.fetch_one(
        "SELECT kind, on_failure FROM request_bundles WHERE id = %s",
        (bundle_id,))
    return dict(row) if row else None


def fleet_max_parallel() -> int:
    """How many items of one fleet run that continues may run at the same time.

    At least 1. At most one less than the pool, so one fleet run never takes
    every worker and other requests still start."""
    return min(_POOL_WORKERS - 1, max(1, cfg.get_int("fleet_max_parallel", 2)))


# Fleet runners alive in this process: how many run per bundle, and the item
# ids they took, so that two runners never take the same item. Guarded by the
# lock.
_fleet_runners: dict[int, int] = {}
_fleet_taken: dict[int, set[int]] = {}
_fleet_chains_lock = threading.Lock()


def _start_fleet_runners(bundle_id: int, client: WebClient, *, stop: bool,
                         workers: int) -> None:
    """Start runners for a fleet bundle until `workers` of them run. Each
    runner takes the next approved item by itself, so a call while enough
    runners run starts nothing."""
    with _fleet_chains_lock:
        alive = _fleet_runners.get(bundle_id, 0)
        new = max(0, workers - alive)
        if new == 0:
            log.info("fleet run %s: %s runner(s) already running", bundle_id, alive)
            return
        _fleet_runners[bundle_id] = alive + new
        _fleet_taken.setdefault(bundle_id, set())
    label = f"fleet {bundle_id}"

    def _log_exit(f) -> None:
        _log_escaped_exception(label, f)
    for i in range(new):
        try:
            future = _pool.submit(_run_fleet_chain, bundle_id, client, stop)
        except Exception:
            for _ in range(new - i):
                _fleet_runner_exit(bundle_id)
            raise
        future.add_done_callback(_log_exit)


def _fleet_runner_exit(bundle_id: int) -> None:
    """Count one runner of the bundle out. The caller holds no lock."""
    with _fleet_chains_lock:
        _fleet_runner_exit_locked(bundle_id)


def _fleet_runner_exit_locked(bundle_id: int) -> None:
    left = _fleet_runners.get(bundle_id, 0) - 1
    if left > 0:
        _fleet_runners[bundle_id] = left
    else:
        _fleet_runners.pop(bundle_id, None)
        _fleet_taken.pop(bundle_id, None)


def _take_next_fleet_item(bundle_id: int) -> dict | None:
    """The approved item with the lowest position that no runner took yet.
    With no such item the runner counts itself out in the same lock, so a
    submit that comes next sees the right count and starts a new runner."""
    with _fleet_chains_lock:
        taken = _fleet_taken.setdefault(bundle_id, set())
        row = db.fetch_one(
            "SELECT * FROM requests "
            " WHERE bundle_id = %s AND status = 'approved' "
            "   AND NOT (id = ANY(%s)) "
            " ORDER BY position LIMIT 1", (bundle_id, sorted(taken)))
        if row is None:
            _fleet_runner_exit_locked(bundle_id)
            return None
        taken.add(row["id"])
        return row


def _run_fleet_chain(bundle_id: int, client: WebClient, stop: bool = True) -> None:
    """Run approved items of a fleet bundle one after another, lowest position
    first. With `stop`, the first failed item cancels every item that has not
    started. Several runners of one bundle share the items."""
    from . import lifecycle
    try:
        while True:
            if lifecycle.is_draining():
                break
            row = _take_next_fleet_item(bundle_id)
            if row is None:
                return
            _execute(row, client)
            after = db.fetch_one(
                "SELECT status FROM requests WHERE id = %s", (row["id"],))
            status = (after or {}).get("status")
            if stop and status == "failed":
                _cancel_rest_of_fleet(client, bundle_id, row)
                break
            if stop and status == "approved":
                # The claim was not taken. A stop run must not skip an item.
                log.warning("fleet run %s: item %s did not start; chain stops",
                            bundle_id, row["id"])
                break
    except Exception:
        log.exception("fleet run %s: chain runner failed", bundle_id)
    _fleet_runner_exit(bundle_id)


#: The audit action of an item that a stop-at-first-failure fleet run did not
#: run. mapping.request_outcome reads it as the outcome `skipped`.
FLEET_SKIPPED_ACTION = "fleet_skipped"


def _cancel_rest_of_fleet(client: WebClient, bundle_id: int,
                          failed: dict) -> None:
    """Cancel every approved or pending item of the bundle, in one transaction,
    then refresh the admin cards and the bundle status.

    The audit action is `fleet_skipped`, not `cancelled`: `cancelled` reads as
    a withdrawal by the requester (mapping.request_outcome), and nobody
    withdrew these items."""
    from . import bundles
    alias_row = db.fetch_one(
        "SELECT alias FROM target_servers WHERE id = %s",
        (failed["target_server_id"],))
    alias = (alias_row or {}).get("alias") or f"request {failed['id']}"
    reason = (f"Not run: {alias} failed first. "
              f"The fleet run stops at the first failure.")
    with db.transaction() as cur:
        cur.execute(
            "UPDATE requests SET status = 'cancelled', decided_at = NOW(), "
            " completed_at = NOW(), decision_reason = %s, error_message = %s "
            " WHERE bundle_id = %s AND status IN ('approved', 'pending') "
            "RETURNING id",
            (reason, reason, bundle_id))
        for r in cur.fetchall():
            audit.log_in(cur, r["id"], None, None, FLEET_SKIPPED_ACTION,
                         {"by": "fleet_stop", "failed_request": failed["id"],
                          "reason": reason})
        bundles.recompute_status(cur, bundle_id)
    notifications.update_bundle_admin_dms(client, bundle_id)


def _log_escaped_exception(request_id, future) -> None:
    """Surface an exception that escaped the worker instead of losing it."""
    try:
        exc = future.exception()
    except Exception:            # cancelled — nothing to report
        return
    if exc is not None:
        log.error("request %s: execution worker raised an unhandled exception; "
                  "the row stays 'executing' until the lease reconciler clears "
                  "it", request_id, exc_info=exc)


_SENTINEL_PASSWORD = "PASSWORD_NOT_SET"


@dataclass
class _StmtResult:
    """Per-statement outcome captured during _run. `csv_path` is set only
    for statements that returned a result set AND wants_result was True.
    `rowcount` is rows affected (DML) or rows captured (SELECT)."""
    index: int               # 1-based main-statement index
    leading: str             # e.g. SELECT, UPDATE
    rowcount: int = 0
    # What the server SAID while this statement ran (RAISE NOTICE and friends).
    # For a DDL script it is often the only output there is.
    notices: list = field(default_factory=list)
    # One line of the statement's own SQL, for labelling result N in the UI.
    # A migration is ALTER, ALTER, UPDATE, ALTER: the leading keyword alone
    # names four rows the same way, which is no better than four numbers.
    snippet: str = ""
    csv_path: Path | None = None
    plan_text: str | None = None    # set for a lone EXPLAIN → inline code block
    truncated_rows: bool = False
    truncated_size: bool = False
    has_result_set: bool = False
    pii_masked: set | None = None   # detector names that fired (email/phone/...)
    pii_exempt: bool = False        # masking skipped via pii_masking_exemptions
    col_types: dict | None = None   # column name -> SQL type, from the driver
    # 0 is the statement's own result. 1, 2, ... number the result sets that
    # came after it from the same statement (SQL Server: a trigger, for
    # instance; see _more_mssql_results). Such a set is a table of its own.
    set_no: int = 0


def _resolve_unknown_oids(cur, oids: set) -> dict:
    """{oid: SQL type name} for types psycopg could not name itself.

    psycopg's `type_display` falls back to the bare OID for any type it has no
    adapter for — user-defined ones: enums, domains, composites. Measured, not
    guessed: the control DB's own `requests.status` is an enum and came back as
    the string "42887", which in a tooltip is worse than showing nothing.

    `format_type` is the server's own canonical spelling and handles arrays and
    modifiers, so it is a better answer than `typname`. Only the unknown OIDs are
    looked up, so the common all-builtin result costs no extra query at all.

    Row-factory agnostic on purpose. The target connection yields tuples while
    the control-plane pool is configured with `dict_row`, so indexing by position
    works in production and raises KeyError under a dict cursor — and it failed
    SILENTLY: the lookup returned {} and the column just lost its type, which
    looks exactly like the bug this whole change is fixing. Read by name when the
    row supports it, by position otherwise.
    """
    if not oids:
        return {}
    try:
        cur.execute("SELECT oid, format_type(oid, NULL) AS fmt FROM pg_type "
                    "WHERE oid = ANY(%s)", (list(oids),))
        out = {}
        for r in cur.fetchall():
            try:
                oid, fmt = r["oid"], r["fmt"]
            except (TypeError, KeyError, IndexError):
                oid, fmt = r[0], r[1]
            if fmt:
                out[str(oid)] = fmt
        return out
    except Exception:
        # A failed lookup just means those columns keep their numeric label,
        # which the caller then drops. Never fatal.
        log.debug("pg_type lookup for unknown column types failed", exc_info=True)
        return {}


def _apply_resolved_types(types: dict | None, unknown: set, cur) -> dict | None:
    """Replace numeric OID labels in `types` with real type names.

    Split out from `_column_types` — and called at a different TIME — because of
    a production wedge. The lookup is a second query on the SAME connection that
    is streaming the result, and it used to run while that stream was still open:

        res.col_types = _column_types(cur.description, cur)   # portal OPEN
        ...
        _stream_to_csv(..., rows, max_rows, ...)              # may break early

    A stream broken at the row cap leaves the original portal open, so the OID
    lookup queued behind the rest of that result and never returned. No error, no
    timeout: the single `sql-exec` worker blocked forever, every later request sat
    in `approved`, and the UI showed them as running. The row itself was force
    -failed by the runaway watchdog, so the database looked clean while the
    process stayed wedged — the outage lasted until a restart.

    It only bit when BOTH held, which is why it looked intermittent: the result
    had to be truncated (portal left open) AND contain a user-defined type (enum,
    domain, composite) for the lookup to happen at all.

    So the caller must close the portal first. This function is the second half,
    and it is best-effort by construction: an unresolvable label is dropped so the
    grid falls back to the schema catalog rather than rendering an OID.
    """
    if not types:
        return types or None
    if unknown:
        resolved = _resolve_unknown_oids(cur, unknown) if cur is not None else {}
        for name, label in list(types.items()):
            if label.isdigit():
                real = resolved.get(label)
                if real:
                    types[name] = real
                else:
                    del types[name]
    return types or None


def _column_types(description) -> tuple[dict, set]:
    """{column name: SQL type} from the driver's own cursor description.

    The authoritative answer, and the reason this exists at all. The web grid's
    header tooltip used to guess: it built a column-NAME -> type map from the
    hourly schema snapshot and dropped any name that appeared in two tables with
    different types. `id`, `user_id` and `created_at` live in dozens of tables,
    so they were always dropped — the tooltip fell back to the bare name for
    exactly the columns people hover most, which made the feature useless for
    the case it was built for.

    Asking the driver fixes that and more: it is correct for aliases,
    expressions, aggregates and joins, which no catalog lookup can resolve
    (`count(*)` is `int8`, `upper(x)` is `text`), and it needs no schema
    snapshot, so it works on a target that has never been catalogued.

    Nullability is deliberately NOT taken from here. psycopg reports
    `null_ok=None` for every column (measured, not assumed) and pyodbc's flag
    describes the expression rather than the underlying column, so `not null`
    keeps coming from the catalog, which does know.

    Returns (types, unknown_oids) and issues NO query of its own — types whose
    name psycopg could not give are left as their numeric OID for
    `_apply_resolved_types` to fix later, once the caller has closed the result
    portal. See that function for why the two halves must not run together.

    Never raises: a tooltip must never be the reason a delivered result fails.
    """
    try:
        out: dict[str, str] = {}
        unknown: set = set()          # OIDs psycopg named only by number
        for d in description:
            name = d[0]
            if not name or name in out:
                # A duplicate name is ambiguous by construction here (the CSV
                # header dedups them separately), so keep the first and move on.
                continue
            label = None
            # psycopg3 exposes exactly what is wanted, including modifiers and
            # array-ness: varchar(20), numeric(10,2), int4[].
            disp = getattr(d, "type_display", None)
            if isinstance(disp, str) and disp:
                label = disp
                if disp.isdigit():
                    # psycopg has no adapter for this type, so type_display is
                    # the raw OID — a user-defined enum, domain or composite.
                    # Resolve it below; a number in a tooltip is worse than
                    # nothing.
                    unknown.add(int(disp))
            else:
                # pyodbc: description[i][1] is a Python type object. Coarser
                # than a SQL type name, but it is what the driver knows, and a
                # size is available for the char/binary types where it matters.
                t = d[1] if len(d) > 1 else None
                base = getattr(t, "__name__", None) or (str(t) if t else None)
                if base:
                    size = d[3] if len(d) > 3 else None
                    label = (f"{base}({size})"
                             if base == "str" and isinstance(size, int) and size > 0
                             else base)
            if label:
                out[name] = label
        return out, unknown
    except Exception:
        log.debug("column type extraction failed", exc_info=True)
        return {}, set()


# Commands Postgres refuses to run inside a transaction block. When one
# of these is the ONLY statement we run it in autocommit mode (no txn).
# A super-admin's script that holds one runs in autocommit, one statement at
# a time. Anyone else's multi-statement request goes to manual DBA execution.
# The pattern lives in query_safety, which asks the super-admin first.
_TXN_INCOMPATIBLE_RE = query_safety.TXN_INCOMPATIBLE_RE


def _is_txn_incompatible(sql: str) -> bool:
    # Scanned over code only. Matching the raw text meant a comment that
    # MENTIONS one of these words escalated a read-only request to manual DBA
    # execution — request 4483 was refused because a note read
    # "CONCURRENTLY'siz unique index", i.e. explicitly without it.
    return query_safety.is_txn_incompatible(sql)


def _txn_mode(main_stmts: list, prelude_stmts: list, unrestricted: bool,
              wrapped: bool = False, segmented: bool = False) -> str:
    """How a PostgreSQL request runs.

    * `autocommit`: one statement and no SET prelude. CREATE INDEX
      CONCURRENTLY and VACUUM can run, and a failure leaves nothing to roll
      back.
    * `transaction`: everything else, for atomicity.
    * `script`: a super-admin's request that holds a statement PostgreSQL
      refuses in a transaction block. It runs in autocommit, one statement at
      a time, as in a desktop client (operator, 2026-12-19). query_safety
      asked them first.
    * `escalate`: the same request from anyone else. It goes to manual DBA
      execution.

    `wrapped`: a super-admin's script in BEGIN ... COMMIT or BEGIN ...
    ROLLBACK. It always runs in a transaction, also with one statement, so
    that a ROLLBACK at the end can undo it.

    `segmented`: a super-admin's script with BEGIN, COMMIT or ROLLBACK in the
    middle (report.txn_segments). It runs as `segments`: autocommit, and the
    script's own BEGIN ... COMMIT blocks are sent to the server as written.
    """
    if segmented:
        return "segments"
    if wrapped:
        return "transaction"
    if len(main_stmts) == 1 and not prelude_stmts:
        return "autocommit"
    if not any(_is_txn_incompatible(s.rewritten) for s in main_stmts):
        return "transaction"
    return "script" if unrestricted else "escalate"


def _session_set(stmt: str) -> str:
    """`SET LOCAL x` as `SET x`. In autocommit SET LOCAL does nothing, and the
    connection closes when the request ends, so a session SET is as short."""
    return re.sub(r"^\s*SET\s+LOCAL\s+", "SET ", stmt, count=1, flags=re.IGNORECASE)


class _Segments:
    """The BEGIN / COMMIT / ROLLBACK statements of a super-admin's script
    (SafetyReport.txn_segments), sent in their place on an autocommit
    connection. Counts the main statements whose work is committed."""

    def __init__(self, controls: list, total: int) -> None:
        self._todo = list(controls)
        self.total = total
        self.committed = 0
        self.in_block = False
        self._block = 0

    def run_until(self, cur, position: int, audit_tag: str) -> None:
        """Send every control statement placed at or before `position`."""
        while self._todo and self._todo[0][0] <= position:
            _, text = self._todo.pop(0)
            kind = query_safety.pg_txn_control_kind(
                " ".join(query_safety.code_text(text).split()))
            cur.execute(audit_tag + text)
            if kind == "begin":
                self.in_block, self._block = True, 0
            elif kind == "commit":
                self.committed += self._block
                self.in_block, self._block = False, 0
            else:
                self.in_block, self._block = False, 0

    def ran_one(self) -> None:
        """One main statement ended without an error."""
        if self.in_block:
            self._block += 1
        else:
            self.committed += 1


def _script_note(request: dict) -> str:
    """What a failed autocommit script already committed, or ''.

    `_script_progress` is (statements done, statements in the script). The
    executor sets it only for a super-admin's autocommit script."""
    done, total = request.get("_script_progress") or (0, 0)
    failed_at = request.get("_script_failed_at")
    if failed_at is not None:
        # A script with its own BEGIN ... COMMIT blocks: the committed
        # statements are not always the first ones.
        lost = (" The open transaction rolled back."
                if request.get("_script_in_block") else "")
        return (f"{done} of {total} statements stay committed. Statement "
                f"{failed_at} failed.{lost} ")
    if not done:
        return ""
    ran = "Statement 1" if done == 1 else f"Statements 1-{done}"
    verb = "stays" if done == 1 else "stay"
    return (f"{ran} of {total} ran and {verb} committed: this script ran in "
            f"autocommit. Statement {done + 1} failed. ")


# Transient Slack errors on the file-upload flow. These come back as
# HTTP 200 with ok:false (an app-level error), so slack_sdk's built-in
# retry handlers — which only cover transport/rate-limit — never retry
# them. `file_update_failed` on files.completeUploadExternal is the one we
# see intermittently (a few times a month); without a retry it throws away
# the result of an already-run query. Keep the set tight to genuinely
# transient errors so we don't mask real problems (e.g. not_in_channel).
_TRANSIENT_UPLOAD_ERRORS = frozenset({
    "file_update_failed", "service_unavailable", "internal_error",
    "fatal_error", "timeout_error",
})
_UPLOAD_BACKOFF_SEC = (0.5, 1.5)   # waits before attempts 2 and 3 (3 total)


def _upload_with_retry(client: WebClient, **kwargs):
    """`client.files_upload_v2` with a short retry on transient Slack upload
    errors. Re-raises immediately on a non-transient error and after the
    final attempt. Safe to sleep here — the executor runs off the Bolt ack
    path, in a worker thread."""
    if not cfg.ENV.slack_enabled:
        return {}  # vanilla profile: no Slack upload
    if kwargs.get("initial_comment"):
        # The comment quotes the request, and a quoted role script carries its
        # password (notifications._mask_secrets does the same for messages).
        kwargs["initial_comment"] = query_safety.mask_password_literals(
            kwargs["initial_comment"])
    attempts = len(_UPLOAD_BACKOFF_SEC) + 1
    for attempt in range(1, attempts + 1):
        try:
            return client.files_upload_v2(**kwargs)
        except SlackApiError as e:
            err = e.response.get("error") if e.response is not None else None
            if err not in _TRANSIENT_UPLOAD_ERRORS or attempt == attempts:
                raise
            wait = _UPLOAD_BACKOFF_SEC[attempt - 1]
            log.warning(
                "Slack upload attempt %d/%d hit transient error %r; "
                "retrying in %.1fs", attempt, attempts, err, wait)
            time.sleep(wait)


def _deliver_result_to_requester(request: dict) -> bool:
    """Whether to deliver the finished result to the requester in Slack.

    A request is answered on the channel it came from: web-origin requests
    read their result in the web UI, so by default the CSV/summary is NOT
    also DM'd to the requester in Slack. The requester can choose Slack too
    for one request (`requests.result_to_slack`). `bot_config
    web_result_to_slack` is the global default: on delivers every
    non-Slack result to both. Slack-origin requests always deliver — Slack is
    their channel. Admin-facing messages (approval-card updates) are
    unaffected by this gate."""
    if not cfg.ENV.slack_enabled:
        return False  # vanilla profile: results are read in the web UI
    if request.get("_web_only"):
        return False  # unmasked data that a super-admin allowed: the web page only
    if local_users.is_local_identity(request.get("requester_slack_id") or ""):
        return False  # a local account has no Slack DM
    if not origins.is_slack(request.get("origin")):
        # Any non-Slack surface reads its result there, unless the requester
        # chose Slack for this request or the global default is on.
        if request.get("result_to_slack"):
            return True
        return cfg.get_bool("web_result_to_slack", False)
    return True


def _fall_back_to_primary(request: dict, route, error: BaseException,
                          csv_paths: list) -> None:
    """The replica failed the query for a reason of its own. Forget what that
    attempt wrote, record it, and return the route for the second attempt: none,
    which is the primary."""
    log.warning("request %s: replica %s failed (%s); running it on the primary",
                request["id"], route.alias, type(error).__name__)
    replicas.mark_unhealthy(route.target_id,
                            f"failed a query ({type(error).__name__})")
    for path in csv_paths:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
    csv_paths.clear()
    with db.transaction() as cur:
        cur.execute("UPDATE requests SET executed_target_id = NULL, backend_pid = NULL "
                    " WHERE id = %s", (request["id"],))
        audit.log_in(cur, request["id"], None, None, "replica_fallback",
                     {"replica": route.alias,
                      "error": errors.scrub(f"{type(error).__name__}: {error}",
                                            query=request.get("query"))})
    return None


def search_path_for(mode: str, default_schema: str | None = None) -> str:
    """The search_path a PostgreSQL request runs with.

    See the comment where _run sets it for the order. A default schema goes
    after pg_catalog for ro/rw (built-ins still win, CVE-2018-1058), and
    first for ddl, because an unqualified CREATE lands in the first schema.

    The ddl path does not name pg_catalog. PostgreSQL then searches pg_catalog
    before the path, so a built-in still wins, and CREATE still lands in the
    first schema of the path. With `public, pg_catalog` a function in public
    with the name and arguments of a built-in ran in place of the built-in.
    Do not add pg_temp: at the end of the path it would put a table in public
    before a temporary table with the same name."""
    if not default_schema:
        path = ("public" if mode == "ddl"
                else "pg_catalog, public")
        return path
    if not query_safety.valid_default_schema(default_schema):
        raise ValueError("default schema is not one plain schema name")
    quoted = query_safety.quote_schema(default_schema)
    if mode == "ddl":
        return f"{quoted}, public"
    return f"pg_catalog, {quoted}, public"


def _fail_on_chosen_replica(client: WebClient, request: dict, route,
                            error: Exception, csv_paths: list) -> None:
    """A replica a super-admin chose failed the query for a reason of its own.
    Unlike `_fall_back_to_primary` there is no second attempt: the request fails
    with the replica's name and what it said."""
    log.warning("request %s: chosen replica %s failed (%s); not running it on "
                "the primary", request["id"], route.alias, type(error).__name__)
    replicas.mark_unhealthy(route.target_id,
                            f"failed a query ({type(error).__name__})")
    for path in csv_paths:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
    csv_paths.clear()
    said = errors.scrub(error, query=request.get("query"))
    _fail(client, request,
          f"The chosen read replica `{route.alias}` failed this query: "
          f"{said}. QueryHub did not run it on the primary "
          f"instead. To run it there, submit it again with Auto or Primary.")


def _forced_record(run_on, target, route) -> dict | None:
    """The `execution_run_on_forced` audit details for a choice that is honoured:
    what was asked for, where it runs, and how far behind the replica was.
    None for an automatic run."""
    if run_on.kind == "auto":
        return None
    return {"requested": replicas.run_on_value(run_on),
            "ran_on": "replica" if route is not None else "primary",
            "target_id": route.target_id if route is not None else target.id,
            "target": route.alias if route is not None else target.alias,
            "lag_s": route.lag_s if route is not None else None}


def _run(request: dict, client: WebClient) -> None:
    request_id = request["id"]
    csv_paths_to_cleanup: list[Path] = []
    # Assigned BEFORE the try, not inside it. The except handler below reads it
    # to decide whether a mutation already committed, so anything raising before
    # its old assignment point crashed the ERROR HANDLER with an
    # UnboundLocalError — the one place that must not fail. Surfaced by adding a
    # new early return above it; the hazard was already there.
    committed = {"mutation": False}
    # Assigned before the try for the same reason: the InsufficientPrivilege
    # handler reads it.
    assume_role: str | None = None
    try:
        # The row stores the statement with its passwords masked; the one to
        # send comes from the encrypted copy, and lives in this dict only.
        try:
            request = {**request, "query": query_secrets.statement_to_run(request)}
        except query_secrets.SecretGone:
            _fail(client, request,
                  "This statement sets a password, and QueryHub no longer has "
                  "that password. QueryHub keeps a password only until the "
                  "request can no longer run. Submit it again with the password.")
            return
        target = targets.get(request["target_server_id"])
        if target is None:
            _fail(client, request,
                  "QueryHub could not find the target server at execution time.")
            return

        # A DISABLED target must not be reached, at execution time and not just
        # at submit time. `enabled` gated the pickers and the connection list, so
        # nothing new could be submitted — but a request already approved, queued
        # or scheduled ran anyway, because targets.get() returns the row
        # regardless. Disabling is what an operator does when a host is being
        # migrated, decommissioned or is in an incident, and it has to mean "no
        # more queries", not "no more submissions".
        #
        # Checked here rather than in targets.get(): the browse and admin paths
        # legitimately need to SEE a disabled target, and hiding it from them
        # would be a different bug.
        if not target.enabled:
            _fail(client, request,
                  f"Not run: target `{target.alias}` was disabled before this "
                  f"request ran. Ask an admin why the target is disabled, then "
                  f"submit the request again.")
            return

        # Fail closed for a known-but-unwired engine. A target tagged with an
        # engine the bot can't execute yet (e.g. mssql before its driver +
        # execution path are validated against a real host) must NOT run
        # through the Postgres path — that would point psycopg at a non-PG
        # server and skip the engine's own safety dialect.
        if not engines.is_executable(target.engine):
            _fail(client, request,
                  f"Target `{target.alias}` runs on the `{target.engine}` "
                  f"engine. QueryHub cannot run queries on this engine yet.")
            return

        # Re-analyze the query NOW (instead of trusting the modal classification)
        # so we always pick the right credential tier even if the query was
        # edited via the Request-changes flow.
        #
        # `unrestricted` is RE-DERIVED from the requester's CURRENT super-admin
        # standing, never read off the request row. Two reasons, both load-bearing:
        #
        #   * authorization — a queued statement must not keep unrestricted
        #     standing after the super-admin row is gone, exactly as the tier
        #     re-check below refuses a grant that was revoked after approval.
        #   * correctness — without it, a super-admin's CONFIRMED WHERE-less
        #     UPDATE gets classified restricted here and dies at execution, after
        #     they already answered for it. The submit-time question would have
        #     meant nothing.
        unrestricted = admins.is_super_admin(request["requester_slack_id"])
        # A Jr DBA is not `unrestricted`. The level has its own analysis, and
        # `jr_dba.at_run` below says what the request may do (jr_dba.py).
        jr = not unrestricted and jr_dba.is_jr(request["requester_slack_id"])
        jr_wide = False
        if jr:
            report, jr_wide = jr_dba.analyze(
                request["query"], engine=target.engine, free=jr_dba.is_free(target))
        else:
            report = query_safety.analyze(
                request["query"], engine=target.engine, unrestricted=unrestricted,
                session=bool(request.get("session_key")))
        if report.blocked:
            _fail(client, request, " ".join(report.blockers))
            return
        mode = report.main_tier
        # Set true once a committing mutation has run in autocommit mode: a
        # later delivery/finalize error must then NOT report the request as
        # failed, because the change is already applied. Defined here
        # so it is always in scope for the exception handlers below.

        # Re-authorize at execution time. The grant that justified this request
        # at submit can be revoked or downgraded before it actually runs —
        # scheduled, bundled, and queued requests can execute long after
        # approval. Resolve the requester's CURRENT tier for this database and
        # fail closed if it no longer covers the query. Admins / bypass keep
        # their ddl-everywhere standing, matching submit-time authorization.
        requester = request["requester_slack_id"]
        # Offboarding must actually stop work. Disabling the `requesters` row is
        # the documented leaver step, but it only gated /sql ENTRY: a request
        # already approved — especially one scheduled for next week — still ran
        # after the person left, because their grant row was untouched and the
        # tier check below passes. Re-check the whitelist here too, the same
        # gate the submit path applies (admins pass implicitly, as they do
        # there).
        if not (admins.is_admin(requester) or requesters.is_allowed(requester)):
            _fail(
                client, request,
                "Not run: the requester's QueryHub access was withdrawn.")
            return
        # A fleet run is an admin-only tool. The requester must still be an
        # admin when the item runs, not only when it was submitted.
        run_info = bundle_run_info(request)
        if (run_info and run_info.get("kind") == "fleet"
                and not admins.is_admin(requester)):
            _fail(
                client, request,
                "Not run: the requester is no longer an admin. "
                "A fleet run needs an admin.")
            return
        current_mode = teams.effective_mode_for_database(
            requester, target.id, request["database_name"])
        if current_mode is None or _TIERS[mode] > _TIERS[current_mode]:
            _fail(
                client, request,
                "Not run: your access to this database changed after approval. "
                "If you still need this query, submit it again.")
            return

        # Why a request of a Jr DBA may run, asked now. The row says only
        # `approved`, and a wait list, a schedule or a restart can start it
        # long after the flag, the approver or the emergency is gone.
        standing = jr_dba.NONE
        facts: dict = {}
        emergency_id: int | None = None
        jr_power = False
        if jr:
            facts = jr_dba.run_facts(request_id)
            standing = jr_dba.at_run(facts, target)
            refusal = _jr_refusal(request, target, mode, facts, standing)
            if refusal is not None:
                _fail(client, request, refusal)
                return
            if standing.basis == "emergency":
                emergency_id = facts["emergency_id"]
            # A masked read runs for every Jr DBA, so the grant adds nothing
            # to it: no hold and no notice.
            jr_power = standing.basis == "power" and (
                mode != "ro" or standing.unmask)
        elif not unrestricted and (request.get("jr_basis")
                                   or request.get("emergency_id")):
            # Approved on a level that the person does not hold any more.
            _fail(client, request, _JR_NO_BASIS)
            return

        # Masking: the request row records what was ASKED for; whether it is
        # allowed is decided here, now. `requests.unmasked` is intent — a request
        # submitted by a super-admin who has since lost that standing runs MASKED,
        # like every other authority question on this path.
        #
        # Decided once per request rather than per statement, so a multi-statement
        # submission cannot come back half masked, and so the audit row is written
        # once. Written BEFORE the query runs: "everything is logged" has to
        # include the case where the run then fails.
        #
        # For a Jr DBA the answer is `standing.unmask`: a free server, or a
        # super-admin who chose "approve unmasked". A plain approval masks.
        # For an admin with a DDL ceiling only that second choice counts
        # (capped_admin.may_unmask).
        if (not jr and not unrestricted and request.get("unmasked")
                and capped_admin.is_capped(requester)):
            facts = jr_dba.run_facts(request_id)
        unmask = (standing.unmask if jr else
                  bool(request.get("unmasked"))
                  and (admins.is_super_admin(requester)
                       or capped_admin.may_unmask(facts)))
        request["_web_only"] = bool(unmask and not unrestricted)
        if unmask:
            audit.log(request["id"], requester, request.get("requester_name"),
                      "result_unmasked",
                      {"target": target.alias, "database": request["database_name"],
                       "tier": mode,
                       **(_jr_unmask_details(standing, facts) if not unrestricted else
                          {"reason": "a super-admin got unmasked data"})})

        # Where it runs, the same way: `requests.run_on` is INTENT. A
        # super-admin may send one request to the primary or to one named
        # replica; whether that choice still stands is decided here, now. A
        # requester who has lost the standing runs as if they had not chosen --
        # the automatic rules decide -- and the dropped choice is recorded on
        # the execution_started row below.
        run_on = replicas.parse_run_on(request.get("run_on"))
        run_on_ignored = None
        if run_on.kind != "auto" and not admins.is_super_admin(requester):
            run_on_ignored = request.get("run_on")
            log.warning("request %s asked to run on %s, but the requester is no "
                        "longer a super-admin; running it as auto",
                        request_id, run_on_ignored)
            run_on = replicas.AUTO

        # The session of the editor tab, when this run can use it. It uses
        # the DDL login and the super role for every tier, so that a temp
        # table of a DDL run is there for a read-only run (tab_session.py).
        session_key, session_role, session_skip = _tab_session_for(
            request, target, unrestricted, run_on)
        if session_skip is not None:
            request["_tab_session"] = {"state": "skipped", "reason": session_skip}

        # An engine whose identity is an assumed role has no credential to
        # resolve, and "no credential" must not read as "not provisioned yet"
        # — which is what the two refusals below would tell the user.
        db_user, password = "", ""
        if engines.spec(target.engine).requires_credentials:
            try:
                db_user, password = targets.get_credentials(
                    target.id, "ddl" if session_key is not None else mode)
            except LookupError:
                _fail(
                    client, request,
                    f"Target `{target.alias}` is not ready for {mode.upper()} "
                    f"queries. Its {mode.upper()} credentials are not "
                    f"configured in QueryHub. Contact the DBA team.",
                )
                return
            if password == _SENTINEL_PASSWORD:
                _fail(
                    client, request,
                    f"Target `{target.alias}` is not ready yet. "
                    f"Contact the DBA team.",
                )
                return

        # A read-only request may run on a healthy read replica of its target
        # (replicas.py). Decided before the claim, so the claim records where it
        # runs -- which the cancel path needs, a backend pid being meaningless
        # on the wrong server.
        #
        # A super-admin's choice replaces that decision. `primary` never
        # consults a replica. A chosen replica skips the automatic rules, and
        # when it cannot run the query the request FAILS here: running it on
        # the primary instead would hand back the answer they chose not to get.
        # A tab session runs on the primary: its temp tables live there.
        if run_on.kind == "primary" or session_key is not None:
            replica = replicas.Decision()
        elif run_on.kind == "replica":
            replica = replicas.chosen(target, run_on.replica_id, mode,
                                      db_user, password)
            if replica.refused:
                _fail(client, request,
                      f"Not run: the chosen read replica cannot run this query, "
                      f"because {replica.refused}. QueryHub did not run it on "
                      f"the primary instead. To run it there, submit it again "
                      f"with Auto or Primary.")
                return
        else:
            replica = replicas.choose(target, request, mode, db_user, password)
        # The audit record of a choice that is honoured -- also what `ranOn`
        # reads on the web. None for an automatic run.
        forced = _forced_record(run_on, target, replica.route)

        timeout_sec = cfg.get_int("query_timeout_sec", 300)
        # Per-user caps: a time-bounded row-limit override raises these
        # above the global default for specific users (row_limits); an
        # absent/expired override falls back to the global caps.
        max_rows, max_csv_bytes = row_limits.effective_caps(
            request["requester_slack_id"])

        # Atomically claim the request before executing. This
        # 'approved' -> 'executing' transition is the SINGLE exclusive gate on
        # execution: exactly one caller can win it, so a request handed to the
        # pool twice runs once.
        #
        # It previously also accepted status='executing', which broke
        # exclusivity: a request sitting 'approved' in one process's worker
        # queue could be picked up by another process's boot recovery, and the
        # second _run would happily re-claim the row the first had already
        # flipped to 'executing' — running an RW/DDL statement twice. The
        # scheduler no longer pre-flips to 'executing' either (it moves due
        # rows to 'approved'), so this is the only writer of that state.
        #
        # One variable, two sources that cannot both apply: `_team_role_for`
        # returns None for admins by construction, so a super-admin only ever
        # gets the elevation role and a team member only ever gets theirs.
        #
        # Resolved HERE, before the claim, so it can go into the
        # execution_started audit row. It used to be computed further down,
        # next to where it is applied, and the trail then recorded the login
        # (`queryhub_ddl`) while the statement actually ran as something
        # else entirely. For a path whose entire justification is that the
        # powerful thing is the LOGGED thing, the one fact worth logging was
        # the one missing.
        jr_role = _jr_role_for(standing, target.id, mode)
        request["_jr_elevated"] = bool(jr_role)
        super_role = (session_role if session_key is not None
                      else jr_role if jr
                      else _super_role_for(request["requester_slack_id"],
                                           target.id, mode))
        assume_role = (super_role
                       or _team_role_for(request["requester_slack_id"], target.id))

        # rowcount==0 means the claim was lost — the row was cancelled,
        # rejected, superseded, or already claimed. Abort silently: whoever
        # owns the new state owns the user-facing message.
        with db.transaction() as cur:
            # In the transaction of the claim, so a session cannot close
            # between the check and the run.
            if emergency_id is not None and emergency.hold(
                    cur, emergency_id, requester) is None:
                raise emergency.Over
            if jr_power and jr_dba.hold_power(cur, requester) is None:
                raise jr_dba.PowerOver
            cur.execute(
                "UPDATE requests SET status = 'executing', executed_at = NOW(), "
                " executed_tier = %s, executed_target_id = %s "
                "WHERE id = %s AND status = 'approved'",
                (mode, replica.route.target_id if replica.route else None,
                 request_id),
            )
            if cur.rowcount == 0:
                log.info("request %s is no longer runnable at claim time "
                         "(cancelled/superseded) — skipping execution", request_id)
                return
            audit.log_in(cur, request_id, None, None, "execution_started",
                         {"mode": mode, "user": db_user,
                          "n_statements": len(report.statements),
                          # Where it ran, when that was a replica, and why not
                          # when the target has one and it was passed over.
                          **({"replica": replica.route.alias,
                              "replica_lag_s": replica.route.lag_s}
                             if replica.route else {}),
                          **({"replica_skipped": replica.skipped}
                             if replica.skipped else {}),
                          # A choice the requester no longer had the standing
                          # to make, so the automatic rules decided instead.
                          **({"run_on_ignored": run_on_ignored}
                             if run_on_ignored else {}),
                          # What the session actually BECAME, and why. `user`
                          # above is only who it connected as; with an
                          # elevation in play that is no longer who ran the
                          # statement. Absent when nothing was assumed.
                          **({"assumed_role": assume_role,
                              "elevated": session_key is not None or bool(
                                  jr_role if jr else
                                  _super_role_for(request["requester_slack_id"],
                                                  target.id, mode))}
                             if assume_role else {}),
                          # Why a request of a Jr DBA ran.
                          **({"jr_basis": standing.basis} if standing.basis else {}),
                          **({"emergency_id": emergency_id}
                             if emergency_id is not None else {}),
                          # The run used the session of its editor tab: the
                          # DDL login and the super role, for any tier.
                          **({"tab_session": True}
                             if session_key is not None else {})})
            if jr_power:
                # The grant can be newer than the request. The sweep reads
                # this column to write the notice of the end.
                cur.execute("UPDATE requests SET jr_basis = 'power' WHERE id = %s",
                            (request_id,))
            if emergency_id is not None or jr_power:
                # No notice, no run: both are in this transaction. The sender
                # reads the SQL from the request row, where it is masked.
                emergency.note(cur, "run_started", requester,
                               session_id=emergency_id, request_id=request_id,
                               payload={"target": target.alias, "tier": mode,
                                        "database": request["database_name"],
                                        "statements": sum(
                                            1 for s in report.statements
                                            if s.kind != "set"),
                                        **({"basis": "power", "unmasked": unmask,
                                            "why": (request.get("justification")
                                                    or "")[:500]}
                                           if jr_power else {})})
            # A super-admin's choice of where it runs, in the same transaction
            # as the claim: written only when the choice was honoured, and
            # before the query runs, so a run that then fails is still on the
            # record -- the same rule `result_unmasked` follows.
            if forced is not None:
                audit.log_in(cur, request_id, requester,
                             request.get("requester_name"),
                             "execution_run_on_forced", forced)
        # The tier that the claim just stored. The dict was read before the
        # claim, so its copy of the column is old. The completion paths read
        # it to decide on a catalog refresh after DDL.
        request["executed_tier"] = mode

        # The session name of this request on the target: application_name on
        # PostgreSQL, program_name on SQL Server.
        app_name = _build_application_name(request)

        # SQL Server (MSSQL) uses a separate pyodbc flow — no search_path /
        # SET ROLE / SET LOCAL prelude / EXPLAIN plan / CONCURRENTLY rules.
        # It builds the same _StmtResult list and shares _finalize + the
        # completion path. Reached only for a WIRED mssql target (fail-closed
        # in engines.is_executable above). Postgres continues below unchanged.
        if target.engine == "athena":
            _run_athena(client, request, target, mode, report,
                        timeout_sec, max_rows, max_csv_bytes, unmask=unmask)
            return

        if target.engine == "mssql":
            # `primary` is honoured here too: a read skips the availability
            # group's readable secondary and goes to the listener.
            _run_mssql(client, request, target, mode, report,
                       db_user, password, timeout_sec, max_rows, max_csv_bytes,
                       unmask=unmask, force_primary=run_on.kind == "primary",
                       app_name=app_name,
                       is_cancelled=lambda: _cancel_requested(request_id),
                       # On SQL Server `super_ddl_role` names a disabled
                       # sysadmin login, and the session enters it with
                       # EXECUTE AS LOGIN. A team role is not applied here.
                       super_login=super_role)
            return

        if target.engine == "clickhouse":
            # A super-admin's DDL-tier run enters the role in `super_ddl_role`
            # with SET ROLE, as the PostgreSQL path does.
            _run_clickhouse(client, request, target, report, db_user, password,
                            timeout_sec, max_rows, max_csv_bytes, unmask=unmask,
                            role=super_role)
            return

        # The request id and the requester, in front of each statement this
        # request sends. Some audit logs keep the text and lose app_name.
        audit_tag = sql_audit_comment.for_request(request)

        # Tighter cap on idle-in-transaction so a stalled bot can't hold
        # locks past the query's own timeout window. statement_timeout
        # bounds active query time; idle_in_tx bounds the gap between
        # statements (e.g. CSV write). Slightly looser than statement
        # itself to give CSV streaming room.
        options = (
            f"-c statement_timeout={timeout_sec * 1000} "
            f"-c idle_in_transaction_session_timeout={(timeout_sec + 30) * 1000}"
        )
        # Defense in depth: an RO-tier query runs in a read-only
        # session, so even a VOLATILE / SECURITY DEFINER function it calls
        # can't write, and a mis-classification can't mutate data — the RO
        # db role is no longer the only barrier between a "read" and a write.
        # RW/DDL tiers must be able to write, so this is scoped to RO only.
        # A tab session sets read-only per run, before the transaction
        # starts (tab_session.Lease); its connection lives on between runs.
        if mode == "ro" and session_key is None:
            options += " -c default_transaction_read_only=on"
        # The super role is given when the connection opens, not with SET ROLE
        # after it. RESET ROLE returns to the connection-time role. With SET
        # ROLE, a script that enters an owner role and then runs RESET ROLE
        # dropped to the bare ddl login, and its next statement failed with
        # "permission denied" (request 20396). See _role_at_connect.
        connect_role = _role_at_connect(super_role)
        if connect_role:
            options += f" -c role={connect_role}"

        prelude_stmts = [s for s in report.statements if s.kind == "set"]
        main_stmts = [s for s in report.statements if s.kind != "set"]

        # Autocommit, a transaction, a super-admin's autocommit script, or
        # manual DBA execution: see _txn_mode.
        txn_mode = _txn_mode(main_stmts, prelude_stmts, unrestricted or jr_wide,
                             wrapped=bool(report.txn_wrapper),
                             segmented=bool(report.txn_segments))
        autocommit = txn_mode in ("autocommit", "script", "segments")
        script_autocommit = txn_mode in ("script", "segments")
        segmented = txn_mode == "segments"
        if txn_mode == "escalate":
            _escalate_to_dba(
                client, request,
                "This request has more than one statement, so QueryHub "
                "runs it in a transaction. One of the statements cannot "
                "run inside a transaction block, for example CREATE INDEX "
                "CONCURRENTLY or VACUUM. Submit that statement as its own "
                "request. Otherwise, the DBA team can run it outside "
                "QueryHub.",
            )
            return

        # Defense in depth: the submit path checked the default schema, but the
        # value goes into SET search_path, so check the stored value again.
        default_schema = request.get("default_schema")
        if default_schema is not None and not query_safety.valid_default_schema(default_schema):
            _fail(client, request,
                  "The default schema of this request is not one plain schema "
                  "name. QueryHub did not run it. Submit it again without the "
                  "default schema.")
            return

        # Twice at most: a replica that fails the query for a reason of its own
        # (unreachable, or it cancelled the statement to keep replaying) hands
        # it to the primary. A read has no side effects, so it can run again.
        route = replica.route
        while True:
            try:
                connect_kw: dict[str, Any] = dict(
                    host=route.host if route else target.host,
                    port=route.port if route else target.port,
                    dbname=request["database_name"],
                    user=db_user,
                    password=password,
                    connect_timeout=15,
                    application_name=app_name,
                    **cfg.target_ssl_kwargs(route.host if route else target.host),
                    autocommit=autocommit,
                    options=options,
                )
                lease: tab_session.Lease | None = None
                if session_key is not None:
                    lease = tab_session.Lease(
                        key=session_key, person=requester,
                        connect=functools.partial(psycopg.connect, **connect_kw),
                        autocommit=autocommit, read_only=(mode == "ro"),
                        app_name=app_name,
                        open_sql=[f"SET search_path = "
                                  f"{search_path_for('ddl')}"])
                with (lease if lease is not None
                      else psycopg.connect(**connect_kw)) as conn:
                    if lease is not None:
                        request["_tab_session"] = {
                            "state": "new" if lease.new else "reused"}
                    # `infinity` / `-infinity` timestamps come back as text instead of
                    # raising while the row is being read. pg_roles.rolvaliduntil is
                    # infinity for any role without VALID UNTIL, which made
                    # `SELECT * FROM pg_roles` fail with a message about the year 10000.
                    pg_types.register_infinity_safe_loaders(conn)
                    # Everything the server says while this connection runs. A DDL
                    # script's RAISE NOTICE lines are its only output, and they were
                    # being dropped: nine statements finished as "0 rows" and read as
                    # if nothing had happened.
                    notice_buf: list[dict] = []
                    notice_handler = _notice_collector(notice_buf)
                    conn.add_notice_handler(notice_handler)
                    if lease is not None:
                        lease.on_release(
                            lambda: conn.remove_notice_handler(notice_handler))
                    with conn.cursor() as cur:
                        # Pin search_path with pg_catalog FIRST so a same-named object in
                        # a writable schema (e.g. a malicious public.now()) can't shadow a
                        # built-in function/operator (CVE-2018-1058 class). `public` still
                        # follows, so unqualified user tables resolve.
                        #
                        # EXCEPT for DDL, where that order is not a hardening but a wall.
                        # An unqualified CREATE lands in the FIRST schema on the path, so
                        # with pg_catalog leading, `CREATE TABLE t (...)` fails with
                        # "permission denied for schema pg_catalog" — measured, not
                        # theorised. The comment here used to claim it "still lands in
                        # public (pg_catalog isn't writable)"; that is simply not how
                        # PostgreSQL picks the creation target. Nobody hit it because no
                        # DDL had ever run through this pipeline.
                        #
                        # So the ddl path does not name pg_catalog at all. The server
                        # then searches pg_catalog first by itself, and CREATE lands in
                        # the first schema of the path. See search_path_for.
                        #
                        # A tab session set its path when it opened, and a SET
                        # search_path of the person stays. A default schema
                        # of this run changes it for the session.
                        scope = "" if (autocommit or lease is not None) else "LOCAL "
                        if lease is None:
                            path = search_path_for(mode, request.get("default_schema"))
                            cur.execute(f"SET {scope}search_path = {path}")
                        elif request.get("default_schema"):
                            path = search_path_for("ddl", request.get("default_schema"))
                            cur.execute(f"SET search_path = {path}")

                        # Record which target backend is about to run this, so a user
                        # (or the runaway watchdog) can actually stop it. Without a pid
                        # there is nothing to aim at, and an operator had to hunt through
                        # pg_stat_activity by hand. Best-effort: losing the pid must
                        # never cost us the query.
                        try:
                            cur.execute("SELECT pg_backend_pid()")
                            _pid = cur.fetchone()[0]
                            with db.transaction() as _mcur:
                                _mcur.execute(
                                    "UPDATE requests SET backend_pid = %s WHERE id = %s",
                                    (_pid, request["id"]))
                        except Exception:
                            log.debug("could not record backend pid for request %s",
                                      request["id"], exc_info=True)
                        if assume_role and not connect_role:
                            set_role = pgsql.SQL(
                                "SET " + scope + "ROLE {}"
                            ).format(pgsql.Identifier(assume_role))
                            cur.execute(set_role)

                        t_start = time.monotonic()
                        _db_clock_start(request_id)

                        # Prelude SET LOCAL statements (auto-rewritten to LOCAL by
                        # query_safety). In autocommit only a super-admin's script
                        # has them, and they run as session SETs there.
                        # In a tab session they are session SETs too: they
                        # stay for the next run of the tab.
                        for s in prelude_stmts:
                            cur.execute(audit_tag + (
                                _session_set(s.rewritten)
                                if (autocommit or lease is not None)
                                else s.rewritten))

                        # An EXPLAIN plan is delivered inline as a code block rather
                        # than a file — but only for a lone EXPLAIN statement, and
                        # only while the (default-on) toggle allows it.
                        capture_plan = (
                            len(main_stmts) == 1
                            and cfg.get_setting("explain_inline_plan", "on") == "on"
                        )

                        # Run main statements, capture per-statement result.
                        stmt_results: list[_StmtResult] = []
                        notice_mark = 0
                        # The script's own BEGIN / COMMIT / ROLLBACK, each sent
                        # before the main statement at its position.
                        segs = _Segments(report.txn_segments, len(main_stmts))
                        for i, s in enumerate(main_stmts, start=1):
                            if segmented:
                                segs.run_until(cur, i - 1, audit_tag)
                                request["_script_progress"] = (segs.committed,
                                                               len(main_stmts))
                                request["_script_failed_at"] = i
                                request["_script_in_block"] = segs.in_block
                            elif script_autocommit:
                                # Read by _fail and _escalate_to_dba when
                                # statement i fails after the ones before it
                                # committed.
                                request["_script_progress"] = (i - 1, len(main_stmts))
                            res = _execute_main_statement(
                                cur, s, i, request_id,
                                request["wants_result"], max_rows, max_csv_bytes,
                                result_format=request.get("result_format") or "csv",
                                target_id=target.id,
                                database=request["database_name"],
                                engine=target.engine,
                                requester_id=request["requester_slack_id"],
                            unmasked=unmask,
                                capture_plan=capture_plan,
                                # In autocommit mode a mutating (RW/DDL) statement is
                                # durable the instant it returns — mark it so a later
                                # failure isn't reported as if nothing happened.
                                # A script's failure must stay a failure, so it
                                # sets the flag only after its last statement.
                                on_committed=(
                                    (lambda: committed.__setitem__("mutation", True))
                                    if (autocommit and not script_autocommit
                                        and mode in ("rw", "ddl")) else None
                                ),
                                # Wire-level multi-command refusal (Postgres path only;
                                # the pyodbc path has no equivalent knob).
                                force_extended=True,
                                audit_tag=audit_tag,
                            )
                            if res.csv_path is not None:
                                csv_paths_to_cleanup.append(res.csv_path)
                            # Whatever arrived since the previous statement belongs to
                            # this one. Sliced here rather than inside the executor
                            # helper because the buffer is the CONNECTION's, and the
                            # helper is engine-agnostic.
                            res.notices = notice_buf[notice_mark:]
                            notice_mark = len(notice_buf)
                            stmt_results.append(res)
                            segs.ran_one()

                        if segmented:
                            segs.run_until(cur, len(main_stmts), audit_tag)
                            for key in ("_script_failed_at", "_script_in_block"):
                                request.pop(key, None)
                        if not autocommit:
                            # A super-admin's BEGIN ... ROLLBACK script: a test
                            # run. Every change is undone here.
                            if report.txn_wrapper == "rollback":
                                conn.rollback()
                            else:
                                conn.commit()
                        if script_autocommit:
                            request.pop("_script_progress", None)
                            if mode in ("rw", "ddl"):
                                committed["mutation"] = True
                        elapsed = time.monotonic() - t_start
                        _db_clock_stop(request_id)
                break
            except psycopg.OperationalError as e:
                # Not retried when its owner asked to stop it meanwhile.
                if (route is None or not replicas.is_fallback_error(e)
                        or _cancel_requested(request["id"])):
                    raise
                if forced is not None:
                    # A replica somebody chose on purpose failed for a reason of
                    # its own. The request fails, naming it; the primary is
                    # never asked instead.
                    _fail_on_chosen_replica(client, request, route, e,
                                            csv_paths_to_cleanup)
                    return
                route = _fall_back_to_primary(request, route, e,
                                              csv_paths_to_cleanup)
        _finalize(client, request, stmt_results, csv_paths_to_cleanup,
                  max_csv_bytes=max_csv_bytes, target=target, elapsed=elapsed,
                  # The requester is told, in the result and the Messages tab,
                  # when the AUTOMATIC routing used a replica. A super-admin's
                  # choice gets no server line: the web client builds that
                  # sentence from `ranOn`, and a second copy would show twice.
                  replica=({"lag_s": route.lag_s}
                           if route is not None and forced is None else None),
                  # Both commit paths are done here: autocommit set the flag
                  # per statement, and the explicit commit ran above.
                  committed_mutation=bool(
                      committed["mutation"]
                      or (not autocommit and mode in ("rw", "ddl")
                          and report.txn_wrapper != "rollback")))

    except psycopg.errors.QueryCanceled as e:
        _db_clock_error(request_id, e)
        # A Stop (pg_cancel_backend) raises this too, and this thread sees it
        # before `cancellation.cancel` does. Without this check every Stop on
        # Postgres read as a statement timeout and had no `cancelled_running`
        # row (13 of 13 on the live fleet, 2026-07 to 2026-11).
        stopper = _cancel_stopper(request_id)
        if stopper is not None:
            for p in csv_paths_to_cleanup:
                try:
                    p.unlink(missing_ok=True)
                except OSError:
                    pass
            _fail_stopped(client, request, stopper)
            return
        # `statement_timeout` fired (or lock_timeout).
        # Surface the configured timeout in the DM so the user
        # immediately knows the bar that was hit, instead of a generic
        # "canceling statement" message.
        log.info("Request %s hit statement timeout (%ss)", request_id,
                 cfg.get_int("query_timeout_sec", 300))
        for p in csv_paths_to_cleanup:
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass
        timeout_sec = cfg.get_int("query_timeout_sec", 300)
        scrubbed = errors.scrub(e, query=request.get("query"))
        msg = (
            f"Query exceeded the {_fmt_duration(timeout_sec)} statement "
            f"timeout ({timeout_sec}s, `bot_config.query_timeout_sec`) "
            f"and was cancelled. Narrow the WHERE clause, add a LIMIT, or "
            f"ask the DBA team to raise the limit.\n"
            f"_Postgres said:_ {scrubbed}"
        )
        if admins.is_super_admin(request.get("requester_slack_id") or ""):
            from . import long_run
            msg += (f"\nAs a super-admin, you can give one request up to "
                    f"{_fmt_duration(long_run.max_sec())}. Put "
                    f"`SET statement_timeout = '30min';` before the statement.")
        _fail(client, request, msg)
        return

    except emergency.Over:
        _fail(client, request, emergency.ENDED)

    except jr_dba.PowerOver:
        _fail(client, request, jr_dba.POWER_ENDED)

    except psycopg.errors.InsufficientPrivilege as e:
        _db_clock_error(request_id, e)
        # DDL-tier requests can hit "permission denied" / "must be owner"
        # (SQLSTATE 42501) when our queryhub_ddl role lacks
        # ownership / superuser for the operation. Escalate to DBA
        # manual execution instead of marking the request failed —
        # admin runs the query out-of-band with elevated creds and
        # closes it via [Mark completed] / [Mark failed] buttons.
        log.info("Request %s needs DBA manual execution: %s", request_id, e)
        for p in csv_paths_to_cleanup:
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass
        if mode == "ddl":
            _escalate_to_dba(client, request,
                             _ddl_privilege_reason(e, request, assume_role))
        else:
            # Non-DDL perm errors are genuine failures (RO/RW shouldn't
            # hit owner-required ops). Surface as fail.
            _fail(client, request, errors.scrub(e, query=request.get("query")))
    except Exception as e:  # noqa: BLE001 — surface any exec error back to the user
        # Stops a running clock only. The code further down keeps the error
        # when it knows that the run itself failed (not the delivery after it).
        _db_clock_stop(request_id)
        log.exception("Request %s failed during execution", request_id)
        # Ordering guard: a completion transaction commits 'completed' BEFORE
        # the Slack delivery / file bookkeeping that follows it. If that
        # post-commit step raises, the query already ran — and for RW/DDL its
        # changes are applied. Cleaning the result CSV and flipping the row to
        # 'failed' here would lose the result and make the requester re-run an
        # already-applied statement. If the row already reached a terminal /
        # DBA-owned state, this failure is post-completion: record it and
        # leave the row (and its CSV) intact.
        try:
            _cur = db.fetch_one(
                "SELECT status FROM requests WHERE id = %s", (request_id,))
        except Exception:
            _cur = None
        if _cur and _cur["status"] in (
                "completed", "rejected", "cancelled", "awaiting_dba_manual"):
            log.warning("Request %s already '%s' — post-completion error "
                        "swallowed; not failing or cleaning the result.",
                        request_id, _cur["status"])
            try:
                with db.transaction() as _gc:
                    audit.log_in(_gc, request_id, "SYSTEM", "delivery guard",
                                 "delivery_failed",
                                 {"after_status": _cur["status"],
                                  "error": errors.scrub(f"{type(e).__name__}: {e}",
                                                        query=request.get("query"))})
            except Exception:
                log.exception("Request %s: delivery_failed audit failed",
                              request_id)
            return
        # A mutation ran and committed in autocommit mode, but we
        # failed before recording completion (e.g. the result CSV write or
        # _finalize raised). Marking the row 'failed' here would tell the user
        # nothing happened while the change is in fact applied — and could
        # prompt a duplicate re-run. Record it as completed with a delivery
        # warning instead.
        if committed["mutation"] and _cur and _cur["status"] == "executing":
            log.warning("Request %s: mutation committed but delivery/finalize "
                        "failed — marking completed with a warning, not failed.",
                        request_id)
            _complete_with_delivery_warning(
                client, request,
                errors.scrub(f"{type(e).__name__}: {e}", query=request.get("query")))
            return
        for p in csv_paths_to_cleanup:
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass
        # pg_terminate_backend after a Stop breaks the connection. That is the
        # stop, not a database error. On SQL Server the stop is MssqlStopped.
        stopper = (_cancel_stopper(request_id)
                   if isinstance(e, (psycopg.Error, MssqlStopped)) else None)
        if stopper is not None:
            _fail_stopped(client, request, stopper)
            return
        _db_clock_error(request_id, e)
        if isinstance(e, psycopg.Error):
            user_msg = errors.scrub(e, query=request.get("query"))
        else:
            user_msg = errors.scrub(f"{type(e).__name__}: {e}",
                                    query=request.get("query"))
        # Connection-timeout-flavoured OperationalError: surface the
        # connect_timeout value so the user knows the bar (separate from
        # statement_timeout — connect_timeout is a hardcoded 15s here).
        low = user_msg.lower()
        if isinstance(e, psycopg.OperationalError) and (
                "timeout expired" in low or "timed out" in low):
            user_msg = (
                f"QueryHub could not connect to the target within the 15s "
                f"connect timeout. The database may be down, overloaded, or "
                f"unreachable from the QueryHub host. _Postgres said:_ {user_msg}"
            )
        _fail(client, request, user_msg)


def _read_plan_text(cur, columns, *,
                    max_bytes: int | None = None) -> tuple[str, list[str], bool]:
    """Read an EXPLAIN result into plain text. The default (text) format is a
    single 'QUERY PLAN' column, one plan line per row; FORMAT JSON/YAML/XML is
    a single cell.

    Returns `(slack_text, lines, truncated)`. `lines` is EVERY plan line, for
    the result file; `slack_text` is the prefix that fits `explain_max_chars`,
    for the code block. They are separate because Slack's message limit is no
    reason for the file to lose its tail — it used to be the same value, so a
    long plan was clipped everywhere at once.

    `max_bytes` bounds what is held in memory (the request's own size cap).
    Reaching it also sets `truncated`: past that point neither channel has the
    whole plan.
    """
    budget = cfg.get_int("explain_max_chars", 11000)
    single_col = len(columns) == 1
    lines: list[str] = []
    kept: list[str] = []
    kept_chars = 0
    all_bytes = 0
    truncated = False
    for row in cur:
        cell = row[0] if single_col else " | ".join(
            "" if v is None else str(v) for v in row)
        cell = "" if cell is None else str(cell)
        if max_bytes is not None:
            all_bytes += len(cell.encode("utf-8")) + 1
            if all_bytes > max_bytes:
                truncated = True
                break
        lines.append(cell)
        if kept_chars + len(cell) + 1 > budget:
            truncated = True
            continue
        kept.append(cell)
        kept_chars += len(cell) + 1
    return "\n".join(kept), lines, truncated


# A server can raise a notice per row in a loop, so the buffer is capped. The
# cap is generous enough that a real script keeps every line, and low enough
# that a runaway one cannot fill the request row.
_SNIPPET_CHARS = 80


def _sql_snippet(sql: str) -> str:
    """One line of SQL, clamped. Comments are dropped first: a statement that
    opens with a banner comment would otherwise be labelled by the banner,
    and every row of a generated script carries the same banner."""
    try:
        # Comments only. `query_safety.code_text` also blanks STRING LITERALS,
        # which is right for a keyword scan and wrong for a label: it turned
        # `SELECT 2 AS two, 'x' AS label` into `SELECT 2 AS two, AS label`,
        # which is not the statement anyone wrote.
        import sqlparse
        body = sqlparse.format(sql or "", strip_comments=True)
    except Exception:
        body = sql or ""
    one = " ".join(body.split())
    if not one:
        one = " ".join((sql or "").split())
    # Masked BEFORE the clamp: cut first, a password literal loses its closing
    # quote, stops matching, and the stored snippet keeps its first characters.
    return query_safety.mask_password_literals(one)[:_SNIPPET_CHARS]


_MAX_NOTICES = 200
_MAX_NOTICE_CHARS = 500


def _notice_collector(buf: list):
    """psycopg notice handler that appends to `buf`. Never raises: it runs on
    the driver's thread while a result is streaming, and an exception there
    would be raised into unrelated code."""
    def handle(diag) -> None:
        try:
            if len(buf) >= _MAX_NOTICES:
                return
            text = (getattr(diag, "message_primary", "") or "").strip()
            if not text:
                return
            buf.append({
                "severity": (getattr(diag, "severity_nonlocalized", None)
                             or getattr(diag, "severity", None) or "NOTICE"),
                # A script can RAISE NOTICE its own statement; stored, so masked.
                "text": query_safety.mask_password_literals(text)[:_MAX_NOTICE_CHARS],
            })
        except Exception:   # pragma: no cover - defensive
            pass
    return handle


def _run_notes(stmt_results: list, replica: dict | None = None) -> dict:
    """The record the Messages tab reads: what ran, and what the server said.

    Statements are summarised rather than listed one by one for their SQL: the
    reader wants to know that nine ran and what kind they were, and the SQL is
    already on screen above the results.
    """
    # A later result set of a statement (set_no > 0) is a table, not a
    # statement: the count answers "did all nine of them run".
    statements = [{"i": r.index, "leading": r.leading, "rows": r.rowcount,
                   "snippet": r.snippet}
                  for r in stmt_results if not r.set_no]
    notices, dropped = [], False
    for r in stmt_results:
        for n in r.notices:
            if len(notices) >= _MAX_NOTICES:
                dropped = True
                break
            notices.append({"i": r.index, **n})
    out = {"statements": statements, "notices": notices, "truncated": dropped}
    if replica:
        out["replica"] = replica
    return out


#: We cut the database error text of one request to this many characters.
_MAX_DB_ERROR_CHARS = 4000

# The run on the database of each request that is running in this process:
# request id -> {"start": datetime, "end": datetime | None, "error": str}. It is
# kept here, not in the request dict, because some paths serialise that dict.
# _store_db_clock writes it to the request row and removes the entry.
_db_clock: dict[int, dict] = {}
_db_clock_lock = threading.Lock()


def _db_clock_start(request_id: int) -> None:
    """The first statement is about to go to the database. A retry on another
    node starts the clock again."""
    with _db_clock_lock:
        _db_clock[request_id] = {"start": datetime.now(timezone.utc),
                                 "end": None, "error": None}


def _db_clock_stop(request_id: int) -> None:
    """The last statement returned, or the database raised an error. Only the
    first stop counts."""
    with _db_clock_lock:
        c = _db_clock.get(request_id)
        if c is not None and c["end"] is None:
            c["end"] = datetime.now(timezone.utc)


def _db_error_text(error: BaseException) -> str:
    """The error as the database gave it, for admins: the PostgreSQL fields
    (severity, message, detail, hint, context, SQLSTATE) when there are any,
    else the driver's own text. Password literals are masked."""
    diag = getattr(error, "diag", None)
    primary = getattr(diag, "message_primary", None) if diag is not None else None
    if primary:
        sev = (getattr(diag, "severity_nonlocalized", None)
               or getattr(diag, "severity", None) or "ERROR")
        lines = [f"{sev}:  {primary}"]
        for label, attr in (("DETAIL", "message_detail"),
                            ("HINT", "message_hint"),
                            ("CONTEXT", "context")):
            value = getattr(diag, attr, None)
            if value:
                lines.append(f"{label}:  {value}")
        state = getattr(diag, "sqlstate", None)
        if state:
            lines.append(f"SQLSTATE: {state}")
        text = "\n".join(lines)
    else:
        text = f"{type(error).__name__}: {error}"
    return query_safety.mask_password_literals(text)[:_MAX_DB_ERROR_CHARS]


def _db_clock_error(request_id: int, error: BaseException) -> None:
    """Stop the clock and keep the database error of a failed run. A request
    that failed before it reached the database gets an entry with the error
    only, and no times."""
    try:
        text = _db_error_text(error)
    except Exception:   # pragma: no cover - defensive
        log.debug("request %s: could not format the database error",
                  request_id, exc_info=True)
        return
    with _db_clock_lock:
        c = _db_clock.setdefault(request_id,
                                 {"start": None, "end": None, "error": None})
        if c["start"] is not None and c["end"] is None:
            c["end"] = datetime.now(timezone.utc)
        if c["error"] is None:
            c["error"] = text


def _store_db_clock(request_id: int) -> None:
    """Write the run on the database to the request row, and forget it. A
    clock that was started and not stopped stops now. Best effort: a lost
    time must never change how the request ends."""
    with _db_clock_lock:
        c = _db_clock.pop(request_id, None)
    if c is None:
        return
    end = c["end"]
    if c["start"] is not None and end is None:
        end = datetime.now(timezone.utc)
    try:
        with db.transaction() as cur:
            cur.execute(
                "UPDATE requests SET db_started_at = %s, db_finished_at = %s, "
                " db_error = COALESCE(%s, db_error) WHERE id = %s",
                (c["start"], end if c["start"] is not None else None,
                 c["error"], request_id))
    except Exception:
        log.warning("request %s: could not store the database run times",
                    request_id, exc_info=True)


def _finalize(client: WebClient, request: dict, stmt_results: list,
              csv_paths_to_cleanup: list, *,
              max_csv_bytes: int, target, elapsed: float,
              replica: dict | None = None,
              committed_mutation: bool = False) -> None:
    """Shared post-execution: size-cap check, PII-fired collection + audit,
    and completion dispatch (plan / no-result / csv / multi). Engine-agnostic
    — both the Postgres and SQL Server paths build a list of _StmtResult and
    hand it here, so the completion logic lives in exactly one place.

    `committed_mutation` is True when an RW/DDL statement already committed
    before this call. A size-cap hit then completes the request with a
    delivery warning instead of failing it, because the change is applied."""
    request_id = request["id"]
    _store_db_clock(request_id)
    # Size truncation -> fail the whole request, clean every CSV.
    if any(r.truncated_size for r in stmt_results):
        for p in csv_paths_to_cleanup:
            p.unlink(missing_ok=True)
        max_mb = max_csv_bytes // 1024 // 1024
        if committed_mutation:
            # The change is applied. Failing the row would invite a re-run.
            _complete_with_delivery_warning(
                client, request,
                f"The result exceeded the {max_mb} MB result-size limit.")
            _alert_admins_size_cap(client, request, max_mb, applied=True)
            return
        _fail(
            client, request,
            f"The result would exceed the {max_mb} MB result-size limit. "
            f"Add a LIMIT, select fewer columns, or ask the DBA team for "
            f"a larger export.",
        )
        _alert_admins_size_cap(client, request, max_mb)
        return

    # Collect every PII detector that fired across all statements, for the
    # audit log + the result-DM hint.
    masked: set = set()
    for r in stmt_results:
        if r.pii_masked:
            masked |= r.pii_masked
    masked_sorted = sorted(masked) if masked else None
    pii_exempted = any(r.pii_exempt for r in stmt_results)
    if pii_exempted:
        # Forensic trail: masking was (partly) lifted by an exemption.
        with db.transaction() as audit_cur:
            audit.log_in(audit_cur, request_id, None, None,
                         "pii_masking_exempted",
                         {"target_id": target.id,
                          "database": request["database_name"]})

    # What ran, and what the server said, recorded before the completion
    # dispatch so every shape gets it: a DDL script with no result set is
    # exactly the case that used to finish with nothing on screen. Written
    # even when there are no notices, because the statement count alone
    # answers "did all nine of them run".
    try:
        notes = _run_notes(stmt_results, replica=replica)
        if request.get("_tab_session"):
            notes["session"] = request["_tab_session"]
        with db.transaction() as cur:
            cur.execute("UPDATE requests SET run_notes = %s WHERE id = %s",
                        (json.dumps(notes), request_id))
    except Exception:
        # A record of the run must never be the reason a finished query
        # reports failure.
        log.warning("request %s: could not store run notes", request_id,
                    exc_info=True)

    # Dispatch to completion based on shape.
    if len(stmt_results) == 1:
        r = stmt_results[0]
        if r.plan_text is not None:
            # EXPLAIN plan → inline code block, no file.
            _complete_with_plan(
                client, request, r.plan_text, r.truncated_rows,
                elapsed=elapsed, csv_path=r.csv_path, line_count=r.rowcount,
                replica=replica)
        elif r.csv_path is None:
            # No CSV path: either DML w/o RETURNING (had_result_set=False)
            # or SELECT/RETURNING that produced 0 rows (had_result_set=True).
            _complete_no_result(
                client, request, r.rowcount,
                truncated=r.truncated_rows, elapsed=elapsed,
                had_result_set=r.has_result_set, replica=replica,
            )
        else:
            _complete_with_csv(
                client, request, r.csv_path, r.rowcount,
                r.truncated_rows, elapsed=elapsed,
                pii_masked=masked_sorted,
                pii_exempt=pii_exempted,
                col_types=r.col_types,
                replica=replica,
            )
    else:
        _complete_multi(client, request, stmt_results, elapsed=elapsed,
                        pii_masked=masked_sorted, replica=replica)


def _run_athena(client: WebClient, request: dict, target, mode: str, report,
                timeout_sec: int, max_rows: int, max_csv_bytes: int,
                unmask: bool = False) -> None:
    """Amazon Athena execution path. Reached only for a WIRED athena target.

    There is no connection to open and no credential to present: the cursor is
    an adapter over the service's own API, running under the role this target
    names. Everything after the cursor — the statement guard, masking, the row
    limit, the CSV/XLSX writers, `_finalize` and the completion path — is the
    shared code, which is the whole reason for adapting Athena to a cursor
    rather than teaching the executor a second shape.

    Two engine-specific notes:

    * **One statement per call, enforced by the service.** Athena refuses a
      second command in one `QueryString` — the wire-level guarantee Postgres
      gets from the extended protocol and SQL Server has to be asked for with
      SHOWPLAN. There is no SET prelude here either: `set_local_supported` is
      False for this engine, so a leading SET never reaches execution.
    * **The cost is recorded, because on this engine cost IS the risk.**
      Nothing can be corrupted through a read-only warehouse; what a query can
      do is scan a great deal of data and bill for it. `DataScannedInBytes` is
      the only honest answer to "what did this cost", it exists only after the
      run, and it belongs in the audit trail beside who asked for it.
    """
    from . import athena_exec
    request_id = request["id"]
    athena_cfg = athena_exec.config_of(target)
    main_stmts = [s for s in report.statements if s.kind != "set"]
    result_format = request.get("result_format") or "csv"

    t_start = time.monotonic()
    _db_clock_start(request_id)
    stmt_results: list[_StmtResult] = []
    for i, stmt in enumerate(main_stmts, start=1):
        cur = athena_exec.AthenaCursor(
            athena_cfg, timeout_sec=timeout_sec, request_id=request_id,
            on_started=lambda qid: _record_execution_id(request_id, qid))
        try:
            res = _execute_main_statement(
                cur, stmt, i, request_id,
                request["wants_result"], max_rows, max_csv_bytes,
                result_format=result_format,
                target_id=target.id,
                database=request["database_name"],
                engine=target.engine,
                requester_id=request["requester_slack_id"],
                unmasked=unmask,
                capture_plan=False,      # Athena's EXPLAIN is not Postgres's
            )
            _log_athena_cost(request_id, target, cur)
        finally:
            cur.close()
        stmt_results.append(res)
    elapsed = time.monotonic() - t_start
    _db_clock_stop(request_id)

    csv_paths = [r.csv_path for r in stmt_results if r.csv_path is not None]
    _finalize(client, request, stmt_results, csv_paths,
              max_csv_bytes=max_csv_bytes, target=target, elapsed=elapsed)


def _run_clickhouse(client: WebClient, request: dict, target, report,
                    db_user: str, password: str, timeout_sec: int,
                    max_rows: int, max_csv_bytes: int,
                    unmask: bool = False, role: str | None = None) -> None:
    """ClickHouse execution path. Reached only for a WIRED clickhouse target.

    Read-only for everyone but a super-admin: the engine's spec refuses
    anything but SELECT/WITH at submit, and the RO login is readonly=1 on the
    server. A super-admin's write runs at the DDL tier with the DDL login, and
    `role` is the role it enters (`super_ddl_role`). Each statement gets its
    own cursor -- ClickHouse runs one statement per query -- and the cursor
    sends no settings, because the RO login refuses every one.

    The time limit is enforced here, not by the server (the login has none and
    may not set one): the cursor's watchdog closes the connection at the
    deadline, which on the native protocol cancels the query. The same watchdog
    reads `cancel_requested_at`, so Stop reaches a query running in this
    process whichever process the button was pressed in.
    """
    from . import clickhouse_exec
    request_id = request["id"]
    main_stmts = [s for s in report.statements if s.kind != "set"]
    result_format = request.get("result_format") or "csv"
    # Only in the text: the login is readonly=1, which refuses the
    # `log_comment` setting like every other setting.
    audit_tag = sql_audit_comment.for_request(request)

    t_start = time.monotonic()
    _db_clock_start(request_id)
    stmt_results: list[_StmtResult] = []
    for i, stmt in enumerate(main_stmts, start=1):
        cur = clickhouse_exec.ClickHouseCursor(
            target.host, target.port, request["database_name"], db_user, password,
            timeout_sec=timeout_sec, request_id=request_id,
            on_started=lambda qid: _record_execution_id(request_id, qid),
            is_cancelled=lambda: _cancel_requested(request_id),
            role=role)
        try:
            res = _execute_main_statement(
                cur, stmt, i, request_id,
                request["wants_result"], max_rows, max_csv_bytes,
                result_format=result_format,
                target_id=target.id,
                database=request["database_name"],
                engine=target.engine,
                requester_id=request["requester_slack_id"],
                unmasked=unmask,
                capture_plan=False,      # ClickHouse EXPLAIN is not Postgres's
                audit_tag=audit_tag,
            )
        finally:
            # Also what ends a result read short at the row cap: the server
            # stops the query when the connection goes.
            cur.close()
        stmt_results.append(res)
    elapsed = time.monotonic() - t_start
    _db_clock_stop(request_id)

    csv_paths = [r.csv_path for r in stmt_results if r.csv_path is not None]
    _finalize(client, request, stmt_results, csv_paths,
              max_csv_bytes=max_csv_bytes, target=target, elapsed=elapsed)


def _cancel_requested(request_id: int) -> bool:
    row = db.fetch_one("SELECT cancel_requested_at FROM requests WHERE id = %s",
                       (request_id,))
    return bool(row and row.get("cancel_requested_at"))


def _record_execution_id(request_id: int, execution_id: str) -> None:
    """Store the engine's handle for a running query, so a cancel arriving in
    another process can reach it. Written before the wait, never after."""
    with db.transaction() as cur:
        cur.execute("UPDATE requests SET engine_execution_id = %s WHERE id = %s",
                    (execution_id, request_id))


def _log_athena_cost(request_id: int, target, cur) -> None:
    """What the query scanned, written where an auditor already looks.

    Never raises. The cost record is worth having, and worth nothing if
    failing to write it can lose a result the user is waiting for."""
    try:
        stats = getattr(cur, "stats", None) or {}
        scanned = stats.get("DataScannedInBytes")
        audit.log(request_id, None, None, "athena_query_cost",
                  {"target": target.alias,
                   "execution_id": getattr(cur, "execution_id", None),
                   "data_scanned_bytes": scanned,
                   "engine_ms": stats.get("EngineExecutionTimeInMillis"),
                   "total_ms": stats.get("TotalExecutionTimeInMillis")})
        if scanned is not None:
            log.info("Request %s: Athena scanned %s bytes (%s)",
                     request_id, f"{scanned:,}",
                     getattr(cur, "execution_id", None))
    except Exception:
        log.warning("Request %s: could not record the Athena cost",
                    request_id, exc_info=True)


def _run_mssql(client: WebClient, request: dict, target, mode: str, report,
               db_user: str, password: str, timeout_sec: int,
               max_rows: int, max_csv_bytes: int,
               unmask: bool = False, force_primary: bool = False,
               app_name: str = "queryhub", is_cancelled=None,
               super_login: str | None = None) -> None:
    """SQL Server execution path (pyodbc). Reached only for a WIRED mssql
    target (fail-closed until then), called inside _run's try so the outer
    handler surfaces any error via _fail (the ordering guard applies). Reuses the
    cursor-agnostic _execute_main_statement + _finalize + completion fns; the
    only engine-specific parts are the pyodbc connection and read-only routing.
    Read routing is done in the BOT (not via /etc/hosts): for RO we resolve the
    current readable secondary through the bot-DB IP map (mssql_exec.
    resolve_ro_endpoint) and connect straight to that node, so the AG's FQDN
    routing redirect is never used; RW/DDL go to the listener (primary). T-SQL
    has no SET-LOCAL prelude (query_safety rejects a leading SET on this engine)
    and no PG-style EXPLAIN plan (capture_plan=False).

    `force_primary` is a super-admin's `run_on = 'primary'`: a read goes to the
    listener like a write does, and the readable secondary is not looked up.

    `app_name` is the session's program_name: `_run` passes the same
    `queryhub req=<id> by=<email>` name that a PostgreSQL session gets.

    `is_cancelled` reads whether somebody pressed Stop. With it, a watch
    thread cancels the cursor when Stop is pressed in another process. Stop in
    this process reaches the cursor through `mssql_exec.cancel_running`.

    An RW or DDL run is one transaction, and it commits whole or not at all:
    - each statement needs a statement count from the server
      (`stmt_guard.CountUnavailable` otherwise), and
    - when the session had an open transaction after a statement, it must
      still have one before the next statement runs (`MssqlTransactionLost`).
    Any failure rolls the transaction back before the error goes up.

    `super_login` is the super-admin elevation (`_super_role_for`: a
    super-admin, the ddl tier, and a target whose `super_ddl_role` names a
    login). SQL Server has no SET ROLE. Right after the connect, the session
    runs `EXECUTE AS LOGIN = N'<login>' WITH NO REVERT`, so every statement of
    the request runs as that login and cannot go back to the ddl login. On the
    server, ORIGINAL_LOGIN() still names the ddl login. The login can be
    disabled: EXECUTE AS does not need it to be enabled. User SQL cannot run
    its own EXECUTE AS or REVERT (query_safety refuses both).

    A lone `KILL <n>` (super-admins only, see query_safety.mssql_kill_spid)
    runs in autocommit. SQL Server refuses KILL in a transaction (error 6115).
    Connection pooling is off (mssql_exec._pooling_off), so the elevated
    session ends at close and does not come back from a pool."""
    from . import mssql_exec
    request_id = request["id"]
    main_stmts = [s for s in report.statements if s.kind != "set"]
    main_stmts, limits = _mssql_run_list(main_stmts, report)
    # RECONFIGURE, CREATE DATABASE and the like cannot run in a transaction.
    autocommit = bool(getattr(report, "mssql_autocommit", False))
    result_format = request.get("result_format") or "csv"
    db_name = request["database_name"]
    audit_tag = sql_audit_comment.for_request(request)
    execute_as = None
    if super_login:
        try:
            execute_as = mssql_exec.execute_as_login_sql(super_login)
        except ValueError as e:
            _fail(client, request,
                  f"Not run: {e} Ask a DBA to correct `super_ddl_role` of "
                  f"target `{target.alias}`.")
            return
    kill_spid = (query_safety.mssql_kill_spid(main_stmts[0].raw)
                 if len(main_stmts) == 1 and main_stmts[0].leading == "KILL"
                 else None)
    if mode == "ro" and not force_primary:
        ep = mssql_exec.resolve_ro_endpoint(
            target.host, target.port, db_name, db_user, password,
            timeout_sec=timeout_sec)
        if ep:
            conn = mssql_exec.connect(ep[0], ep[1], db_name, db_user, password,
                                      timeout_sec=timeout_sec, read_only=True,
                                      app_name=app_name)
        else:
            log.warning("Request %s: MSSQL read-routing unavailable — running "
                        "RO on the primary (no read offload).", request_id)
            conn = mssql_exec.connect(target.host, target.port, db_name, db_user,
                                      password, timeout_sec=timeout_sec, read_only=False,
                                      app_name=app_name)
    else:
        conn = mssql_exec.connect(target.host, target.port, db_name, db_user,
                                  password, timeout_sec=timeout_sec, read_only=False,
                                  app_name=app_name)
    write_run = mode in ("rw", "ddl")
    try:
        t_start = time.monotonic()
        _db_clock_start(request_id)
        if kill_spid is not None or autocommit:
            # Autocommit is set before EXECUTE AS, so no statement of this
            # session runs in a transaction.
            conn.autocommit = True
        if execute_as:
            try:
                conn.cursor().execute(execute_as)
            except Exception as e:  # noqa: BLE001 - reported to the requester
                log.warning("Request %s: EXECUTE AS LOGIN failed on target %s",
                            request_id, target.alias, exc_info=True)
                _fail(client, request,
                      f"Not run: QueryHub could not enter the super-admin "
                      f"login `{super_login}` on target `{target.alias}`. "
                      f"Ask a DBA to check that the login exists and to run "
                      f"`{mssql_exec.impersonation_grant_hint(super_login or '', db_user)}`. "
                      f"SQL Server said: "
                      f"{errors.scrub(e, query=request.get('query'))}")
                return
        stmt_results: list[_StmtResult] = []
        if kill_spid is not None:
            stmt_results.append(_mssql_kill(conn.cursor(), kill_spid,
                                            main_stmts[0], audit_tag))
        else:
            cur = conn.cursor()
            with mssql_exec.RunningRequest(request_id, cur,
                                           is_cancelled=is_cancelled) as run:
                try:
                    _mssql_statements(cur, run, main_stmts, request, target,
                                      mode, write_run, stmt_results,
                                      result_format, audit_tag, max_rows,
                                      max_csv_bytes, unmask,
                                      limits=limits, autocommit=autocommit)
                    if not run.begin_commit():
                        raise MssqlStopped(_MSSQL_STOPPED_MESSAGE)
                except Exception as e:
                    _mssql_rollback(conn, request_id)
                    if run.cancelled and not isinstance(e, MssqlStopped):
                        raise MssqlStopped(_MSSQL_STOPPED_MESSAGE) from e
                    raise
                # A super-admin's BEGIN TRAN ... ROLLBACK script: a test run.
                if report.txn_wrapper == "rollback":
                    conn.rollback()
                else:
                    conn.commit()
        elapsed = time.monotonic() - t_start
        _db_clock_stop(request_id)
    finally:
        conn.close()

    csv_paths = [r.csv_path for r in stmt_results if r.csv_path is not None]
    # The commit above ran. An RW or DDL run changed data even when its
    # result is too large to deliver.
    _finalize(client, request, stmt_results, csv_paths,
              max_csv_bytes=max_csv_bytes, target=target, elapsed=elapsed,
              committed_mutation=(mode in ("rw", "ddl")
                                  and report.txn_wrapper != "rollback"))


def _mssql_run_list(main_stmts: list, report) -> tuple[list, list[int]]:
    """What `_mssql_statements` runs for a request, and for each item the most
    statements that the server may count in it.

    Without `report.mssql_batches`, each statement runs as a batch of its own,
    as before. With it (a super-admin's script with GO, DECLARE or control
    flow, see query_safety.MssqlBatch), a batch that declares a variable or
    holds IF, WHILE, BEGIN ... END or TRY ... CATCH goes to the server whole,
    as written: a T-SQL variable lives for one batch, and sqlparse keeps a
    block as one statement anyway. The other batches run statement by
    statement. GO <n> repeats a batch n times."""
    batches = getattr(report, "mssql_batches", None) or []
    if not batches:
        return main_stmts, [1] * len(main_stmts)
    items: list = []
    limits: list[int] = []
    for b in batches:
        if b.one:
            stmt = query_safety.StatementInfo(raw=b.text, rewritten=b.text,
                                              kind=report.main_tier,
                                              leading=_MSSQL_BATCH)
            items += [stmt] * b.repeat
            limits += [b.limit] * b.repeat
        else:
            own = main_stmts[b.first:b.first + b.count]
            items += own * b.repeat
            limits += [1] * (len(own) * b.repeat)
    return items, limits


class MssqlKillRefused(RuntimeError):
    """A KILL named the session of the request itself."""


def _mssql_kill(cur, spid: int, stmt, audit_tag: str) -> "_StmtResult":
    """Run `KILL <spid>` on `cur`, whose connection is in autocommit.

    The text is built again from the number, so nothing but `KILL <n>` runs.
    A KILL of the request's own session is refused: SQL Server refuses it too,
    but this message is clearer."""
    from . import mssql_exec
    if mssql_exec.current_spid(cur) == spid:
        raise MssqlKillRefused(
            f"Not run: session {spid} is the session that QueryHub opened for "
            f"this request. Check the session id and submit again.")
    cur.execute(f"{audit_tag}KILL {int(spid)}")
    return _StmtResult(index=1, leading="KILL", rowcount=0,
                       snippet=_sql_snippet(getattr(stmt, "raw", "")))


class MssqlStopped(RuntimeError):
    """Stop reached a running SQL Server request. The transaction was rolled
    back, and nothing was committed."""


class MssqlTransactionLost(RuntimeError):
    """SQL Server ended the open transaction of a write run between two
    statements. The run was rolled back, and nothing was committed."""


_MSSQL_STOPPED_MESSAGE = ("The query was stopped while it ran. QueryHub rolled "
                          "back its transaction, so nothing was changed.")


def _mssql_rollback(conn, request_id: int) -> None:
    """Roll back, and never raise: the caller is already handling an error.
    The close that follows rolls back too, so this is the first of two."""
    try:
        conn.rollback()
    except Exception:
        log.warning("Request %s: rollback after a SQL Server error failed; "
                    "the close rolls the transaction back", request_id,
                    exc_info=True)


def _mssql_statements(cur, run, main_stmts, request: dict, target, mode: str,
                      write_run: bool, stmt_results: list, result_format: str,
                      audit_tag: str, max_rows: int, max_csv_bytes: int,
                      unmask: bool, limits: list[int] | None = None,
                      autocommit: bool = False) -> None:
    """Run the statements of a SQL Server request on `cur`, in order, and
    append their results to `stmt_results`. The caller commits or rolls back.

    `limits[i]` is the statement count the server may find in item i: more
    than one only for a batch sent whole (`_mssql_run_list`). `autocommit`:
    each statement commits on its own, so no transaction can be lost and the
    server count is not required."""
    from . import mssql_exec
    request_id = request["id"]
    # Whether the session had an open transaction after the last statement.
    tran_open = False
    for i, s in enumerate(main_stmts, start=1):
        if run.cancelled:
            raise MssqlStopped(_MSSQL_STOPPED_MESSAGE)

        def before_run(i=i, expect_open=tran_open):
            # A refused SHOWPLAN compile can roll back the open transaction,
            # and then the work of the statements before this one is gone.
            # Committing the rest would apply part of the script.
            if expect_open and mssql_exec.open_transactions(cur) == 0:
                log.error("Request %s: SQL Server ended the open transaction "
                          "before statement %d - rolling back.", request_id, i)
                raise MssqlTransactionLost(
                    f"SQL Server ended the open transaction before statement "
                    f"{i}, so the statements before it were rolled back. "
                    f"QueryHub rolled back the rest and did not commit. "
                    f"Nothing was changed. Ask a DBA to check the SHOWPLAN "
                    f"permission of the login of this tier.")

        guard_kw: dict[str, Any] = (
            {"require_count": True, "before_run": before_run}
            if write_run and not autocommit else {})
        if limits and limits[i - 1] > 1:
            guard_kw["max_statements"] = limits[i - 1]
        # geography / geometry / hierarchyid come back as SQL Server's own
        # serialisation, which pyodbc hands over as opaque bytes and we render
        # as hex. Only the server can turn that into `POINT (28.9784
        # 41.0082)` or `/1/2/3/`, so ask it to: describe the result shape
        # without running anything, and if a UDT column is in there, run a
        # re-projection that calls .ToString() on exactly those columns.
        #
        # RO only, and the server is the judge of whether the wrap is legal.
        # A top-level ORDER BY makes the query unwrappable ("The ORDER BY
        # clause is invalid in views, inline functions…" — measured), and
        # deciding that ourselves would mean parsing T-SQL. So we try the
        # wrapped form and fall back to the original on any error. That retry
        # is only free because RO statements have no effects; never do this
        # for RW/DDL, where a first attempt may already have changed data.
        #
        # Not for an EXEC: a procedure call cannot sit inside a SELECT, so
        # the wrap can never apply, and the describe would be a wasted
        # round trip.
        s_run, wrapped = s, None
        if mode == "ro" and s.leading.upper() not in _MSSQL_EXEC | {_MSSQL_BATCH}:
            try:
                cols = mssql_exec.describe_columns(cur, s.rewritten)
                wrapped = (mssql_exec.wrap_udt_projection(s.rewritten, cols)
                           if cols else None)
            except Exception:
                log.info("Request %s: UDT describe failed — running the "
                         "statement unchanged", request_id, exc_info=True)
                wrapped = None
        if wrapped:
            s_run = dataclasses.replace(s, rewritten=wrapped)
        try:
            res = _execute_main_statement(
                cur, s_run, i, request_id,
                request["wants_result"], max_rows, max_csv_bytes,
                result_format=result_format,
                target_id=target.id,
                database=request["database_name"],
                engine=target.engine,
                requester_id=request["requester_slack_id"],
                unmasked=unmask,
                capture_plan=False,   # no PG-style EXPLAIN plan on SQL Server
                audit_tag=audit_tag,
                exemptions=s.leading.upper() not in _MSSQL_NO_EXEMPTION,
                **guard_kw,
            )
        except Exception:
            # A stop also fails the statement. Do not run it a second time.
            if not wrapped or run.cancelled:
                raise
            log.info("Request %s: the server refused the UDT re-projection "
                     "— running the original; those columns stay hex.",
                     request_id, exc_info=True)
            res = _execute_main_statement(
                cur, s, i, request_id,
                request["wants_result"], max_rows, max_csv_bytes,
                result_format=result_format,
                target_id=target.id,
                database=request["database_name"],
                engine=target.engine,
                requester_id=request["requester_slack_id"],
                unmasked=unmask,
                capture_plan=False,
                audit_tag=audit_tag,
                exemptions=s.leading.upper() not in _MSSQL_NO_EXEMPTION,
                **guard_kw,
            )
        # PRINT output of this statement, before nextset() clears it.
        _add_mssql_messages(res, cur)
        stmt_results.append(res)
        # One statement can send more than one result: read them all
        # here, before the next statement or the commit discards them.
        stmt_results.extend(_more_mssql_results(
            cur, res, s, request_id=request_id,
            wants_result=request["wants_result"], max_rows=max_rows,
            max_csv_bytes=max_csv_bytes,
            requester_id=request["requester_slack_id"], unmasked=unmask,
            result_format=result_format, target_id=target.id,
            database=request["database_name"]))
        if write_run:
            tran_open = mssql_exec.open_transactions(cur) > 0
    if run.cancelled:
        raise MssqlStopped(_MSSQL_STOPPED_MESSAGE)


def _execute_main_statement(
    cur,
    stmt: query_safety.StatementInfo,
    index: int,
    request_id: int,
    wants_result: bool,
    max_rows: int,
    max_csv_bytes: int,
    *,
    # Who is reading. A masking exemption can be scoped to super-admins (the
    # operator's own dba.* toolkit), so the decision needs the reader; absent,
    # _load_exemptions gives the unprivileged answer.
    requester_id: str | None = None,
    unmasked: bool = False,
    result_format: str = "csv",
    target_id: int | None = None,
    database: str | None = None,
    engine: str = "postgres",
    capture_plan: bool = False,
    on_committed=None,
    force_extended: bool = False,
    audit_tag: str = "",
    exemptions: bool = True,
    require_count: bool = False,
    max_statements: int = 1,
    before_run=None,
) -> _StmtResult:
    """Execute one main (non-SET) statement and capture its outcome.

    - EXPLAIN (when `capture_plan`): capture the plan as text for inline
      code-block delivery instead of a file.
    - DML without RETURNING (no result set): record rowcount.
    - SELECT / DML+RETURNING with wants_result: stream to its own
      file (CSV or XLSX, dispatched by `result_format`).
    - SELECT / DML+RETURNING without wants_result: drain + count.

    `on_committed`, if given, is called the instant the statement returns.
    In autocommit mode that is also the instant it commits, so the caller
    can record that a mutation is now durable before the result
    capture below — which can still fail — runs.

    `force_extended` (Postgres only) runs the statement over the extended
    protocol, which makes the SERVER refuse a string holding more than one
    command ("cannot insert multiple commands into a prepared statement").
    That is a wire-level backstop for the parser-differential class of bug:
    even if some future tokenizer gap hides a second statement from the
    classifier, Postgres will not execute it. Verified against this fleet
    that DDL, VACUUM and CREATE INDEX CONCURRENTLY all still work this way.
    Note psycopg treats an empty params tuple as "no params" and falls back
    to the simple protocol, so passing `()` would NOT have this effect.

    Read-only statements on Postgres are STREAMED rather than executed into a
    client-side result. A client cursor materialises the whole result set in the
    process before a single row is inspected, so `max_rows` capped what we
    WROTE but not what we HELD: one unbounded SELECT could exhaust the gateway's
    memory for every tenant on it. Measured on this fleet: reading 100 rows out
    of an 800k-row result costs ~1 MB streamed versus tens of MB materialised.
    `stream()` uses the extended protocol too, so the wire-level multi-command
    refusal above still applies. Only read-only leading keywords stream: the
    server reports no rowcount for a streamed statement, which DML needs.

    `audit_tag` is the comment from `sql_audit_comment`, or "". It goes in
    front of the text sent to the server and of the lineage EXPLAIN. The
    checks and the result labels use the statement without it.

    `exemptions=False` masks the result with no masking exemption: see
    `_write_result_set`.
    """
    # Ask the server how many statements it reads here, and refuse if that is
    # more than the one that was approved. On Postgres the extended protocol
    # below already makes the server refuse a second command, so this is a
    # no-op; on SQL Server there is no wire-level equivalent (measured: a
    # two-command batch runs unchallenged, parameterized or not), so the guard
    # compiles the batch with SHOWPLAN and counts. Before the portal, same
    # reason as the lineage lookup below.
    #
    # `require_count` (a SQL Server write) turns a missing count into a stop:
    # the refused SHOWPLAN compile can roll back the open transaction.
    stmt_guard.check(cur, stmt.rewritten, engine=engine, request_id=request_id,
                     require_count=require_count, max_statements=max_statements)

    # Ask the database where the result columns come from, BEFORE anything opens
    # a portal on this cursor. Two reasons it has to be here and not later:
    #
    #  - Issuing a second statement while `cur.stream()` holds a portal open
    #    blocks forever with no client-side timeout. That is the 2026-07-30
    #    outage, and it was a catalog lookup exactly like this one.
    #  - Same cursor, same transaction, so the view definitions the planner
    #    reads are the ones this statement is about to use. A view redefined
    #    between approval and a scheduled run cannot slip past.
    #
    # Only for masked results — no masking, no reason to plan twice. Read the
    # switch directly here: the `pii_found` sentinel is not built until after
    # execution, and waiting for it would put this after the portal opens.
    pii_lineage_map = None
    if wants_result and pii.is_enabled():
        pii_lineage_map = pii_lineage.source_columns(
            cur, stmt.rewritten, engine=engine, tag=audit_tag)

    # The last check before the statement runs. `_run_mssql` uses it to see
    # that the checks above did not end the open transaction.
    if before_run is not None:
        before_run()

    # On SQL Server a comment in front of CREATE PROCEDURE (or a function, a
    # view, a trigger) becomes part of the module's stored text. Send it as
    # its own batch on this connection instead, just before the statement.
    run_sql = stmt.rewritten
    if audit_tag:
        if sql_audit_comment.needs_own_batch(stmt.rewritten, engine):
            cur.execute(audit_tag.rstrip())
        else:
            run_sql = audit_tag + stmt.rewritten

    rows = cur          # what the row-consuming paths below iterate
    streamed = False
    if force_extended and stmt.leading.upper() in _STREAMABLE_LEADING:
        stream = cur.stream(run_sql)
        streamed = True
        # stream() is lazy and only fills cur.description once a row has been
        # produced, so pull one and put it back in front of the iterator.
        first = next(stream, _NO_ROW)
        rows = stream if first is _NO_ROW else itertools.chain([first], stream)
    elif force_extended:
        cur.execute(run_sql, prepare=True)
    else:
        cur.execute(run_sql)
    if on_committed is not None:
        on_committed()
    res = _StmtResult(index=index, leading=stmt.leading,
                      snippet=_sql_snippet(getattr(stmt, "raw", "")))

    if cur.description is None:
        if streamed:
            # A streamed read that matched NOTHING never produced a row, so
            # `description` was never populated — but it is still a result
            # set, just an empty one. Falling through to the DML branch made
            # it report the driver's rowcount, which is -1 for a streamed
            # statement: users saw "-1 rows affected" for a clean SELECT with
            # no matches.
            res.has_result_set = True
            res.rowcount = 0
            return res
        # DML without RETURNING. Clamp: a driver that cannot count reports
        # -1, which must never surface as a row count.
        rc = cur.rowcount
        res.rowcount = rc if isinstance(rc, int) and rc > 0 else 0
        return res

    res.has_result_set = True
    # DBAPI-portable column name (description[i][0]) — works for both psycopg
    # (Column supports indexing) and pyodbc (7-tuple), so this function is
    # driver-agnostic and the SQL Server path reuses it as-is.
    columns = [d[0] for d in cur.description]
    # ...and while the cursor is still open, the column TYPES. This is the only
    # moment they exist: the result is delivered as a CSV file and the web grid
    # reads that file back in another process, long after the cursor is gone.
    #
    # Reading `description` is free — it is already in the client. Naming the
    # user-defined types needs a catalog QUERY, and that must not happen here:
    # the result portal is open, and issuing a second query on this connection
    # while it is would queue behind the rest of the result. See
    # `_apply_resolved_types`, called once the stream is closed.
    res.col_types, _unknown_oids = _column_types(cur.description)

    # EXPLAIN: the result is a plan (a tree of text lines / a JSON blob),
    # not tabular data — deliver it inline as a fenced code block, which
    # is far more readable than a one-column CSV/XLSX and needs no
    # download. Handled before `wants_result` because the plan IS the
    # point of an EXPLAIN. Only for a lone EXPLAIN statement; a
    # multi-statement request keeps per-statement files. Plans carry no
    # queried row data (only the user's own query literals + cost/timing),
    # so PII masking does not apply.
    # Both early returns below pass `cur=None` deliberately: they may leave the
    # portal open (a plan read short, a row count that stopped at the cap), and
    # no path is allowed to run the catalog lookup in that state. With no cursor
    # the unresolved labels are dropped instead, so the grid falls back to the
    # schema catalog rather than rendering a bare OID.
    if capture_plan and stmt.leading == "EXPLAIN":
        res.plan_text, plan_lines, res.truncated_rows = _read_plan_text(
            rows, columns, max_bytes=max_csv_bytes)
        res.rowcount = len(plan_lines)
        # The plan is delivered as a code block AND written as a one-column
        # file. A code block is a Slack channel: a web-origin request has none,
        # and it reads `requests.csv_file_path`, which this path never set — so
        # ten measured web EXPLAINs finished `completed` with a row count and
        # nothing to show, the plan discarded rather than stored. The file
        # gives every transport something to read; Slack still gets the block.
        if wants_result and plan_lines:
            res.csv_path, written, _t_rows, res.truncated_size = _stream_to_csv(
                request_id, [_PLAN_COLUMN if len(columns) != 1 else columns[0]],
                ((line,) for line in plan_lines),
                max_rows, max_csv_bytes, suffix=f"_q{index}")
            if written < len(plan_lines):
                # Only reachable for a plan past the row cap, which no real
                # plan is; say so rather than reporting a complete file.
                res.truncated_rows = True
        res.col_types = _apply_resolved_types(res.col_types, _unknown_oids, None)
        return res

    if not wants_result:
        rows_seen = 0
        for _r in rows:
            if rows_seen >= max_rows:
                res.truncated_rows = True
                break
            rows_seen += 1
        res.rowcount = rows_seen
        res.col_types = _apply_resolved_types(res.col_types, _unknown_oids, None)
        return res

    out_path, rows_written, t_size = _write_result_set(
        rows, columns, cur.description, stmt, res,
        request_id=request_id, max_rows=max_rows, max_bytes=max_csv_bytes,
        suffix=f"_q{index}", lineage=pii_lineage_map,
        requester_id=requester_id, unmasked=unmasked,
        result_format=result_format, target_id=target_id,
        database=database, engine=engine, exemptions=exemptions)

    # The result is written; the portal is not necessarily finished. Streaming
    # stops at the row or size cap, and breaking out of a `for` over a generator
    # leaves it SUSPENDED, not closed — the server is still holding the rest of
    # the result, waiting for us to ask for it. Close it explicitly before doing
    # anything else on this connection.
    #
    # This is the fix for a production wedge: the type lookup below used to run
    # before this point, so it queued behind the remainder of a truncated result
    # and blocked forever. One request took the only executor slot with it and
    # every later one sat in `approved`, which the UI renders as running.
    if streamed:
        try:
            stream.close()
        except Exception:
            log.debug("closing the result stream failed", exc_info=True)
    # Now safe: name the user-defined types (enum, domain, composite) that
    # psycopg could only give us as OIDs. Cosmetic, so failure just drops the
    # label and the grid falls back to the schema catalog.
    res.col_types = _apply_resolved_types(res.col_types, _unknown_oids, cur)

    # Empty result: don't ship a header-only file to the user — drop
    # it and let the completion handler use the no-result text path.
    if rows_written == 0 and not t_size:
        out_path.unlink(missing_ok=True)
        res.csv_path = None
    else:
        res.csv_path = out_path
    return res


def _write_result_set(rows, columns: list, description, stmt, res: _StmtResult, *,
                      request_id: int, max_rows: int, max_bytes: int,
                      suffix: str, lineage, requester_id: str | None,
                      unmasked: bool, result_format: str,
                      target_id: int | None, database: str | None,
                      engine: str,
                      exemptions: bool = True) -> tuple[Path, int, bool]:
    """Mask one result set and write it to its own file.

    The first result set of a statement and every later one (SQL Server, see
    `_more_mssql_results`) take this same path, so each one gets the same
    masking and the same row and size caps. `lineage` is the source-column map
    for the first set. A later set has none: its columns come from something
    the statement ran, and the planner did not describe them.

    `exemptions=False` applies no masking exemption and no system-catalog
    shortcut. Both decide from the tables NAMED in the statement. Rows that a
    trigger returns come from tables that the statement does not name, so an
    exemption on `UPDATE public_codes` must not unmask a trigger's
    `SELECT email FROM users`. The caller passes False for every result set
    of a SQL Server write or EXEC (see _run_mssql). It fails closed: an OUTPUT
    clause on an exempt table is masked too.

    Sets `res.rowcount`, `truncated_rows`, `truncated_size`, `pii_masked` and
    `pii_exempt`. Returns the file, the rows written and the size flag.
    """
    # PII masking: values are masked as they stream into the result
    # file, after the query ran normally. Two layers — content scan
    # (email/phone/tckn/vkn/iban/card by value) + column-name catalog
    # (name/address/... by column). `pii_found` accumulates which kinds
    # fired for the audit log + user hint. None when masking is disabled.
    # `unmasked` is the already-decided verdict from _run (intent AND a live
    # super-admin check), not a request field — so this cannot be reached by
    # a row that merely asks for it.
    pii_found: set | None = (
        None if unmasked else (set() if pii.is_enabled() else None))
    pii_skip: set[int] = set()
    pii_namescan: set[int] = set()
    # The engine's own catalog is metadata, not people. Masking it turns
    # `pg_roles.rolname` into a redacted string for the one person whose job is
    # to read it, and protects nothing — see pii.system_catalog_only. Checked
    # before the exemption rows because it needs no configuration: it is true of
    # every deployment and every engine, not a policy someone opted into.
    if exemptions and pii_found is not None and pii.system_catalog_only(stmt.rewritten,
                                                         engine=engine):
        pii_found = None
        res.pii_exempt = True
    if exemptions and pii_found is not None and target_id is not None:
        # Public-data exemptions (pii_masking_exemptions): a target/db-wide
        # row (or an only-exempt-tables query) lifts masking entirely for
        # this statement; column-level rows exempt individual result
        # columns. "Soft" (keep_value_scan) column rows lift only the
        # column-name rule and keep the value scan. Fail-closed inside.
        try:
            skip_all, pii_skip = pii.exemption_decision(
                target_id, database or "", stmt.rewritten, columns,
                engine=engine, principal_id=requester_id, lineage=lineage)
            pii_namescan = pii.exemption_namescan(
                target_id, database or "", stmt.rewritten, columns,
                engine=engine, principal_id=requester_id, lineage=lineage)
        except Exception:
            log.exception("pii exemption check failed; keeping masking on")
            skip_all, pii_skip, pii_namescan = False, set(), set()
        if skip_all:
            pii_found = None
            res.pii_exempt = True
        elif pii_skip or pii_namescan:
            res.pii_exempt = True
    pii_cols = (pii.column_pii_map(columns, stmt.rewritten, engine=engine,
                                   lineage=lineage)
                if pii_found is not None else {})
    # Column-level exemptions beat the column-name catalog. Full skips AND
    # soft (keep_value_scan) rows both drop the name rule; soft columns are
    # NOT added to skip_cols, so they fall through to the per-value scan.
    for i in pii_skip:
        pii_cols.pop(i, None)
    for i in pii_namescan:
        pii_cols.pop(i, None)
    if result_format == "xlsx":
        out_path, rows_written, t_rows, t_size = _stream_to_xlsx(
            request_id, columns, rows, max_rows, max_bytes,
            suffix=suffix, pii_found=pii_found, pii_cols=pii_cols,
            pii_skip=pii_skip, description=description,
        )
    else:
        out_path, rows_written, t_rows, t_size = _stream_to_csv(
            request_id, columns, rows, max_rows, max_bytes,
            suffix=suffix, pii_found=pii_found, pii_cols=pii_cols,
            pii_skip=pii_skip, description=description,
        )
    res.rowcount = rows_written
    res.truncated_rows = t_rows
    res.truncated_size = t_size
    res.pii_masked = pii_found or None
    return out_path, rows_written, t_size


# How many tables one SQL Server statement may produce. A later result set past
# this is read and dropped, and Messages says so. bot_config `max_result_sets`.
_DEFAULT_MAX_RESULT_SETS = 20

# Writes whose result sets can come from a trigger. An OUTPUT clause without
# INTO is refused on a table with an enabled trigger (error 334), so a write
# that sends a result set AND a later row count got that set from a trigger.
_MSSQL_WRITES = frozenset({"INSERT", "UPDATE", "DELETE", "MERGE"})
# A super-admin's stored-procedure call (query_safety._mssql_exec_blockers).
_MSSQL_EXEC: frozenset[str] = frozenset({"EXEC", "EXECUTE"})
# Statements whose result sets never get a masking exemption. An exemption is
# decided from the tables that the statement names. A procedure reads tables
# that the EXEC does not name, so its rows must not ride on such a decision.
# The leading word of a batch sent whole (`_mssql_run_list`). It names many
# tables, so its results get no masking exemption.
_MSSQL_BATCH = "BATCH"
_MSSQL_NO_EXEMPTION: frozenset[str] = (_MSSQL_WRITES | _MSSQL_EXEC
                                       | frozenset({_MSSQL_BATCH}))


def _file_size(path: Path | None) -> int:
    try:
        return path.stat().st_size if path is not None else 0
    except OSError:
        return 0


# "[Microsoft][ODBC Driver 18 for SQL Server][SQL Server]" in front of a message.
_MSSQL_MSG_PREFIX_RE = re.compile(r"^(?:\[[^\]]*\])+")
# The native number in the state part of a message: "[01000] (5701)".
_MSSQL_MSG_NUMBER_RE = re.compile(r"\((\d+)\)")
# "Changed database context" and "Changed language setting": the driver's own
# connect chatter, not the script's output.
_MSSQL_MSG_SKIP = {5701, 5703}


def _mssql_messages(cur) -> list[dict]:
    """What SQL Server said since the last execute or nextset: PRINT, and
    RAISERROR with a severity of 10 or less. pyodbc keeps them in
    `cursor.messages` as (state, text) pairs and clears them on the next
    execute or nextset, so read them before either. Never raises."""
    out: list[dict] = []
    try:
        for item in getattr(cur, "messages", None) or []:
            if isinstance(item, (tuple, list)) and len(item) >= 2:
                state, text = str(item[0]), str(item[1])
            else:
                state, text = "", str(item)
            m = _MSSQL_MSG_NUMBER_RE.search(state)
            if m and int(m.group(1)) in _MSSQL_MSG_SKIP:
                continue
            text = _MSSQL_MSG_PREFIX_RE.sub("", text).strip()
            if not text:
                continue
            out.append({"severity": "INFO",
                        "text": query_safety.mask_password_literals(text)[:_MAX_NOTICE_CHARS]})
    except Exception:   # pragma: no cover - defensive
        log.debug("could not read the SQL Server messages", exc_info=True)
    return out


def _add_mssql_messages(res, cur) -> None:
    """Append the messages of `cur` to the notices of `res`, up to
    _MAX_NOTICES. A result without a notices list is left alone."""
    notices = getattr(res, "notices", None)
    if not isinstance(notices, list):
        return
    notices.extend(_mssql_messages(cur)[:max(0, _MAX_NOTICES - len(notices))])


def _rows_affected_note(n: int) -> dict:
    """The Messages line for a row count that is not the statement's own,
    in the words SQL Server Management Studio uses."""
    return {"severity": "INFO",
            "text": f"({n} row{'' if n == 1 else 's'} affected)"}


def _more_mssql_results(cur, first: _StmtResult, stmt, *, request_id: int,
                        wants_result: bool, max_rows: int, max_csv_bytes: int,
                        requester_id: str | None, unmasked: bool,
                        result_format: str, target_id: int | None,
                        database: str | None) -> list[_StmtResult]:
    """Read every result that SQL Server sends after the first one.

    One statement can send several results. A trigger without SET NOCOUNT ON
    sends the row count of each statement it runs, and it can send rows too.
    The trigger's results arrive BEFORE the count of the statement that fired
    it: an UPDATE of 2 rows whose trigger inserts 6 audit rows sends 6, then 2
    (measured on SQL Server 2022).

    The executor used to read the first result only. Two defects came from
    that, both measured:

      - the request reported the trigger's count, not the statement's own;
      - an error after the first result was never read. A trigger that threw
        after its first insert finished as a success with a row count, and
        the server had rolled the statement back.

    Now:

      - the statement's row count is the LAST count the server sends. Each
        earlier count goes to Messages as "(N rows affected)";
      - each result set is a table of its own, masked like the first and
        with no masking exemption (see _write_result_set). The files of one
        statement share one size limit;
      - a write whose FIRST result was a set and that sent a count later got
        that set from a trigger (SET NOCOUNT ON, then SELECT). The set moves
        to result set 1 and the write keeps its own count. An OUTPUT clause
        sends one set and no count (measured), so it stays the result;
      - past `max_result_sets` tables, or past the size limit, a set is read
        and dropped, and Messages says how many. A dropped set never fails
        the request: the write is already done, and a request that says
        "failed" invites someone to run it again;
      - an error in a later result raises here. The request fails, and the
        caller closes the connection, which rolls the transaction back.

    Reads on THIS cursor, before the caller runs the next statement or
    commits: both would discard what is still unread. Returns the extra
    tables in order. `first` gets its row count and notices in place.
    """
    limit = max(1, cfg.get_int("max_result_sets", _DEFAULT_MAX_RESULT_SETS))
    extra: list[_StmtResult] = []
    counts: list[int] = [] if first.has_result_set else [first.rowcount]
    sets = 1 if first.has_result_set else 0
    dropped = 0
    used = _file_size(first.csv_path)
    full = first.truncated_size
    while cur.nextset():
        # PRINT output that came with this result.
        _add_mssql_messages(first, cur)
        if cur.description is None:
            rc = cur.rowcount
            if isinstance(rc, int) and rc >= 0:
                counts.append(rc)
            continue
        sets += 1
        if sets > limit or full:
            # nextset() skips the rows of this set. It is still read to its
            # end, so an error behind it is not lost.
            dropped += 1
            continue
        res = _StmtResult(index=first.index, leading=first.leading,
                          snippet=first.snippet, set_no=sets)
        res.has_result_set = True
        columns = [d[0] for d in cur.description]
        col_types, unknown = _column_types(cur.description)
        res.col_types = _apply_resolved_types(col_types, unknown, None)
        if not wants_result:
            extra.append(res)
            seen = 0
            for _r in cur:
                if seen >= max_rows:
                    res.truncated_rows = True
                    break
                seen += 1
            res.rowcount = seen
            continue
        path, written, t_size = _write_result_set(
            cur, columns, cur.description, stmt, res,
            request_id=request_id, max_rows=max_rows,
            max_bytes=max(max_csv_bytes - used, 0),
            suffix=f"_q{first.index}s{sets}", lineage=None,
            requester_id=requester_id, unmasked=unmasked,
            result_format=result_format, target_id=target_id,
            database=database, engine="mssql", exemptions=False)
        if t_size:
            path.unlink(missing_ok=True)
            dropped += 1
            full = True
            continue
        if written == 0:
            path.unlink(missing_ok=True)
        else:
            res.csv_path = path
            used += _file_size(path)
        extra.append(res)

    if (first.has_result_set and counts
            and first.leading.upper() in _MSSQL_WRITES):
        moved = _move_to_result_set_1(first)
        if moved.truncated_size:
            if moved.csv_path is not None:
                moved.csv_path.unlink(missing_ok=True)
            dropped += 1
            full = True
        else:
            extra.insert(0, moved)

    if counts:
        if first.has_result_set:
            earlier = counts
        else:
            first.rowcount = counts[-1]
            earlier = counts[:-1]
        for n in earlier:
            if len(first.notices) >= _MAX_NOTICES:
                break
            first.notices.append(_rows_affected_note(n))
    if dropped:
        log.info("request %s: statement %s sent %s more result sets than "
                 "QueryHub keeps", request_id, first.index, dropped)
        first.notices.append({
            "severity": "NOTICE",
            "text": (f"The statement sent {dropped} more result "
                     f"set{'' if dropped == 1 else 's'}. QueryHub keeps "
                     f"{limit} per statement." if not full else
                     f"The statement sent {dropped} more result "
                     f"set{'' if dropped == 1 else 's'} past the size "
                     f"limit. QueryHub did not keep "
                     f"{'it' if dropped == 1 else 'them'}."),
        })
    return extra


def _move_to_result_set_1(first: _StmtResult) -> _StmtResult:
    """Turn the first result set of a write into result set 1 of the same
    statement, and leave `first` as the write's own row-count result.

    The file is renamed to the result-set name (`_q<n>s1_`), so the web labels
    it as a set and not as the write's own result."""
    moved = dataclasses.replace(first, set_no=1, notices=[])
    if first.csv_path is not None:
        name = first.csv_path.name
        stem = f"_q{first.index}_"
        if stem in name:
            target = first.csv_path.with_name(
                name.replace(stem, f"_q{first.index}s1_", 1))
            first.csv_path.rename(target)
            moved.csv_path = target
            # The NULL sidecar goes with its CSV. Without it the exports
            # fall back to the old behaviour, so a failed rename is harmless.
            try:
                _nulls_path(first.csv_path).rename(_nulls_path(target))
            except OSError:
                pass
    first.has_result_set = False
    first.csv_path = None
    first.rowcount = 0
    first.truncated_rows = False
    first.truncated_size = False
    first.pii_masked = None
    first.pii_exempt = False
    first.col_types = None
    return moved


def _description_of(cur, description):
    """The column description for the result writers: the one the caller
    passed, else the one on `cur` when `cur` is a real cursor."""
    if description is not None:
        return description
    return getattr(cur, "description", None)


# The CSV cannot tell NULL from an empty string. So when a result has NULLs,
# the writer also keeps `<name>.csv.nulls`: the line `v1 <ncols>`, then one
# line `<row> <col>,<col>,...` per data row with NULLs (both 0-based). Only the
# JSON and SQL exports read it (result_export.null_mask). A missing sidecar
# means the old behaviour. The cleanup job deletes it with its CSV.
NULLS_SUFFIX = ".nulls"
_NULLS_CAP_BYTES = 20 * 1024 * 1024


def _nulls_path(path: Path) -> Path:
    return path.with_name(path.name + NULLS_SUFFIX)


class _NullSidecar:
    """Record the NULL cells of one CSV and write them next to it.

    The lines go to a temp file as the rows stream. `commit()` moves the temp
    file into place. Past `cap` bytes the sidecar is dropped, and the exports
    then use the old behaviour."""

    def __init__(self, csv_path: Path, ncols: int, cap: int):
        self.final = _nulls_path(csv_path)
        self.tmp = csv_path.with_name(csv_path.name + NULLS_SUFFIX + ".tmp")
        self.ncols = ncols
        self.cap = cap
        self.fh: IO[str] | None = None
        self.size = 0
        self.dead = cap <= 0
        # A sidecar from an older file of the same name must not apply here.
        try:
            self.final.unlink(missing_ok=True)
        except OSError:
            self.dead = True

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is not None:
            self.discard()
        return False

    def add(self, row_index: int, row) -> None:
        if self.dead:
            return
        cols = [i for i, v in enumerate(row) if v is None]
        if not cols:
            return
        line = f"{row_index} {','.join(map(str, cols))}\n"
        try:
            if self.fh is None:
                head = f"v1 {self.ncols}\n"
                self.fh = self.tmp.open("w", encoding="ascii", newline="")
                _own_only(self.tmp)
                self.fh.write(head)
                self.size = len(head)
            self.size += len(line)
            if self.size > self.cap:
                self.discard()
                return
            self.fh.write(line)
        except OSError:
            log.warning("could not write NULL sidecar %s", self.tmp, exc_info=True)
            self.discard()

    def commit(self) -> None:
        if self.dead or self.fh is None:
            return
        try:
            self.fh.close()
            self.fh = None
            os.replace(self.tmp, self.final)
        except OSError:
            log.warning("could not keep NULL sidecar %s", self.final, exc_info=True)
            self.discard()

    def discard(self) -> None:
        self.dead = True
        if self.fh is not None:
            try:
                self.fh.close()
            except OSError:
                pass
            self.fh = None
        try:
            self.tmp.unlink(missing_ok=True)
        except OSError:
            pass


def _stream_to_csv(
    request_id: int,
    columns: list[str],
    cur,
    max_rows: int,
    max_csv_bytes: int,
    suffix: str = "",
    pii_found: set | None = None,
    pii_cols: dict | None = None,
    pii_skip: set | None = None,
    description=None,
) -> tuple[Path, int, bool, bool]:
    """Stream rows from `cur` into a CSV file, capping by row count and
    cumulative byte size. Returns (path, rows_written, truncated_rows,
    truncated_size). When truncated_size is True the caller should delete
    the file and report the failure — the file contains a partial result
    and shouldn't be sent to the user.

    `suffix` is appended to the filename stem (e.g. "_q2") for
    multi-statement requests so each statement gets its own CSV.

    Each row is serialized via `csv.writer` to count bytes accurately
    (handles quoting / escaping). The file handle is held open for the
    duration of cursor iteration; we don't accumulate rows in memory."""
    CSV_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = CSV_DIR / f"req_{request_id}{suffix}_{ts}.csv"

    rows_written = 0
    truncated_rows = False
    truncated_size = False
    bytes_written = 0

    # `csv.writer` stringifies with `str()`, which prints six sub-second digits
    # for any datetime that has a non-zero microsecond — padding a SQL Server
    # DATETIME's three real digits out to `…36.520000`. This is the one seam that
    # fixes every reader (Slack CSV, Copy CSV, the web grid, which all read this
    # file). None when no column in the result needs it, which is the usual case.
    # `cur` is often not the cursor. A streamed Postgres read hands over the
    # row iterator from `cur.stream()`, and an iterator has no `description`.
    # So the caller passes the description, and without it no column got its
    # format: measured 2026-11-14, a bytea still arrived as `b'...'` text.
    fmt_row = cell_format.row_formatter(_description_of(cur, description))

    nulls_cap = min(max_csv_bytes // 4, _NULLS_CAP_BYTES)
    with path.open("w", newline="", encoding="utf-8") as fh, \
            _NullSidecar(path, len(columns), nulls_cap) as nulls:
        _own_only(path)

        header_buf = io.StringIO()
        # The header is guarded like every data cell: a column alias is text
        # the requester chose, and `AS "=HYPERLINK(...)"` would otherwise
        # open as a live formula in the spreadsheet of whoever reads the file.
        csv.writer(header_buf).writerow([_neutralize_formula(c) for c in columns])
        header_text = header_buf.getvalue()
        if len(header_text.encode("utf-8")) > max_csv_bytes:
            # Pathological wide schema (e.g. 10000 columns). Header alone
            # blows the cap.
            truncated_size = True
            return path, 0, False, True
        fh.write(header_text)
        bytes_written += len(header_text.encode("utf-8"))

        for r in cur:
            if rows_written >= max_rows:
                truncated_rows = True
                break
            if pii_found is not None:
                r = pii.mask_row(r, pii_found, pii_cols, skip_cols=pii_skip)
            if fmt_row is not None:
                r = fmt_row(r)
            r = [_neutralize_formula(v) for v in r]
            row_buf = io.StringIO()
            csv.writer(row_buf).writerow(r)
            row_text = row_buf.getvalue()
            row_bytes = len(row_text.encode("utf-8"))
            if bytes_written + row_bytes > max_csv_bytes:
                truncated_size = True
                break
            fh.write(row_text)
            bytes_written += row_bytes
            nulls.add(rows_written, r)
            rows_written += 1

    # The caller deletes a size-truncated CSV, so it gets no sidecar.
    if truncated_size:
        nulls.discard()
    else:
        nulls.commit()
    return path, rows_written, truncated_rows, truncated_size


def _stream_to_xlsx(
    request_id: int,
    columns: list[str],
    cur,
    max_rows: int,
    max_csv_bytes: int,
    suffix: str = "",
    pii_found: set | None = None,
    pii_cols: dict | None = None,
    pii_skip: set | None = None,
    description=None,
) -> tuple[Path, int, bool, bool]:
    """XLSX counterpart of `_stream_to_csv`. Uses openpyxl's
    write-only Workbook so rows stream to disk without accumulating
    in memory — same memory profile as the CSV path. The size cap
    is checked against the file on disk after each row; xlsx is a
    ZIP archive so the on-disk size grows in spurts, which makes
    early-truncation slightly approximate but never overshoots
    by more than one row's compressed payload."""
    from openpyxl import Workbook  # local import: heavy dep, only for xlsx path

    CSV_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = CSV_DIR / f"req_{request_id}{suffix}_{ts}.xlsx"

    wb = Workbook(write_only=True)
    ws = wb.create_sheet(title="result")
    ws.append([_xlsx_cell(c) for c in columns])   # guarded like the rows below

    rows_written = 0
    truncated_rows = False
    truncated_size = False
    # A write-only workbook FINALIZES on the first `wb.save()` — appending
    # afterwards raises (StopIteration), so we must save exactly once, at the
    # end. Size is bounded by an uncompressed cell-text estimate as we stream
    # (XLSX is zip-compressed, so the file on disk is smaller — this errs on
    # the safe side and never overshoots the cap).
    est_bytes = sum(len(str(c)) for c in columns)

    # XLSX is a SEPARATE writer from the CSV one, so it needs the same
    # sub-second trim. It matters less here and for a different reason: a
    # `datetime` is handed to openpyxl NATIVELY (see _xlsx_cell), which is
    # better than any string we could produce — Excel holds the real value and
    # formats it. But a `time` has no native mapping, falls through to str(),
    # and so carried the same padded six digits the CSV path used to.
    fmt_row = cell_format.row_formatter(_description_of(cur, description),
                                        skip_types=(datetime,))

    for r in cur:
        if rows_written >= max_rows:
            truncated_rows = True
            break
        if pii_found is not None:
            r = pii.mask_row(r, pii_found, pii_cols, skip_cols=pii_skip)
        if fmt_row is not None:
            r = fmt_row(r)
        # Convert non-primitive values to str + neutralize formula injection
        # so openpyxl never raises and never emits a live formula cell.
        cells = [_xlsx_cell(v) for v in r]
        est_bytes += sum(len(str(c)) for c in cells if c is not None)
        if est_bytes > max_csv_bytes:
            truncated_size = True
            break
        ws.append(cells)
        rows_written += 1

    wb.save(path)   # write_only: exactly one finalize
    _own_only(path)
    return path, rows_written, truncated_rows, truncated_size


def _own_only(path: Path) -> None:
    """Restrict a result artifact to the service account (0600).

    Query results are the actual rows a DBA approved for one requester, and they
    sit on disk for `results_ttl_hours`. The default umask left them 0644, so any
    local account on the host could read every delivered result. Best-effort: a
    filesystem that does not support chmod must not fail the query whose result
    was already produced."""
    try:
        path.chmod(0o600)
    except OSError:
        log.warning("could not restrict permissions on %s", path, exc_info=True)


def _neutralize_formula(v):
    """CSV/spreadsheet formula-injection guard (OWASP): a *text* cell a
    spreadsheet could execute as a formula — one starting with '=', '+',
    '-', '@', a tab or a carriage return — is prefixed with a single quote
    so it is shown literally instead of evaluated. Non-strings (numbers,
    dates) pass through untouched. Applied AFTER PII masking, on both the
    CSV and XLSX export paths."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


def _xlsx_cell(v):
    """Coerce a DB row value to something openpyxl can write directly, with
    formula injection neutralized. Numbers / datetime pass through; strings
    (and stringified non-primitives) are guarded so a leading '=' is stored
    as literal text, never an openpyxl formula."""
    if v is None:
        return None
    if isinstance(v, (int, float, bool, datetime)):
        return v
    return _neutralize_formula(v if isinstance(v, str) else str(v))


def _complete_no_result(
    client: WebClient,
    request: dict,
    rowcount: int,
    truncated: bool = False,
    elapsed: float | None = None,
    had_result_set: bool = False,
    replica: dict | None = None,
) -> None:
    """Final state for a request that produced no CSV. Two shapes:
      - had_result_set=False: DML without RETURNING. Uses "affected".
      - had_result_set=True:  SELECT or DML+RETURNING with 0 rows
        (caller dropped the empty CSV). Uses "returned" and explains
        why no file is attached when the user asked for a CSV."""
    with db.transaction() as cur:
        cur.execute(
            "UPDATE requests SET status = 'completed', completed_at = NOW(), "
            " row_count = %s, truncated = %s WHERE id = %s",
            (rowcount, truncated, request["id"]),
        )
        audit.log_in(cur, request["id"], None, None, "completed",
                     {"row_count": rowcount, "truncated": truncated,
                      "elapsed_sec": round(elapsed, 3) if elapsed is not None else None})
    _refresh_catalog_after_ddl(request)

    rc_str = _fmt_count(rowcount)
    rs = "row" if rowcount == 1 else "rows"
    verb = "returned" if had_result_set else "affected"
    dur = f", {_fmt_duration(elapsed)}" if elapsed is not None else ""
    trunc_admin = ", truncated to max_rows" if truncated else ""
    trunc_user = ""
    if truncated:
        cap = row_limits.effective_caps(request["requester_slack_id"])[0]
        trunc_user = f" (showing first {_fmt_count(cap)} — result was larger)"

    # A read that matched nothing. Make clear no file is coming: an empty
    # result never ships a header-only CSV/XLSX even when one was requested
    # (the file is dropped in _execute_main_statement).
    no_result = had_result_set and rowcount == 0
    empty_csv_note = ("\n_No file: the query matched no rows._"
                      if no_result and request.get("wants_result") else "")
    # `3 rows affected` for a write. A read gives the count alone.
    counted = f"{rc_str} {rs}" + ("" if had_result_set else f" {verb}")

    if request.get("bundle_id"):
        # Bundle item — bundle summary DM will land once every item is
        # terminal. Just refresh the admin bundle DM in place.
        notifications.update_bundle_admin_dms(client, request["bundle_id"])
        return

    notifications.update_all_admin_messages(
        client, request,
        _decided_line(request, ":white_check_mark:",
                      f"executed: {counted}{trunc_admin}{dur}"),
    )
    if _deliver_result_to_requester(request):
        notifications.dm_requester(
            client, request["requester_slack_id"],
            notifications.requester_result_md(
                request, f"{counted}{trunc_user}{dur}")
            + empty_csv_note
            + _replica_hint(replica),
        )
        notifications.favorite_followup(client, request["requester_slack_id"], request["id"])
        ratings.maybe_prompt(client, request)


def _refresh_catalog_after_ddl(request: dict) -> None:
    """Start a schema catalog refresh of the request's target and database
    when the request ran at the DDL tier. Call it only after the 'completed'
    row is committed. It returns at once and never raises: the refresh runs
    in a daemon thread, and schema_catalog.refresh_after_ddl decides."""
    try:
        schema_catalog.refresh_after_ddl(
            request["id"], request.get("executed_tier"),
            request.get("target_server_id"), request.get("database_name"),
            # The text decides what else to read: the database list after a
            # CREATE / DROP DATABASE, other databases a ClickHouse DDL names.
            query=request.get("query"))
    except Exception:  # noqa: BLE001 — a finished request must stay finished
        log.warning("request %s: catalog refresh after DDL not started",
                    request.get("id"))


def _replica_hint(replica: dict | None) -> str:
    """One line for the result DM when a read replica ran the request."""
    if not replica:
        return ""
    return f"\n:information_source: _{replicas.served_note(replica.get('lag_s'))}_"


def _pii_hint(masked: list | None, exempted: bool = False) -> str:
    """One-line note for the result DM telling the requester their output
    was PII-masked (and/or that a public-data exemption lifted masking).
    Empty string when neither applies."""
    parts = []
    if masked:
        label = ", ".join(masked)
        parts.append(f"\n:lock: _Output PII-masked ({label}). Matching values "
                     f"are partly hidden in the result file._")
    if exempted:
        parts.append("\n:unlock: _PII masking skipped for all or part of this "
                     "result, because of a public-data exemption._")
    return "".join(parts)


def _complete_with_csv(
    client: WebClient,
    request: dict,
    csv_path: Path,
    row_count: int,
    truncated: bool,
    elapsed: float | None = None,
    pii_masked: list | None = None,
    pii_exempt: bool = False,
    col_types: dict | None = None,
    replica: dict | None = None,
) -> None:
    with db.transaction() as cur:
        cur.execute(
            "UPDATE requests SET status = 'completed', completed_at = NOW(), "
            " row_count = %s, truncated = %s, csv_file_path = %s, "
            " result_column_types = %s WHERE id = %s",
            (row_count, truncated, str(csv_path),
             json.dumps(col_types) if col_types else None, request["id"]),
        )
        audit.log_in(cur, request["id"], None, None, "completed", {
            "row_count": row_count, "truncated": truncated, "csv": str(csv_path),
            "elapsed_sec": round(elapsed, 3) if elapsed is not None else None,
            "pii_masked": pii_masked,
        })
    _refresh_catalog_after_ddl(request)

    rc_str = _fmt_count(row_count)
    rs = "row" if row_count == 1 else "rows"
    dur = f", {_fmt_duration(elapsed)}" if elapsed is not None else ""
    trunc_note = ""
    if truncated:
        cap = row_limits.effective_caps(request["requester_slack_id"])[0]
        trunc_note = f" (showing first {_fmt_count(cap)} — result was larger)"

    if request.get("bundle_id"):
        # Bundle item — defer the CSV upload until the bundle finishes
        # so the requester gets a single summary DM with every result
        # attached (instead of N drip messages). The local csv_path is
        # already stored in `requests.csv_file_path`; the aggregator
        # uploads from there.
        notifications.update_bundle_admin_dms(client, request["bundle_id"])
        return

    deliver = _deliver_result_to_requester(request)
    requester = request["requester_slack_id"]
    if deliver:
        opened = client.conversations_open(users=requester)
        channel = opened["channel"]["id"]
        note = (
            notifications.requester_result_md(
                request, f"{rc_str} {rs}{trunc_note}{dur}")
            + _pii_hint(pii_masked, pii_exempt)
            + _replica_hint(replica)
        )
        upload_resp = _upload_with_retry(
            client,
            channel=channel,
            file=str(csv_path),
            filename=csv_path.name,
            title=f"Request #{request['id']} result",
            initial_comment=note,
        )
        # Store the Slack file ID so the cleanup timer can files.delete it later.
        # files_upload_v2 returns either {"files":[{"id":...}]} or {"file":{"id":...}}
        # depending on slack-sdk version; handle both.
        file_id: str | None = None
        if upload_resp.get("files"):
            file_id = upload_resp["files"][0].get("id")
        elif upload_resp.get("file"):
            file_id = upload_resp["file"].get("id")
        if file_id:
            db.execute(
                "UPDATE requests SET slack_file_id = %s WHERE id = %s",
                (file_id, request["id"]),
            )

    notifications.update_all_admin_messages(
        client, request,
        _decided_line(request, ":white_check_mark:",
                      f"executed: {rc_str} {rs}"
                      f"{', truncated to max_rows' if truncated else ''}"
                      f"{dur}"),
    )
    if deliver:
        notifications.favorite_followup(client, request["requester_slack_id"], request["id"])
        ratings.maybe_prompt(client, request)


# Slack caps a section's text at 3000 chars; leave room for the ``` fences.
_PLAN_CHUNK_CHARS = 2800


def _plan_code_blocks(plan_text: str) -> list[dict]:
    """Wrap plan text in one or more fenced-code section blocks, each under
    Slack's per-section text limit, splitting on line boundaries (and
    hard-slicing any single line that is itself too long)."""
    if not plan_text:
        plan_text = "(empty plan)"
    chunks: list[str] = []
    buf: list[str] = []
    buf_len = 0

    def flush():
        nonlocal buf, buf_len
        if buf:
            chunks.append("\n".join(buf))
            buf = []
            buf_len = 0

    for line in plan_text.split("\n"):
        while len(line) > _PLAN_CHUNK_CHARS:
            flush()
            chunks.append(line[:_PLAN_CHUNK_CHARS])
            line = line[_PLAN_CHUNK_CHARS:]
        if buf_len + len(line) + 1 > _PLAN_CHUNK_CHARS:
            flush()
        buf.append(line)
        buf_len += len(line) + 1
    flush()

    return [
        {"type": "section",
         "text": {"type": "mrkdwn", "text": f"```\n{c}\n```"}}
        for c in chunks
    ]


def _complete_with_plan(
    client: WebClient,
    request: dict,
    plan_text: str,
    truncated: bool,
    elapsed: float | None = None,
    csv_path: Path | None = None,
    line_count: int | None = None,
    replica: dict | None = None,
) -> None:
    """Deliver an EXPLAIN plan as fenced code block(s) in Slack — the plan is
    text and a code block preserves the tree indentation — while `csv_path`
    records the same plan as a stored result.

    The file is what a non-Slack transport reads. This path used to record no
    `csv_file_path` at all, so the web UI had nothing to fetch: the request
    completed, the header showed a row count, and the plan was gone (measured:
    ten requests, two people). `line_count` is the plan's real length; without
    it the count is read back off the possibly-clipped code block.
    """
    if line_count is None:
        line_count = (plan_text.count("\n") + 1) if plan_text else 0
    with db.transaction() as cur:
        cur.execute(
            "UPDATE requests SET status = 'completed', completed_at = NOW(), "
            " row_count = %s, truncated = %s, csv_file_path = %s WHERE id = %s",
            (line_count, truncated,
             str(csv_path) if csv_path is not None else None, request["id"]),
        )
        audit.log_in(cur, request["id"], None, None, "completed", {
            "explain_plan_lines": line_count, "truncated": truncated,
            "elapsed_sec": round(elapsed, 3) if elapsed is not None else None,
            "delivery": "code_block+file" if csv_path else "code_block",
            "csv": str(csv_path) if csv_path is not None else None,
        })
    _refresh_catalog_after_ddl(request)

    dur = f", {_fmt_duration(elapsed)}" if elapsed is not None else ""
    note = (
        notifications.requester_result_md(
            request, f"query plan{dur}", with_query=False)
        + _replica_hint(replica)
    )

    if request.get("bundle_id"):
        notifications.update_bundle_admin_dms(client, request["bundle_id"])
        return

    blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": note}}]
    blocks += _plan_code_blocks(plan_text)
    if truncated:
        blocks.append({
            "type": "context",
            "elements": [{
                "type": "mrkdwn",
                "text": (":scissors: _Plan truncated to fit Slack. To see more, "
                         "raise `bot_config.explain_max_chars` or narrow the "
                         "query._"),
            }],
        })

    deliver = _deliver_result_to_requester(request)
    if deliver:
        notifications.dm_requester(
            client, request["requester_slack_id"],
            f"SQL request {request['id']} executed: query plan.",
            blocks=blocks,
        )
    notifications.update_all_admin_messages(
        client, request,
        _decided_line(request, ":white_check_mark:",
                      f"executed: query plan{dur}"),
    )
    if deliver:
        notifications.favorite_followup(client, request["requester_slack_id"], request["id"])
        ratings.maybe_prompt(client, request)


def _run_shape(stmt_results: list) -> str:
    """`3 statements`, or `1 statement, 3 result sets` when a statement sent
    more than one table (SQL Server, see _more_mssql_results)."""
    n = len({r.index for r in stmt_results})
    text = f"{n} statement{'' if n == 1 else 's'}"
    more = sum(1 for r in stmt_results if r.set_no)
    if more:
        text += f", {more} more result set{'' if more == 1 else 's'}"
    return text


def _complete_multi(
    client: WebClient,
    request: dict,
    stmt_results: list,
    elapsed: float | None = None,
    pii_masked: list | None = None,
    replica: dict | None = None,
) -> None:
    """Finalize a multi-statement request. Builds a per-statement summary,
    zips any CSVs into one archive (if 2+) or uploads the single CSV as-is,
    and posts the user DM + admin update. Updates `requests` row with the
    sum of rowcounts and a single csv path (the zip / sole csv) for the
    cleanup job."""
    request_id = request["id"]
    csvs = [r for r in stmt_results if r.csv_path is not None]
    total_rows = sum(r.rowcount for r in stmt_results)
    n_statements = len({r.index for r in stmt_results})
    shape = _run_shape(stmt_results)
    any_truncated = any(r.truncated_rows for r in stmt_results)

    # Build the upload artifact: zip if 2+ csvs, plain csv if 1, none if 0.
    upload_path: Path | None = None
    if len(csvs) >= 2:
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        zip_path = CSV_DIR / f"req_{request_id}_results_{ts}.zip"
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            _own_only(zip_path)
            for r in csvs:
                zf.write(r.csv_path, arcname=r.csv_path.name)
        # Drop the source CSVs now that they are inside the zip.
        for r in csvs:
            r.csv_path.unlink(missing_ok=True)
        upload_path = zip_path
    elif len(csvs) == 1:
        upload_path = csvs[0].csv_path

    # Column types only when a SINGLE csv is the artifact. A zip of several
    # per-statement files is not pageable in the grid (/rows refuses anything
    # but .csv), so there is no header to annotate and no single statement whose
    # types would even be the right answer.
    multi_col_types = csvs[0].col_types if len(csvs) == 1 else None

    with db.transaction() as cur:
        cur.execute(
            "UPDATE requests SET status = 'completed', completed_at = NOW(), "
            " row_count = %s, truncated = %s, "
            " csv_file_path = %s, result_column_types = %s WHERE id = %s",
            (total_rows, any_truncated,
             str(upload_path) if upload_path else None,
             json.dumps(multi_col_types) if multi_col_types else None,
             request_id),
        )
        audit.log_in(cur, request_id, None, None, "completed", {
            "n_statements": n_statements,
            # Every result, a later result set of a statement included.
            "n_results": len(stmt_results),
            "total_rows": total_rows,
            "truncated": any_truncated,
            "csv": str(upload_path) if upload_path else None,
            "elapsed_sec": round(elapsed, 3) if elapsed is not None else None,
            "pii_masked": pii_masked,
            "per_statement": [
                {"i": r.index, "leading": r.leading,
                 "rows": r.rowcount, "truncated": r.truncated_rows,
                 "csv": str(r.csv_path) if r.csv_path else None,
                 **({"set": r.set_no} if r.set_no else {})}
                for r in stmt_results
            ],
        })
    _refresh_catalog_after_ddl(request)

    dur = f", {_fmt_duration(elapsed)}" if elapsed is not None else ""
    cap = row_limits.effective_caps(request["requester_slack_id"])[0]
    summary_lines = []
    for r in stmt_results:
        rc = _fmt_count(r.rowcount)
        rs = "row" if r.rowcount == 1 else "rows"
        suffix_bits: list[str] = []
        if r.truncated_rows:
            suffix_bits.append(f"showing first {_fmt_count(cap)} — result was larger")
        if r.csv_path is not None:
            suffix_bits.append("→ csv")
        suffix = f" ({', '.join(suffix_bits)})" if suffix_bits else ""
        where = (f"Statement {r.index}, result set {r.set_no}" if r.set_no
                 else f"Statement {r.index}")
        summary_lines.append(f"  • {where} ({r.leading}): {rc} {rs}{suffix}")
    summary = "\n".join(summary_lines)

    if request.get("bundle_id"):
        # Bundle item — defer upload and per-item DM; the bundle
        # aggregator will collect everything and send a single summary.
        notifications.update_bundle_admin_dms(client, request["bundle_id"])
        return

    requester = request["requester_slack_id"]
    note_header = (
        notifications.requester_result_md(
            request, f"{shape}{dur}", with_query=False)
        + f"\n{summary}"
        + _pii_hint(pii_masked, any(r.pii_exempt for r in stmt_results))
        + _replica_hint(replica)
    )

    deliver = _deliver_result_to_requester(request)
    if deliver and upload_path is not None:
        opened = client.conversations_open(users=requester)
        channel = opened["channel"]["id"]
        upload_resp = _upload_with_retry(
            client,
            channel=channel,
            file=str(upload_path),
            filename=upload_path.name,
            title=f"Request #{request_id} results",
            initial_comment=note_header,
        )
        file_id: str | None = None
        if upload_resp.get("files"):
            file_id = upload_resp["files"][0].get("id")
        elif upload_resp.get("file"):
            file_id = upload_resp["file"].get("id")
        if file_id:
            db.execute(
                "UPDATE requests SET slack_file_id = %s WHERE id = %s",
                (file_id, request_id),
            )
    elif deliver:
        # No CSVs (all DML/DDL without RETURNING). Plain DM.
        notifications.dm_requester(client, requester, note_header)

    notifications.update_all_admin_messages(
        client, request,
        _decided_line(request, ":white_check_mark:",
                      f"executed: {shape}, {_fmt_count(total_rows)} "
                      f"rows total{dur}"),
    )
    if deliver:
        ratings.maybe_prompt(client, request)


def _ddl_privilege_reason(error: Exception, request: dict,
                          assume_role: str | None) -> str:
    """The reason text for a DDL run that PostgreSQL refused with 42501.

    One case gets a clear next step. An elevated run entered the super role,
    and then a `SET ROLE <owner>` in the script failed: the super role has no
    grant on that owner. The scrubbed error hides the role name, so the text
    names it here. Only a super-admin and a Jr DBA run elevated, so the name
    goes to nobody who could not read it from the catalog."""
    said = errors.scrub(error, query=request.get("query"))
    if not assume_role or not (request.get("_jr_elevated") or _super_role_for(
            request["requester_slack_id"], request["target_server_id"], "ddl")):
        return said
    role = owner_roles.set_role_denied(str(error))
    if not role:
        return said
    return f"{said}. {owner_roles.owner_grant_hint(role, assume_role)}"


def _escalate_to_dba(client: WebClient, request: dict, pg_error: str) -> None:
    """Move a DDL request to 'awaiting_dba_manual'. Notifies the admin
    DMs (with [Mark completed] / [Mark failed] buttons) and the
    requester. From here, only an admin click finalizes the request."""
    pg_error = _script_note(request) + pg_error
    _store_db_clock(request["id"])
    with db.transaction() as cur:
        cur.execute(
            "UPDATE requests SET status = 'awaiting_dba_manual', "
            "       error_message = %s WHERE id = %s",
            (f"requires DBA manual execution — {pg_error}", request["id"]),
        )
        audit.log_in(cur, request["id"], None, None, "escalated_to_dba",
                     {"pg_error": pg_error})

    status_line = (
        f":construction: {_approved_by(request)}{_fmt_approve_ts(request)}  ·  *DDL needs DBA "
        f"manual execution*. Run the query outside QueryHub with elevated "
        f"credentials. Then close the request with the buttons below.\n"
        f"_Reason: {pg_error}_"
    )
    if request.get("bundle_id"):
        # Bundle item — refresh the bundle DM (item card flips to
        # "awaiting manual DBA execution").
        notifications.update_bundle_admin_dms(client, request["bundle_id"])
    else:
        notifications.update_all_admin_messages(
            client, request, status_line, dba_manual=True)
    if not notifications.has_admin_dms(request):
        # Auto-approved: no approval DM exists for the buttons to go on, and
        # without them nothing can ever close this request.
        notifications.post_dba_manual_dms(client, request, status_line)
    if request.get("bundle_id"):
        # No per-item DM to requester — bundle summary will cover it once
        # the DBA closes the item.
        return
    if _deliver_result_to_requester(request):
        notifications.dm_requester(
            client, request["requester_slack_id"],
            f":construction: *SQL query `#{request['id']}` needs DBA-level "
            f"execution*. Your DDL affects an object that the QueryHub DDL "
            f"role cannot change directly. QueryHub told the DBA team, and the "
            f"DBA team will run it outside QueryHub. You will get a message "
            f"when it completes.\n"
            + notifications.request_context_md(request),
        )


def _alert_admins_size_cap(client: WebClient, request: dict, max_mb: int, *,
                           applied: bool = False) -> None:
    """DM the admins when a result was too big for a Slack file (hit the
    size cap). The requester already got the failure DM via _fail; this is
    the operator heads-up to consider a bigger ceiling / row-size override /
    an S3 export. Best-effort — never raises into the exec path."""
    try:
        t = targets.get(request["target_server_id"])
        alias = t.alias if t else str(request["target_server_id"])
        outcome = ("the change was applied, but the result was not "
                   "delivered" if applied else "the request failed")
        text = (
            f":warning: SQL request `#{request['id']}` from "
            f"<@{request['requester_slack_id']}> hit the *{max_mb} MB* "
            f"result-size limit on `{alias}/{request['database_name']}`. The "
            f"result was too large for a Slack file, so {outcome}. "
            f"Options: raise `bot_config.csv_size_mb_ceiling`, grant a row or "
            f"size override, or use an S3 export."
        )
        for admin in admins.list_active():
            try:
                notifications.dm_requester(client, admin["slack_user_id"], text)
            except Exception:
                log.exception("size-cap alert DM failed for admin %s",
                              admin["slack_user_id"])
    except Exception:
        log.exception("size-cap admin alert failed for request %s", request["id"])


def _cancel_stopper(request_id: int) -> dict | None:
    """Who asked to stop this request: {"by_id", "by_name"}, or None when
    nobody did. A failed read gives None, so the error keeps its old wording.
    `_cancel_requested` decides whether there was an ask, as it does for the
    engines that poll for a Stop."""
    try:
        if not _cancel_requested(request_id):
            return None
        row = db.fetch_one(
            "SELECT r.cancel_requested_by AS by_id, "
            "       (SELECT a.actor_name FROM audit_log a "
            "         WHERE a.request_id = r.id AND a.action = 'cancel_requested' "
            "         ORDER BY a.id DESC LIMIT 1) AS by_name "
            "  FROM requests r WHERE r.id = %s",
            (request_id,))
    except Exception:
        log.warning("Request %s: could not read the cancel request", request_id,
                    exc_info=True)
        return None
    return {"by_id": (row or {}).get("by_id"), "by_name": (row or {}).get("by_name")}


def _fail_stopped(client: WebClient, request: dict, stopper: dict) -> None:
    """Fail a request that a person or the runaway watchdog stopped, with the
    stop's own note and audit action (cancellation.stop_reason)."""
    action, note = cancellation.stop_reason(stopper.get("by_id"), stopper.get("by_name"))
    _fail(client, request, note, stopped=(action, stopper.get("by_id"), stopper.get("by_name")))


def _fail(client: WebClient, request: dict, message: str, *,
          stopped: tuple[str, str | None, str | None] | None = None) -> None:
    """Mark the request failed, write its audit row and tell people.

    `stopped` is (action, actor id, actor name) for a request that was stopped
    while it ran. `cancellation` writes the same action when it marks the row
    first, so the row is written only when it is not there yet."""
    message = _script_note(request) + message
    _store_db_clock(request["id"])
    with db.transaction() as cur:
        cur.execute(
            "UPDATE requests SET status = 'failed', completed_at = NOW(), "
            " error_message = %s "
            " WHERE id = %s "
            "   AND status NOT IN ('completed', 'rejected', 'cancelled')",
            (message, request["id"]),
        )
        if cur.rowcount == 0:
            # Compare-and-set: the row already reached a terminal
            # success / closed state (it completed and only Slack delivery
            # failed, or an admin already closed it). Don't clobber it to
            # 'failed' or DM a misleading failure notice — just record the
            # swallowed error for forensics.
            audit.log_in(cur, request["id"], "SYSTEM", "fail guard",
                         "fail_suppressed", {"error": message})
            log.warning("Request %s: _fail suppressed — already terminal.",
                        request["id"])
            return
        if stopped is None:
            audit.log_in(cur, request["id"], None, None, "failed",
                         {"error": message})
        else:
            action, actor, actor_name = stopped
            cur.execute(
                "SELECT 1 FROM audit_log WHERE request_id = %s AND action = %s "
                "LIMIT 1", (request["id"], action))
            if cur.fetchone() is None:
                audit.log_in(cur, request["id"], actor, actor_name, action,
                             {"note": message})

    if request.get("bundle_id"):
        notifications.update_bundle_admin_dms(client, request["bundle_id"])
        return

    notifications.update_all_admin_messages(
        client, request,
        f":warning: {_approved_by(request)}{_fmt_approve_ts(request)}  ·  "
        # `message` is already Slack mrkdwn (it carries its own code spans /
        # italics, e.g. the `_Postgres said:_` footer). Don't wrap it in a code
        # span — that both nests backticks (garbled render) and the old 200-char
        # cap sliced mid-word ("said" -> "sai`"). Emit it as-is, bounded.
        f"execution failed: {message[:2900]}",
    )
    if _deliver_result_to_requester(request):
        fail_text = (
            f":warning: *SQL query `#{request['id']}` failed*\n"
            + notifications.request_context_with_query_md(request)
            + f"\n*Error:*\n```{message}```"
        )
        notifications.dm_requester(
            client, request["requester_slack_id"], fail_text,
            blocks=notifications.resubmit_blocks(fail_text, request["id"]),
        )
        ratings.maybe_prompt(client, request)


def _complete_with_delivery_warning(
    client: WebClient, request: dict, message: str
) -> None:
    """Close a request whose mutation committed but whose result delivery or
    finalization then failed. The change IS applied, so record the
    row 'completed' — never 'failed', which would imply nothing happened and
    could prompt a duplicate re-run — and warn the requester that the change
    went through but the result could not be delivered."""
    _store_db_clock(request["id"])
    with db.transaction() as cur:
        cur.execute(
            "UPDATE requests SET status = 'completed', completed_at = NOW(), "
            " error_message = %s "
            " WHERE id = %s AND status = 'executing'",
            (f"Change applied. Result delivery failed: {message}", request["id"]),
        )
        if cur.rowcount == 0:
            audit.log_in(cur, request["id"], "SYSTEM", "delivery guard",
                         "delivery_failed",
                         {"error": message, "note": "row not in 'executing'"})
            return
        audit.log_in(cur, request["id"], "SYSTEM", "delivery guard",
                     "completed_delivery_failed", {"error": message})
    # The change is applied, so a DDL changed the schema all the same.
    _refresh_catalog_after_ddl(request)

    # Notifications are best-effort: the delivery failure that brought us here
    # may well be Slack itself. The row is already 'completed', so a DM error
    # here doesn't change the outcome.
    try:
        if request.get("bundle_id"):
            notifications.update_bundle_admin_dms(client, request["bundle_id"])
        else:
            notifications.update_all_admin_messages(
                client, request,
                f":warning: {_approved_by(request)}"
                f"{_fmt_approve_ts(request)}  ·  change applied, but result "
                f"delivery failed: {message[:2900]}")
        if _deliver_result_to_requester(request):
            notifications.dm_requester(
                client, request["requester_slack_id"],
                f":warning: *SQL query `#{request['id']}` was applied*, but "
                f"QueryHub could not deliver the result:\n```{message}```\n"
                f"Your change is in effect. Do *not* run it again, unless you "
                f"want to apply it a second time.")
    except Exception:
        log.exception("Request %s: delivery-warning notification failed "
                      "(row already completed)", request["id"])


def reconcile_orphaned_executing() -> int:
    """Sweep lease-expired 'executing' rows to 'failed'. A request left in
    'executing' past its lease is orphaned: the process that ran it died
    (restart / crash / host migration) before it could write completed/failed,
    and a query can't outlive its connection — so nothing is actually running.
    Called both at boot and periodically from the scheduler loop, so orphans
    are cleaned within ~one tick of the lease expiring without needing a
    restart. Safe to call anytime (no-op when nothing is stuck). Returns the
    number reconciled. The status change fires the bundle-status trigger, so
    bundle rollups stay correct."""
    lease = cfg.get_int("execution_lease_sec", 900)
    # Only lease-expired rows are orphaned. A query that
    # started less than `execution_lease_sec` ago may still be running in a
    # LIVE sibling process — QueryHub Web and the bot run separate executors
    # against the same control DB — so failing a recent 'executing' row on
    # this process's boot / sweep would kill a healthy cross-process query.
    # The lease sits well above the max query lifetime (statement_timeout +
    # result streaming), so anything older is genuinely dead: its connection,
    # and therefore its query, cannot have survived.
    stuck = db.fetch_all(
        "SELECT id, requester_slack_id, executed_at IS NULL AS not_started "
        "  FROM requests WHERE status = 'executing' "
        "   AND (executed_at IS NULL "
        "        OR executed_at < NOW() - make_interval(secs => %s))",
        (lease,))
    if not stuck:
        return 0
    note = ("Orphaned: the process that ran this query stopped (restart, crash "
            "or migration) before the query finished. If you still need it, "
            "submit it again.")
    # A super-admin request may run up to `super_admin_timeout_max_sec`: its
    # lease grows by the same extra time (long_run), so a live long query is
    # not called an orphan.
    from . import long_run
    extra = long_run.ExtraCache()
    n = 0
    with db.transaction() as cur:
        for r in stuck:
            row_lease = lease + (0 if r.get("not_started")
                                 else extra(r.get("requester_slack_id")))
            cur.execute(
                "UPDATE requests SET status = 'failed', completed_at = NOW(), "
                "       error_message = COALESCE(error_message, %s) "
                " WHERE id = %s AND status = 'executing' "
                "   AND (executed_at IS NULL "
                "        OR executed_at < NOW() - make_interval(secs => %s))",
                (note, r["id"], row_lease),
            )
            if cur.rowcount:
                n += 1
                audit.log_in(cur, r["id"], "SYSTEM", "orphan reconciler",
                             "execution_orphaned",
                             {"reason": "executing lease expired",
                              "lease_sec": row_lease})
    return n


def resubmit_approved_on_boot(client: WebClient) -> int:
    """Re-submit 'approved' requests that were never picked up.

    The worker pool is in-memory: a request handed to it but not yet started
    is lost if the process is hard-killed (crash / OOM / power loss). A
    graceful restart drains the pool, but a crash does not — leaving the row
    stuck in 'approved' forever, since the orphan reconciler only sweeps
    'executing'. At process start the pool is empty, so any request still
    'approved' is orphaned and safe to re-submit: the atomic claim and
    execution-time re-authorization in _run make re-submission idempotent.
    Call once at boot, in the process that executes, after the client exists.
    Returns the count re-submitted."""
    rows = db.fetch_all(
        "SELECT * FROM requests WHERE status = 'approved' ORDER BY id")
    for row in rows:
        log.info("re-submitting orphaned 'approved' request %s after restart",
                 row["id"])
        submit(row, client)
    return len(rows)


def shutdown() -> None:
    # Tab sessions end with the process. A session worker ends after the run
    # that it has now; an idle one ends at once.
    try:
        from . import exec_worker
        exec_worker.close_sessions()
    except Exception:  # noqa: BLE001 — never block a shutdown
        log.exception("could not close the tab sessions")
    _pool.shutdown(wait=True, cancel_futures=False)
    # In thread mode the sessions live in this process: close them after the
    # last run.
    tab_session.close_all()


# =============================================================================
# Scheduler — dispatches due `scheduled` requests to the executor
# =============================================================================

# The rows the scheduler hands to `submit` are the executor's input like any
# other, so they carry the shared column list. This list used to be its own,
# and it had fallen behind that one: `unmasked` (migration 093) was never on
# it, so a super-admin's SCHEDULED unmasked request ran masked -- the exact
# failure core_submit.REQUEST_RETURNING's comment describes -- and `run_on`
# would have been dropped the same way.
_SCHEDULED_SELECT_COLS = core_submit.REQUEST_RETURNING


def dispatch_due(client: WebClient, batch_limit: int = 50) -> int:
    """Atomically pick up scheduled requests that are due, flip them to
    'approved', and submit them to the worker pool. Returns the count
    dispatched. Safe to call repeatedly; uses FOR UPDATE SKIP LOCKED so
    multiple bot instances would not double-fire (we run a single instance
    today, but the lock keeps the door closed).

    Note the target state is 'approved', not 'executing'. Only _run's atomic
    claim may write 'executing', which makes that claim the single exclusive
    gate on execution; pre-flipping here used to let a second submission of the
    same request re-claim an already-'executing' row and run it twice. A
    consequence worth having: if this process dies between the flip and the
    claim, the row sits in 'approved' where boot recovery finds it, instead of
    waiting out the orphan lease in 'executing'.

    Honors bot_config.kill_switch — if set to 'on', dispatches NOTHING and
    leaves due rows in 'scheduled' state. They flow through naturally once
    kill switch returns to 'off' (just delayed)."""
    if (cfg.get_setting("kill_switch", "off") or "off").strip().lower() in (
        "on", "true", "yes", "1"
    ):
        return 0

    # State change + per-row audit in one transaction. If any audit fails,
    # the whole batch rolls back — the rows go back to 'scheduled' and
    # we'll retry on the next tick. Notifications and worker submission
    # happen AFTER commit (best-effort: a failed Slack DM doesn't undo the
    # state change, and a failed submit() leaves the row in 'approved', where
    # the next process start re-submits it).
    with db.transaction() as cur:
        cur.execute(
            f"UPDATE requests SET status = 'approved' "
            f"WHERE id IN ("
            f"  SELECT id FROM requests "
            f"  WHERE status = 'scheduled' AND scheduled_for <= NOW() "
            f"  ORDER BY scheduled_for "
            f"  FOR UPDATE SKIP LOCKED "
            f"  LIMIT %s "
            f") "
            f"RETURNING {_SCHEDULED_SELECT_COLS}",
            (batch_limit,),
        )
        rows = cur.fetchall()
        for row in rows:
            audit.log_in(cur, row["id"], None, None, "scheduled_dispatched",
                         {"trigger": "scheduler"})

    for row in rows:
        notifications.update_user_scheduled_dm(
            client, row,
            f":zap: *SQL query `#{row['id']}` is running now* (scheduled "
            f"start reached).",
        )
        submit(row, client)
    return len(rows)


# ===========================================================================
# CSV bulk import (COPY) — separate pipeline from the SQL query path
# ===========================================================================

def _imports_dir() -> Path:
    """Where uploaded CSV files wait for their import.

    Env-configurable for the same reason as `_results_dir()`: the image runs
    as a user who cannot write the default path. QH_IMPORTS_DIR overrides it
    (the image sets it next to the results volume).
    """
    raw = (os.environ.get("QH_IMPORTS_DIR") or "").strip()
    return Path(raw) if raw else Path("/var/lib/queryhub/imports")


IMPORT_DIR = _imports_dir()


def submit_import(import_row: dict, client: WebClient) -> None:
    """Schedule background execution of an approved CSV import."""
    _pool.submit(_import_run, import_row, client)


def _import_run(imp: dict, client: WebClient) -> None:
    """Bulk-load an approved CSV via COPY into the dba schema. New table
    -> CREATE [UNLOGGED] TABLE (all TEXT) then COPY; existing table ->
    COPY straight in. Runs with the target's DDL credentials in a single
    transaction (CREATE + COPY atomic). synchronous_commit is disabled
    LOCALly for speed; statement_timeout uses import_timeout_sec."""
    from . import csv_import as ci
    import_id = imp["id"]
    try:
        target = targets.get(imp["target_server_id"])
        if target is None:
            _import_fail(client, imp, "QueryHub could not find the target "
                                      "server at execution time.")
            return
        # CSV import is a Postgres-only COPY path; refuse any other engine.
        if target.engine != "postgres" or not engines.is_executable(target.engine):
            _import_fail(client, imp,
                         f"CSV import is not supported on the `{target.engine}` engine.")
            return

        # Re-authorize the REQUESTER now, not just at submit. An import runs on
        # DDL credentials and creates a table, so it is the most privileged
        # thing a non-admin can ask for — and approval-to-execution is exactly
        # the window in which a grant gets revoked or a leaver is offboarded.
        # The main query path got this in B5; this path did not, which is the
        # asymmetry the audit found. Same helpers, so there is one rule.
        requester = imp.get("requester_slack_id")
        if requester:
            from . import csv_import as _ci_auth
            if not _ci_auth.can_import(requester):
                _import_fail(client, imp,
                             "Not run: your permission to import was removed "
                             "after this request was approved.")
                return
            if not teams.can_use_database(requester, target.id,
                                          imp["database_name"]):
                _import_fail(client, imp,
                             f"Not run: your access to database "
                             f"`{imp['database_name']}` on `{target.alias}` was "
                             f"removed after this request was approved.")
                return
        try:
            db_user, password = targets.get_credentials(target.id, "ddl")
        except LookupError:
            _import_fail(client, imp,
                         f"Target `{target.alias}` has no DDL credentials "
                         f"configured, and an import needs them. Contact the "
                         f"DBA team.")
            return
        if password == _SENTINEL_PASSWORD:
            _import_fail(client, imp,
                         f"Target `{target.alias}` is not ready yet. "
                         f"Contact the DBA team.")
            return

        csv_path = Path(imp["csv_file_path"])
        if not csv_path.exists():
            _import_fail(client, imp,
                         "The uploaded CSV is no longer available. It may have "
                         "expired. Submit the import again.")
            return

        # column_defs (user-supplied typed schema) wins over the all-TEXT
        # default. Both define the table's columns AND the COPY column list.
        col_defs = imp.get("column_defs")          # list[{name,type}] or None
        if col_defs:
            columns = [d["name"] for d in col_defs]
        else:
            columns = imp["columns"]               # list[str], normalized -> TEXT
        table = imp["table_name"]
        delimiter = imp["delimiter"]
        is_new = imp["is_new_table"]
        unlogged = imp["unlogged"]

        # Claim the import atomically, the way the main query path does. The
        # UPDATE used to be unconditional, so this state flip was a record of
        # what happened rather than a gate on it: an import handed to the pool
        # twice — or picked up by another process's boot recovery while it sat
        # 'approved' in this one's queue — would COPY the same file twice, and a
        # COPY into an existing table appends. rowcount==0 means someone else
        # owns it now (cancelled, rejected, or already claimed); abort quietly,
        # because whoever owns the new state owns the user-facing message.
        with db.transaction() as cur:
            cur.execute(
                "UPDATE csv_imports SET status='executing', executed_at=NOW() "
                "WHERE id=%s AND status='approved'", (import_id,),
            )
            if cur.rowcount == 0:
                log.info("import %s is no longer runnable at claim time "
                         "(cancelled/superseded/already claimed) — skipping",
                         import_id)
                return
            audit.log_in(cur, None, None, None, "import_execution_started", {
                "import_id": import_id, "table": f"{ci.IMPORT_SCHEMA}.{table}",
                "is_new_table": is_new, "row_count": imp.get("row_count"),
            })

        timeout_sec = cfg.get_int("import_timeout_sec", 600)
        app_name = f"queryhub:import id={import_id}"[:63]
        options = (
            f"-c statement_timeout={timeout_sec * 1000} "
            f"-c idle_in_transaction_session_timeout={(timeout_sec + 60) * 1000}"
        )

        tbl_sql = pgsql.Identifier(ci.IMPORT_SCHEMA, table)
        cols_sql = pgsql.SQL(", ").join(pgsql.Identifier(c) for c in columns)

        t_start = time.monotonic()
        with psycopg.connect(
            host=target.host, port=target.port, dbname=imp["database_name"],
            user=db_user, password=password, connect_timeout=15,
            application_name=app_name, **cfg.target_ssl_kwargs(target.host),
            options=options,
        ) as conn:
            with conn.cursor() as cur:
                # Pin to the dba schema; speed knob for the bulk load.
                cur.execute("SET LOCAL search_path = dba, pg_catalog")
                cur.execute("SET LOCAL synchronous_commit = off")

                if is_new:
                    if col_defs:
                        # User-supplied types. Names are quoted identifiers;
                        # types come from the validated allow-list (no raw SQL).
                        coldefs = pgsql.SQL(", ").join(
                            pgsql.SQL("{} ").format(pgsql.Identifier(d["name"]))
                            + pgsql.SQL(d["type"])
                            for d in col_defs
                        )
                    else:
                        coldefs = pgsql.SQL(", ").join(
                            pgsql.SQL("{} text").format(pgsql.Identifier(c))
                            for c in columns
                        )
                    unlogged_kw = pgsql.SQL("UNLOGGED ") if unlogged else pgsql.SQL("")
                    cur.execute(pgsql.SQL("CREATE {}TABLE {} ({})").format(
                        unlogged_kw, tbl_sql, coldefs))

                copy_sql = pgsql.SQL(
                    "COPY {} ({}) FROM STDIN WITH "
                    "(FORMAT csv, HEADER true, DELIMITER {}, NULL '')"
                ).format(tbl_sql, cols_sql, pgsql.Literal(delimiter))

                with cur.copy(copy_sql) as cp:
                    with open(csv_path, "rb") as fh:
                        while chunk := fh.read(65536):
                            cp.write(chunk)
                inserted = cur.rowcount
                conn.commit()
        elapsed = time.monotonic() - t_start

        with db.transaction() as cur:
            cur.execute(
                "UPDATE csv_imports SET status='completed', completed_at=NOW(), "
                "inserted_rows=%s WHERE id=%s", (inserted, import_id),
            )
            audit.log_in(cur, None, None, None, "import_completed", {
                "import_id": import_id, "table": f"{ci.IMPORT_SCHEMA}.{table}",
                "inserted_rows": inserted,
                "elapsed_sec": round(elapsed, 2),
            })

        notifications.update_import_admin_messages(
            client, dict(imp, status="completed"),
            f":white_check_mark: Approved by <@{imp.get('decided_by_slack_id')}>"
            f" — imported {_fmt_count(inserted)} row(s) into "
            f"`dba.{table}` ({_fmt_duration(elapsed)}).",
        )
        verb = "created and loaded" if is_new else "loaded into"
        notifications.dm_requester(
            client, imp["requester_slack_id"],
            f":white_check_mark: *CSV import `#{import_id}` completed* — "
            f"{_fmt_count(inserted)} row(s) {verb} `dba.{table}` "
            f"on `{target.alias}/{imp['database_name']}` ({_fmt_duration(elapsed)}).",
        )

    except psycopg.errors.InsufficientPrivilege as e:
        _import_fail(client, imp,
                     f"The DDL role lacks privilege for this import: "
                     f"{errors.scrub(e, requester_data=True)}")
    except Exception as e:  # noqa: BLE001
        log.exception("CSV import %s failed", import_id)
        # The values in an import error come from the requester's own CSV.
        msg = errors.scrub(e, requester_data=True) if isinstance(e, psycopg.Error)\
            else errors.scrub(f"{type(e).__name__}: {e}", requester_data=True)
        _import_fail(client, imp, msg)


def _import_fail(client: WebClient, imp: dict, reason: str) -> None:
    import_id = imp["id"]
    with db.transaction() as cur:
        cur.execute(
            "UPDATE csv_imports SET status='failed', completed_at=NOW(), "
            "error_message=%s WHERE id=%s", (reason[:2000], import_id),
        )
        audit.log_in(cur, None, None, None, "import_failed",
                     {"import_id": import_id, "error": reason[:500]})
    try:
        notifications.update_import_admin_messages(
            client, dict(imp, status="failed"),
            f":x: Import `#{import_id}` failed: {reason[:300]}",
        )
        notifications.dm_requester(
            client, imp["requester_slack_id"],
            f":x: *CSV import `#{import_id}` failed.*\n{reason[:1000]}",
        )
    except Exception:
        log.exception("import fail notification failed for %s", import_id)


def scheduler_loop(client: WebClient, stop_event, interval_sec: int = 60) -> None:
    """Run dispatch_due forever. Designed to run in a daemon thread; exits
    when `stop_event` is set."""
    from . import scheduler_heartbeat
    while not stop_event.is_set():
        # One write per pass. The web /readyz reads its age.
        scheduler_heartbeat.beat()
        try:
            n = dispatch_due(client)
            if n:
                log.info("scheduler dispatched %d due request(s)", n)
        except Exception:
            log.exception("scheduler iteration failed")
        try:
            orphaned = reconcile_orphaned_executing()
            if orphaned:
                log.info("scheduler reconciled %d lease-expired 'executing' "
                         "request(s)", orphaned)
        except Exception:
            log.exception("scheduler orphan reconcile failed")
        # A different question from the orphan sweep above, and it has to be
        # asked separately: that one waits for the LEASE to expire because a
        # recent 'executing' row may belong to a healthy sibling process. This
        # one is wall-clock and unconditional, because a query blocked writing
        # results honours neither statement_timeout nor pg_cancel_backend, so a
        # runaway can outlive the lease while holding a production connection.
        try:
            runaway = cancellation.sweep_runaways()
            if runaway:
                log.warning("scheduler stopped %d runaway execution(s)", runaway)
        except Exception:
            log.exception("scheduler runaway sweep failed")
        # Reserved ids from query tabs nobody submitted. Cheap (partial index),
        # and it belongs here rather than in cron so the vanilla profile — which
        # runs no Slack cron jobs — cleans up too.
        try:
            from . import core_submit
            reaped = core_submit.reap_stale_drafts()
            if reaped:
                log.info("scheduler reaped %d stale draft request(s)", reaped)
        except Exception:
            log.exception("scheduler draft reap failed")
        # Grants that are about to lapse. Belongs beside the other sweeps for
        # the same reason: cheap, and in-process so an install running no cron
        # still warns.
        try:
            from . import grant_expiry
            warned = grant_expiry.sweep(client)
            if warned:
                log.info("scheduler warned about %d expiring grant(s)", warned)
        except Exception:
            log.exception("scheduler grant-expiry sweep failed")
        # The encrypted SQL of a service try lives for one hour at most.
        try:
            from . import service_sql
            service_sql.sweep()
        except Exception:
            log.exception("scheduler service SQL sweep failed")
        stop_event.wait(interval_sec)
