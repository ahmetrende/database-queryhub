"""Transport-agnostic single-query submit pipeline.

Extracted verbatim from the Slack modal handler so the web API and the
Slack modal share ONE implementation of the security-critical path:

    validate_submission()  kill switch, rate limit, static + AST safety,
                           grant + database-scope + tier checks,
                           justification rules, pre-flight EXPLAIN,
                           schedule resolution, duplicate guard
    create_request()       auto-approve resolution (grant, schedule
                           re-evaluation, fingerprint cache), the INSERT
                           (pending or auto-approved), audit rows, and
                           supersede-on-edit — one transaction
    dispatch_and_notify()  admin FYI / approval fan-out, executor
                           dispatch, optional requester DMs

Rejections carry transport-neutral field names; the Slack handler maps
them to modal block ids, the web API maps them to HTTP error payloads.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import display_time
from . import admins, ast_safety, audit, auto_approve, db, db_scope, engines, pre_flight
from . import ddl_dependents
from . import config as cfg
from . import (origins, profile_sync, query_safety, query_secrets, replicas, requesters,
               sql_audit_comment, targets, teams)

log = logging.getLogger(__name__)

# Column list returned by request INSERT/UPDATE ... RETURNING across the
# submit + decision paths. Shared with the Slack handlers.
#
# EVERY site that hands a request row to the executor must use this — the row
# IS the executor's input, so a column missing here is not a missing field, it
# is a silently wrong decision. `unmasked` was the one that proved it: added by
# migration 093 and never added here, so `request.get("unmasked")` was None on
# every path and a super-admin's unmasked result came back masked anyway, with
# the intent recorded in the table the whole time. `run_on` (migration 137) is
# the same kind of intent and would fail the same way: a chosen replica or
# primary silently run as auto.
REQUEST_RETURNING = (
    "id, requester_slack_id, requester_name, target_server_id, "
    "database_name, query, wants_result, result_format, justification, status, "
    "decided_by_slack_id, decided_by_name, decided_at, scheduled_for, "
    "requester_dm_channel_id, requester_dm_message_ts, "
    "bundle_id, position, risk_summary, origin, engine, required_tier, "
    "unmasked, run_on, ai_assisted, result_to_slack, default_schema, "
    "ddl_dependents, session_key, emergency_id, jr_basis"
)


# ---- Kill-switch: bot_config-driven master toggle to halt new traffic ----

def kill_switch_on() -> bool:
    val = (cfg.get_setting("kill_switch", "off") or "off").strip().lower()
    return val in {"on", "true", "yes", "1"}


def kill_switch_message() -> str:
    return cfg.get_setting(
        "kill_switch_message",
        # The same words as the web prototype (design round 2026-10-06), so the
        # server and the screen say one thing.
        "The kill switch is on. No query can run.",
    )


# ---- Pipeline dataclasses -------------------------------------------------

@dataclass(frozen=True)
class Rejection:
    """A validation failure. `field` is transport-neutral:
    kill_switch | rate_limit | query | server | database | justification |
    schedule_date | schedule_time. `reason` disambiguates same-field
    failures for HTTP status mapping (tier_exceeds, duplicate)."""
    field: str
    message: str
    reason: str | None = None
    # Structured detail a transport can render on its own terms. Today only
    # `needs_confirmation` fills it: one sentence per statement, in statement
    # order, so a client shows them as a list instead of re-splitting a string
    # we already had in pieces.
    reasons: tuple[str, ...] = ()
    # Machine-readable facts about THIS failure, for a transport that can draw
    # a state rather than a toast. Kept separate from `message`, because a
    # client parsing a date out of prose is the pattern that already misfired
    # here once: the duplicate wording stopped matching the client's regex and
    # the mismatch was live. Typed loosely on purpose — each `reason` owns its
    # own keys, and the envelope only forwards what is set.
    detail: dict | None = None


@dataclass
class Prepared:
    """A validated submission, ready for create_request()."""
    user_id: str
    user_name: str | None
    target: "targets.TargetServer"
    database: str
    query: str
    required_mode: str
    justification: str | None
    wants_result: bool
    result_format: str
    sched_for: datetime | None
    explain_plan: list | None
    risk_summary: str | None
    origin: str = "slack"
    client_ip: str | None = None
    user_agent: str | None = None
    # The requester asked to see this result unmasked. INTENT only: the
    # executor re-derives whether they may, from their super-admin standing
    # at run time. See migrations/093_requests_unmasked.sql.
    unmasked: bool = False
    # Where a super-admin asked this to run, in its stored form: None (auto),
    # 'primary' or 'replica:<target id>'. INTENT only, like `unmasked` -- see
    # migrations/137_request_run_on.sql and executor._run.
    run_on: str | None = None
    # The SQL came from the AI assistant of the editor. The approver sees a
    # mark. No rule reads it. See migrations/210_ai_assistant.sql.
    ai_assisted: bool = False
    # The requester also wants the result in Slack. The web route stores it
    # only when Slack can work. See migrations/214_request_result_to_slack.sql.
    result_to_slack: bool = False
    # Schema that unqualified names resolve to first. PostgreSQL only. It
    # changes search_path and nothing else: no grant, tier or mask reads it.
    # See migrations/216_request_default_schema.sql.
    default_schema: str | None = None
    # What uses each object that a DDL request drops or alters, read at
    # submit. None means not checked. See ddl_dependents.py and
    # migrations/218_request_ddl_dependents.sql.
    ddl_dependents: dict | None = None
    # The random key of the web editor tab. Set only for a super-admin's
    # PostgreSQL request that runs now: its run then uses the session of the
    # tab (tab_session.py, migrations/238_tab_session.sql).
    session_key: str | None = None
    # The requester holds the Jr DBA level (jr_dba.py). No waiver and no
    # approval cache decides for them.
    jr: bool = False
    # An admin with a DDL ceiling asks for unmasked data (capped_admin.py). A
    # super-admin decides, so nothing skips the wait.
    capped_unmask: bool = False
    # The session signed in with the company SSO. An emergency session covers
    # only such a request (emergency.py).
    sso: bool = False


@dataclass
class Outcome:
    """What create_request() did."""
    row: dict
    auto_approved: bool
    aa_grant: dict | None = None
    fp_hit: dict | None = None
    aa_warn: str | None = None
    supersedes_id: int | None = None
    superseded_row: dict | None = None


# ---- Step 1: validation ---------------------------------------------------

def unmask_waits(user_id: str, target, *, jr: bool, capped: bool) -> bool:
    """Whether a request for unmasked data waits for a super-admin, a read
    included. For a Jr DBA it does, except on a free server and on a power
    grant. For an admin with a DDL ceiling it always does."""
    from . import jr_dba
    if capped:
        return True
    if not jr or jr_dba.is_free(target):
        return False
    return jr_dba.is_closed(target) or jr_dba.power(user_id) is None


def needs_justification(required_mode: str, will_auto_approve: bool) -> bool:
    """Will the submit path demand a justification for this request?

    The single authority for that question. `POST /classify` publishes the answer
    so the editor can render the field only when it is actually needed, and the
    editor must not have its own copy of the rule: it had one, and it was wrong
    in two directions at once — DDL-only when RW needs one too, and blind to
    auto-approval.

    `will_auto_approve` must be the SUBMIT-TIME verdict. A scheduled request is
    never exempt (its grant may lapse before the run time, which puts a human
    back in the loop), so callers pass False for the scheduled case.
    """
    if will_auto_approve:
        return False
    if required_mode != "ro":
        return True
    return cfg.get_bool("require_justification", False)


def validate_submission(
    user_id: str,
    user_name: str | None,
    *,
    target_server_id: int,
    database_name: str | None,
    query: str,
    justification: str | None,
    wants_result: bool = True,
    result_format: str = "csv",
    schedule_date: str | None = None,
    schedule_time: str | None = None,
    origin: str = "slack",
    client_ip: str | None = None,
    user_agent: str | None = None,
    confirmed: bool = False,
    unmasked: bool = False,
    run_on: str = "auto",
    replica_id: str | None = None,
    ai_assisted: bool = False,
    result_to_slack: bool = False,
    default_schema: str | None = None,
    preflight: bool = True,
    session_key: str | None = None,
    sso: bool = False,
    own_session: bool = False,
) -> Prepared | Rejection:
    """Run every submit-time check in the exact order the Slack modal
    always has. Returns a Prepared on success, a Rejection on the first
    failure.

    `preflight=False` skips the checks that connect to the target: the EXPLAIN,
    the statement validation and the DDL dependents read. The Slack batch uses
    it to stay inside Slack's ack deadline. Every other check still runs.

    `run_on` is auto | primary | replica; `replica_id` (a target id, as text)
    names the replica, and may be left out when the target has exactly one.
    Only the web sends anything but auto.

    `session_key` is the random key of the web editor tab. It is kept only
    for a super-admin's PostgreSQL request that runs now and not on a chosen
    replica; any other request drops it.

    `sso` is True when the person signed in with the company SSO. The web sets
    it from the session, never from the request. An emergency session covers
    only such a request.

    `own_session` is True when the person signed in to QueryHub, with SSO or
    with a password. The web sets it from the session too. A Jr DBA can ask
    for an unmasked result only then."""
    if kill_switch_on():
        return Rejection("kill_switch", kill_switch_message())

    # Graceful restart: while this process is draining for a restart it accepts
    # no new work (in-flight queries are allowed to finish first). Process-local.
    from . import lifecycle
    if lifecycle.is_draining():
        return Rejection(
            "draining",
            "QueryHub is restarting for maintenance. Submit your request again "
            "in a moment.")

    # Per-user rate limit: cap in-flight requests (pending / approved /
    # scheduled / executing) per Slack user. Admins are exempt — they may
    # be triaging on behalf of others. Count is a coarse anti-flood gate,
    # not a fairness scheduler.
    if not admins.is_admin(user_id):
        max_open = cfg.get_int("max_open_requests_per_user", 5)
        open_count = requesters.open_request_count(user_id)
        if open_count >= max_open:
            return Rejection(
                "rate_limit",
                f"You already have {open_count} open request(s), and the "
                f"maximum is {max_open}. Wait for them to complete, or ask "
                f"an admin to cancel some.")

    query = (query or "").strip()
    if not query:
        return Rejection("query", "Provide your SQL query.")

    min_len = cfg.get_int("min_query_length", 6)
    if len(query) < min_len:
        return Rejection(
            "query", f"Query must be at least {min_len} characters.")

    # A statement copied back out of QueryHub -- from history, a resubmit, a
    # request-changes edit -- carries `PASSWORD '***REDACTED***'` where its
    # password was, because the value was never stored. Run as it stands it
    # would set the marker as the password.
    if query_safety.has_masked_password(query):
        return Rejection(
            "query",
            "QueryHub hid this statement's password when it stored the "
            "statement. Type the password again, then submit.")

    # Resolve the target first so the safety pass uses its engine: a
    # non-Postgres engine parses with its own sqlglot dialect + dangerous-
    # function blocklist, and a read-only engine rejects writes up front.
    target = targets.get(target_server_id)
    if target is None:
        return Rejection("server", "The selected server is no longer available.")
    # A read replica is reached through its primary, never picked: the primary
    # holds the grants, and its read-only requests use the replica on their own.
    if getattr(target, "replica_of", None) is not None:
        primary = targets.get(target.replica_of)
        return Rejection(
            "server",
            f"`{target.alias}` is a read replica. Submit to "
            f"`{primary.alias if primary else 'its primary'}` instead. Read-only "
            f"queries there run on the replica when it is healthy.")

    default_schema = normalize_default_schema(default_schema)
    if default_schema is not None:
        bad_schema = default_schema_error(target, default_schema)
        if bad_schema is not None:
            return bad_schema

    # Whether the bulk-destructive refusals apply to this submitter.
    #
    # Derived from the identity the transport authenticated, never from anything
    # in the submission — and re-derived at EXECUTION time in executor._run, so a
    # queued statement cannot keep unrestricted standing after the super-admin
    # row is gone. Nothing about this decision is stored on the request row.
    unrestricted = admins.is_super_admin(user_id)
    # The tab key is kept only for a run in the session of the editor tab.
    # Such a run may hold SET statements only, or a lone FETCH (query_safety).
    session_key = keep_session_key(
        session_key, unrestricted=unrestricted,
        engine=getattr(target, "engine", None), run_on=run_on,
        scheduled=bool(schedule_date or schedule_time))
    # A Jr DBA is not `unrestricted`. The level has its own analysis, the one
    # that the executor uses again (jr_dba.analyze).
    from . import jr_dba
    jr = not unrestricted and jr_dba.is_jr(user_id)
    jr_free = jr and jr_dba.is_free(target)
    if jr:
        safety, _ = jr_dba.analyze(query, engine=target.engine, free=jr_free)
    else:
        safety = query_safety.analyze(query, engine=target.engine,
                                      unrestricted=unrestricted,
                                      session=bool(session_key))
    if safety.blocked:
        return Rejection("query", " ".join(safety.blockers)[:3000])
    if jr and jr_dba.touches_login(query, jr_dba.login_names(target.id)):
        return Rejection("query", jr_dba.LOGIN_MESSAGE, reason="shared_login")

    # Bulk-destructive work a super-admin may do, but not by accident. The
    # transport shows these reasons and re-submits with confirmed=True; a
    # transport that does not know about `confirm` yet renders the message as an
    # error, which is the safe direction to fail in.
    if safety.needs_confirmation and not confirmed:
        return Rejection(
            "confirm",
            " ".join(safety.confirmations)[:3000],
            reason="needs_confirmation",
            # The joined message stays for transports that render one string
            # (Slack, and any older client); the tuple is the same content
            # unjoined, which is what the web modal renders one block each.
            reasons=tuple(safety.confirmations))

    # An unmasked result is a super-admin affordance. Asking for one without that
    # standing is REFUSED rather than quietly downgraded: masking anyway would be
    # just as safe for the data, but it would hide a client sending a flag it has
    # no business sending, which is either a bug or an attempt. `unrestricted` is
    # the same is_super_admin answer computed just above — no second lookup.
    #
    # A Jr DBA may ask too. On a free server and on a power grant the run is
    # unmasked at once. Without them a super-admin decides. The reason is
    # needed in both cases: the approver or the notice shows it. The rows
    # open only in a session of the person, so an ask from another door
    # would run and then show nothing.
    #
    # An admin with a DDL ceiling may ask too (capped_admin.py). A super-admin
    # decides on every server, so the reason is always needed.
    from . import capped_admin
    capped_unmask = (unmasked and not unrestricted and not jr
                     and capped_admin.is_capped(user_id))
    if unmasked and not unrestricted and not jr and not capped_unmask:
        return Rejection(
            "unmasked",
            "Only a super-admin can get unmasked data.",
            reason="not_super_admin")
    if unmasked and (jr or capped_unmask) and not own_session:
        return Rejection(
            "unmasked",
            "Sign in to QueryHub in the browser to ask for unmasked data.",
            reason="unmasked_own_session")
    if (unmasked and (capped_unmask or (jr and not jr_free))
            and not (justification or "").strip()):
        return Rejection(
            "justification",
            "Write why you need unmasked data. A super-admin "
            "reads the reason.")

    # Choosing where a query runs is the same kind of affordance, refused the
    # same way: loudly, rather than quietly run as auto.
    run_on = (run_on or "auto").strip().lower()
    if run_on not in ("auto", "primary", "replica"):
        return Rejection("run_on", "runOn must be auto, primary or replica.",
                         reason="run_on_invalid")
    if run_on != "auto" and not unrestricted:
        return Rejection("run_on",
                         "Only a super-admin can choose where a query runs.",
                         reason="run_on_not_super_admin")

    # Mode required by the query: ro / rw / ddl. Same `unrestricted` the
    # analyze() above used — otherwise a super-admin's procedural block is
    # blocked here, blocked reports 'ro', and the tier written to the row is a
    # read-only label on a role creation.
    required_mode = (safety.main_tier if jr else
                     query_safety.required_mode(query, engine=target.engine,
                                                unrestricted=unrestricted))

    # The stored form of that choice. A replica is resolved to its id here so
    # the row names one exact server, even when the caller left the id out
    # because the target has only one.
    stored_run_on: str | None = None
    if run_on == "primary":
        stored_run_on = "primary"
    elif run_on == "replica":
        chosen = _chosen_replica(target, required_mode, replica_id)
        if isinstance(chosen, Rejection):
            return chosen
        stored_run_on = f"replica:{chosen}"

    # Effective grant: user_target_grants overrides team_target_grants;
    # admins / bypass requesters get a synthetic ddl-on-everything grant.
    grant = teams.effective_grant_for_user(user_id, target_server_id)
    if grant is None:
        # "Not authorized" is true but unhelpful when the access existed until
        # last Thursday: the person reads it as a mistake and asks why it broke.
        # Naming the date turns a support question into a renewal request.
        lapsed_at = teams.expired_grant_at(user_id, target_server_id)
        if lapsed_at:
            return Rejection(
                "server",
                f"Your access to this server expired on "
                f"{teams.fmt_lapsed(lapsed_at)}. Ask an admin to extend it.",
                reason="access_expired",
                # ISO date, not the prose form: the client formats for its own
                # locale, and "Request access" is a different button from a red
                # toast — which is the whole reason this is a distinct code.
                # The calendar date in the fleet's display timezone, not the
                # UTC one: the picker writes a LOCAL end-of-day, so a UTC date
                # can name the day before the one the person experienced.
                detail={"expiredOn": teams.lapsed_iso(lapsed_at)})
        return Rejection("server", "You are not authorized to query this server.")

    database = database_name or target.default_database

    # Is this database one the requester may use on this server?
    #
    # One answer for every "no": a database outside the grant, and a database
    # the catalog does not know. A different answer for each would tell the
    # requester which database names exist on a server they hold only part of,
    # and the old unknown-database message listed up to eight of them. The
    # grant is checked first for the same reason: a name outside the grant
    # never reaches the catalog lookup.
    #
    # The answer still lists databases, but only the ones the requester may
    # use (`db_scope.usable_databases`). That list does not change with the
    # refused name, and it shows the correct name after a typo.
    allowed_dbs = grant["allowed_databases"]
    if allowed_dbs is not None and database not in allowed_dbs:
        return Rejection("database", db_scope.no_access_message(
            target.alias, database, db_scope.usable_databases(target, grant)))

    # A ClickHouse query may name another database (`db.table`). The checks
    # above and the auto-approve and owner checks below all look at
    # `database`, so such a query would read a database that nobody checked.
    # The requester picks that database instead.
    # A super-admin is not held to a database grant, so the check does not
    # apply to them: `CREATE TABLE pnl2.t` from `default` is their call.
    foreign = (frozenset() if unrestricted else
               ast_safety.foreign_databases(query, database, engine=target.engine))
    if foreign:
        return Rejection("database", (
            f"This query reads another database ({', '.join(sorted(foreign))}). "
            f"Pick that database for the request and write the table name "
            f"without the database prefix."))

    # Does the database the requester NAMED exist on the server they named?
    #
    # Only what they typed, never the fallback: a `default_database` that is
    # wrong is our configuration problem, not theirs, and refusing it would
    # break every blank-database submission on a target whose default is not
    # catalogued.
    #
    # Nothing checked this before, and the modal can hand the submit a
    # database belonging to a DIFFERENT server -- pick a target, pick its
    # database, switch target, submit. Request 7596 did exactly that: `atlas`
    # (which lives on one server) submitted against another, where pre-flight
    # failed open on the connect error, an approver spent 45 minutes on it,
    # and it died at execution with `database "atlas" does not exist`. The
    # catalog knew at submit time; nobody asked it.
    #
    # `validate_scope` is the check auto-approve grants already use, and it
    # stays quiet for a target whose catalog is empty, so a freshly onboarded
    # server is not blocked. The window it cannot cover is a database created
    # since the last hourly snapshot; measured over the whole request history
    # (6,027 with a named database) it would have refused two, one of them
    # this incident and the other a database that has since moved to its own
    # server.
    if database_name:
        try:
            auto_approve.validate_scope(target.id, database_name)
        except auto_approve.ScopeError:
            return Rejection("database", db_scope.no_access_message(
                target.alias, database_name,
                db_scope.usable_databases(target, grant)))

    # Mode permission check (ro < rw < ddl). Resolve the tier for THIS specific
    # database — not grant["mode"], which is the max tier across every grant on
    # the target and would let a RW-on-dbA grant authorize a write to a
    # RO-only dbB (cross-product escalation). Fail closed if no
    # grant covers this database (the allowed-databases check above should have
    # already caught that, but never trust the union here).
    rank = {"ro": 0, "rw": 1, "ddl": 2}
    granted_mode = teams.effective_mode_for_database(
        user_id, target_server_id, database)
    if granted_mode is None or rank[required_mode] > rank[granted_mode]:
        if required_mode == "rw":
            msg = (f"You don't have *write* access on `{target.alias}`. "
                   f"Your grant is read-only. To request RW, contact your team "
                   f"lead or the DBA team.")
        else:  # ddl
            msg = (f"You don't have *DDL* access on `{target.alias}` "
                   f"(CREATE, ALTER, DROP, TRUNCATE, VACUUM and similar). The "
                   f"DBA team issues each DDL grant individually. To request "
                   f"one, contact the DBA team.")
        return Rejection("query", msg, reason="tier_exceeds")

    # The grant allows the tier, but QueryHub must also hold a login for it on
    # this target. Without one the executor fails AFTER somebody approved the
    # request (`targets.configured_tiers`). Same words as that failure.
    if required_mode not in targets.configured_tiers([target.id]).get(target.id, {required_mode}):
        return Rejection(
            "query",
            f"Target `{target.alias}` is not ready for {required_mode.upper()} "
            f"queries. Its {required_mode.upper()} credentials are not "
            f"configured in QueryHub. Contact the DBA team.",
            reason="no_credential")

    # Mandatory justification for write/DDL queries (audit hygiene) — unless the
    # request is going to be auto-approved anyway.
    #
    # The field has two readers. The first is the approver, deciding; an
    # auto-approved request has no approver, so requiring prose there asks for
    # something nobody reads at decision time. The second reader is whoever opens
    # the audit log later asking why a write ran, and that one still gets an
    # answer: an auto-approved submission records `grant_id`, and the grant
    # carries its own `reason`, written by the admin who issued it. So the intent
    # is recorded once, by the person best placed to state it, instead of
    # re-typed per query by someone who has already been exempted from review.
    #
    # Resolved here with its own lookup rather than reusing the one the caller
    # does, because that happens ~300 lines below — after the pre-flight EXPLAIN
    # and the rate-limit and duplicate checks. A second indexed read is cheaper
    # than moving this rejection past all of them and changing which error a user
    # meets first.
    #
    # Fail closed on both counts. A SCHEDULED request is never exempt: its grant
    # may expire before the run time, in which case the caller falls back to
    # normal approval and the reason is needed after all. And any error resolving
    # the grant leaves the requirement in place.
    #
    # Exempt only where create_request will auto-approve, so it is asked the
    # same question (auto_approve.decision): on an Athena archive that is a
    # read by an admin, the owning team's lead or a waiver holder, and
    # everyone else's request reaches an approver.
    #
    # A write from the MCP door is never exempt. create_request sends it to a
    # person whatever the waivers say (`human_only`), and that person needs the
    # reason.
    justification = (justification or "").strip() or None
    auto_approve_exempt = False
    mcp_write = origins.normalize(origin) == origins.MCP and required_mode != "ro"
    if not justification and not (schedule_date or schedule_time) and not mcp_write:
        try:
            auto_approve_exempt = (
                admins.is_super_admin(user_id)
                or auto_approve.decision(user_id, required_mode, target,
                                         database) is not None)
        except Exception:
            log.exception(
                "auto-approve lookup failed while deciding whether a "
                "justification is required for %s on target %s/%s — requiring "
                "one", user_id, target_server_id, database)
            auto_approve_exempt = False

    if not justification and needs_justification(required_mode, auto_approve_exempt):
        return Rejection(
            "justification",
            f"Write a justification for {required_mode.upper()} queries."
            if required_mode != "ro" else "Write a justification.")

    # Pre-flight EXPLAIN: parse + plan against the target without executing.
    # RO ONLY — see pre_flight.py for why RW/DDL are never EXPLAIN'd here.
    # For RW we still derive an affected-rows estimate (EXPLAIN-only in a
    # READ ONLY txn, fail-open).
    explain_plan: list | None = None
    risk_summary: str | None = None

    # On a pay-per-byte engine the risk an approver cannot see is the bill.
    # There is no plan to derive it from — Athena's EXPLAIN returns a shape,
    # not a size, and nothing tells you the size before the query runs — so the
    # hint is an upper bound read from the objects the query could touch. Same
    # slot as the Postgres risk line, because it answers the same question:
    # what is this about to do that I would want to know first. On an archive
    # that question has a second half -- are the rows I am asking for in it at
    # all -- so the hint also says how far the archive reaches.
    if (getattr(target, "engine", None) or "postgres") == "athena":
        try:
            from . import athena_exec
            athena_cfg = athena_exec.config_of(target)
            risk_summary = athena_exec.risk_hint(
                athena_cfg, query, database=database,
                freshness=_archive_freshness(target, athena_cfg))
        except Exception:
            log.exception("athena risk hint failed; continuing without one")

    # The pre-flight EXPLAINs carry the audit comment too. The request row
    # does not exist yet, so the comment says req_id=none.
    check_tag = sql_audit_comment.prefix(origin=origin, principal=user_id)
    # Passed only when set, so a request without one makes the same calls
    # as before.
    schema_kw: dict[str, Any] = {"default_schema": default_schema} if default_schema else {}

    # A run in the session of an editor tab can read a temp table of an
    # earlier run. The checks below connect on their own, where that table
    # does not exist, so they would refuse the request. A super-admin's
    # request needs no approver, and the run itself reports a real error.
    if session_key:
        preflight = False

    if (preflight and pre_flight.is_enabled() and required_mode == "ro"
            and pre_flight.is_explainable(query)):
        ok, err, plan = pre_flight.explain(
            target.id, database, required_mode, query, tag=check_tag,
            **schema_kw,
        )
        if not ok:
            return Rejection(
                "query", f"Query failed validation: {err}"[:3000])
        if plan is not None:
            # Risk hint for the admin DM — always derived (cheap), even
            # when full-plan logging is off.
            try:
                risk_summary = pre_flight.risk_summary_text(plan)
            except Exception:
                log.exception("risk_summary_text failed; continuing without hint")
            if pre_flight.is_plan_logging_enabled():
                # Cap stored plan at 64KB. EXPLAIN of huge joins can produce
                # multi-MB JSON; storing it unbounded is a slow disk-fill DoS
                # against the metadata DB.
                serialized = json.dumps(plan)
                if len(serialized) > 65536:
                    explain_plan = [{
                        "_truncated": True,
                        "_original_size_bytes": len(serialized),
                        "_note": "EXPLAIN plan exceeded 64KB cap; not stored.",
                    }]
                else:
                    explain_plan = plan

    # Whole-request validation, for what explain() does not cover: every RW
    # request, and any script with more than one statement. It plans each
    # statement and runs none, so a wrong column or a syntax error is refused
    # here and not after an approver has spent time on the request. Switch it
    # off at runtime with bot_config pre_flight_validate_scripts = off. RW then
    # goes back to the affected-rows hint alone.
    main_count = sum(1 for s in safety.statements if s.kind != "set")
    if (preflight and pre_flight.is_enabled() and required_mode in ("ro", "rw")
            and (required_mode == "rw" or main_count > 1)):
        if pre_flight.script_validation_enabled():
            try:
                ok, err, hint = pre_flight.validate_statements(
                    target.id, database, required_mode, safety.statements,
                    tag=check_tag, **schema_kw)
            except Exception:
                log.exception("pre-flight validation crashed; continuing without it")
                ok, err, hint = True, None, None
            if not ok:
                return Rejection(
                    "query", f"Query failed validation: {err}"[:3000])
            if hint:
                risk_summary = hint
        elif required_mode == "rw":
            try:
                risk_summary = pre_flight.explain_write_estimate(
                    target.id, database, required_mode, query, tag=check_tag,
                    **schema_kw,
                )
            except Exception:
                log.exception("write-estimate failed; continuing without hint")

    # A DDL request that drops or alters an object: read what uses it, so the
    # approver sees what can break. The read never refuses a submit. Any
    # failure gives None, which the approver sees as "not checked".
    ddl_deps = (_ddl_dependents_for(target, database, required_mode, query,
                                    default_schema) if preflight else None)

    # Optional scheduling: both date and time must be supplied together.
    # Picker values are wall-clock in the user's local timezone (from the
    # Slack profile); stored as UTC. Unknown tz falls back to UTC.
    sched_for: datetime | None = None
    if schedule_date or schedule_time:
        if not (schedule_date and schedule_time):
            which = "schedule_date" if not schedule_date else "schedule_time"
            return Rejection(
                which, "Provide both date and time, or leave both empty.")
        user_tz_name = profile_sync.lookup_tz(user_id) or "UTC"
        try:
            user_tz = ZoneInfo(user_tz_name)
        except ZoneInfoNotFoundError:
            user_tz = timezone.utc
        try:
            local_dt = datetime.fromisoformat(
                f"{schedule_date}T{schedule_time}:00").replace(tzinfo=user_tz)
            sched_for = local_dt.astimezone(timezone.utc)
        except ValueError:
            return Rejection("schedule_date", "Invalid date or time.")
        max_days = cfg.get_int("max_schedule_days", 7)
        if max_days <= 0:
            return Rejection(
                "schedule_date",
                "Scheduling is disabled. Leave date and time empty.")
        now = datetime.now(timezone.utc)
        if sched_for <= now:
            return Rejection(
                "schedule_time", "Scheduled time must be in the future.")
        if sched_for > now + timedelta(days=max_days):
            return Rejection(
                "schedule_date",
                f"Scheduled time exceeds the {max_days}-day maximum.")

    # Duplicate guard: same (user, target, database, query) already in
    # flight? Block the re-submit so the user doesn't accidentally create
    # N copies of the same work.
    dup = db.fetch_one(
        "SELECT id, status FROM requests "
        "WHERE requester_slack_id = %s "
        "  AND target_server_id   = %s "
        "  AND database_name      = %s "
        "  AND query              = %s "
        "  AND status IN ('pending','changes_requested','approved',"
        "                 'scheduled','executing') "
        "ORDER BY id DESC LIMIT 1",
        (user_id, target_server_id, database, query),
    )
    if dup is not None:
        return Rejection(
            "query",
            f"You already have an active request "
            f"(#{dup['id']}, status={dup['status']}) with the same "
            f"query on this target and database. Wait for it to "
            f"complete, or cancel it before you submit again.",
            reason="duplicate")

    return Prepared(
        user_id=user_id,
        user_name=user_name,
        target=target,
        database=database,
        query=query,
        required_mode=required_mode,
        justification=justification,
        wants_result=wants_result,
        result_format=result_format or "csv",
        sched_for=sched_for,
        explain_plan=explain_plan,
        risk_summary=risk_summary,
        origin=origin,
        client_ip=client_ip,
        user_agent=user_agent,
        unmasked=unmasked,
        run_on=stored_run_on,
        ai_assisted=ai_assisted,
        result_to_slack=result_to_slack,
        default_schema=default_schema,
        ddl_dependents=ddl_deps,
        session_key=session_key,
        jr=jr,
        capped_unmask=capped_unmask,
        sso=sso,
    )


def _ddl_dependents_for(target, database: str, required_mode: str, query: str,
                        default_schema: str | None) -> dict | None:
    """What uses the objects a DDL request drops or alters, or None.

    Only for the DDL tier, on PostgreSQL and SQL Server, and only while the
    pre-flight switch is on. It never raises."""
    engine = (getattr(target, "engine", None) or "postgres").lower()
    if required_mode != "ddl" or engine not in ddl_dependents.ENGINES:
        return None
    try:
        if not pre_flight.is_enabled():
            return None
        objects = ddl_dependents.targets_of(query, engine)
        if not objects:
            return None
        return ddl_dependents.read(target, engine, objects, default_schema,
                                   database=database)
    except Exception:
        log.exception("ddl dependents read crashed; continuing without it")
        return None


def keep_session_key(session_key: str | None, *, unrestricted: bool,
                     engine: str | None, run_on: str, scheduled: bool) -> str | None:
    """The tab key to store on the request, or None.

    Kept only for a super-admin's PostgreSQL request that runs now and not on
    a chosen replica. A key of the wrong shape is dropped, not refused: the
    run then uses its own connection, as before."""
    from . import tab_session
    if (session_key and unrestricted and tab_session.valid_key(session_key)
            and (engine or "postgres") == tab_session.ENGINE
            and run_on != "replica" and not scheduled):
        return session_key
    return None


def normalize_default_schema(value: str | None) -> str | None:
    """Strip the value. An empty value means no default schema."""
    value = (value or "").strip()
    return value or None


def default_schema_error(target, default_schema: str) -> Rejection | None:
    """Why this default schema cannot be used on this target, or None."""
    if (getattr(target, "engine", None) or "postgres") != "postgres":
        return Rejection(
            "default_schema",
            "A default schema works only on PostgreSQL. Remove it, or write "
            "the schema in the statement.",
            reason="default_schema_engine")
    if not query_safety.valid_default_schema(default_schema):
        return Rejection(
            "default_schema",
            "The default schema must be one schema name, for example app.",
            reason="default_schema_invalid")
    return None


def _chosen_replica(target, required_mode: str,
                    replica_id: str | None) -> int | Rejection:
    """The target id of the replica a super-admin chose, or why not.

    Checked against the target's ENABLED replicas as they are now; the executor
    checks again when it runs, because a replica can be switched off, unlinked
    or promoted in between. The tier is the statement's own: a replica cannot
    run a write, and nobody should learn that at execution time."""
    if required_mode != "ro":
        return Rejection("run_on", "A replica runs read-only statements only.",
                         reason="replica_read_only")
    engine = getattr(target, "engine", None) or "postgres"
    candidates = replicas.replicas_of(target.id) if engine == "postgres" else []
    unknown = Rejection("run_on", "That replica does not belong to this connection.",
                        reason="replica_unknown")
    if not candidates:
        return unknown
    wanted = (replica_id or "").strip()
    if not wanted:
        if len(candidates) == 1:
            return candidates[0]["id"]
        return Rejection("run_on",
                         f"Choose one replica. This connection has "
                         f"{len(candidates)} replicas.",
                         reason="replica_required")
    for r in candidates:
        if str(r["id"]) == wanted:
            return r["id"]
    return unknown


def _archive_freshness(target, athena_cfg: dict) -> dict | None:
    """The freshness verdict an archive target's risk hint reports.

    The one the hourly refresh stored, read here rather than from S3 so a
    submit never waits on a GetObject. None only when the target names no
    marker. A marker that is named but has no stored verdict -- not read yet,
    or unreadable from here -- is reported as unknown: the contract has two
    answers, a date or "unknown", and saying nothing would be a third, one an
    approver could read as "nothing to worry about"."""
    if not athena_cfg.get("freshness_marker"):
        return None
    from . import athena_exec
    try:
        stored = targets.archive_freshness(target.id)
    except Exception:
        log.warning("archive freshness unreadable for target %s; reporting it "
                    "as unknown", target.id, exc_info=True)
        return athena_exec.unknown_verdict("stored verdict unreadable")
    return stored or athena_exec.unknown_verdict("not read yet")


# ---- Step 2: auto-approve resolution + INSERT (one transaction) -----------

def _recheck_open_limits(
    cur, prep: Prepared, supersedes_id: int | None
) -> Rejection | None:
    """Re-check the per-user rate limit and the duplicate guard using the
    create transaction's cursor. validate_submission() runs
    these as a separate read, so two submissions racing between that read and
    the INSERT would both pass — breaching the in-flight cap or creating
    duplicate work. Call this while holding a per-user advisory lock so the
    check and the INSERT are atomic for a given requester. An edited
    resubmission withdraws its original in the same transaction, so exclude it
    from both checks (mirrors it not counting against the user)."""
    exclude = () if supersedes_id is None else (supersedes_id,)
    extra = "" if supersedes_id is None else " AND id <> %s"

    if not admins.is_admin(prep.user_id):
        max_open = cfg.get_int("max_open_requests_per_user", 5)
        cur.execute(
            "SELECT count(*) AS n FROM requests "
            "WHERE requester_slack_id = %s "
            "  AND status IN ('pending','changes_requested','approved',"
            "                 'scheduled','executing')" + extra,
            (prep.user_id, *exclude),
        )
        open_count = cur.fetchone()["n"]
        if open_count >= max_open:
            return Rejection(
                "rate_limit",
                f"You already have {open_count} open request(s), and the "
                f"maximum is {max_open}. Wait for them to complete, or ask "
                f"an admin to cancel some.")

    cur.execute(
        "SELECT id, status FROM requests "
        "WHERE requester_slack_id = %s AND target_server_id = %s "
        "  AND database_name = %s AND query = %s "
        "  AND status IN ('pending','changes_requested','approved',"
        "                 'scheduled','executing')" + extra + " "
        "ORDER BY id DESC LIMIT 1",
        # `query` is stored masked, so the comparison is against the masked text.
        (prep.user_id, prep.target.id, prep.database,
         query_safety.mask_password_literals(prep.query), *exclude),
    )
    dup = cur.fetchone()
    if dup is not None:
        return Rejection(
            "query",
            f"You already have an active request "
            f"(#{dup['id']}, status={dup['status']}) with the same "
            f"query on this target and database. Wait for it to "
            f"complete, or cancel it before you submit again.",
            reason="duplicate")
    return None


def reserve_request_id(user_id: str) -> int:
    """Reserve the id a request WILL have, before it has any content.

    A query tab shows its number from the moment it opens, and that number has
    to be the real request id — an operator watching a slow query in a second
    window, or quoting it in chat, needs it before they submit. Handing out a
    separate "session id" and a request id later means two numbers for one
    thing.

    The row is a `draft`: no target, no database, no SQL (migration 086 relaxed
    `target_server_id` and added a CHECK that keeps every OTHER status complete).
    It is invisible to `requests_reportable`, and therefore to all 19 views that
    read requests through it — a tab somebody opened and closed is not work
    anybody submitted, and counting it would inflate every volume figure.

    Capped per user: this is reachable by anything holding a session, and a
    runaway loop should burn a bounded number of ids, not the sequence.
    """
    cap = max(1, cfg.get_int("draft_request_max_open", 50))
    with db.transaction() as cur:
        cur.execute(
            "SELECT count(*) AS n FROM requests "
            " WHERE requester_slack_id = %s AND status = 'draft'", (user_id,))
        if (cur.fetchone() or {}).get("n", 0) >= cap:
            # Reap this user's oldest drafts rather than refusing: they are
            # abandoned tabs, and failing here would block opening a new one.
            cur.execute(
                "DELETE FROM requests WHERE id IN ("
                "  SELECT id FROM requests"
                "   WHERE requester_slack_id = %s AND status = 'draft'"
                "   ORDER BY created_at LIMIT GREATEST(1, %s / 2))",
                (user_id, cap))
        cur.execute(
            "INSERT INTO requests "
            "  (requester_slack_id, target_server_id, database_name, query, status) "
            "VALUES (%s, NULL, '', '', 'draft') RETURNING id", (user_id,))
        return cur.fetchone()["id"]


def reap_stale_drafts() -> int:
    """Delete reserved ids nobody submitted. Returns how many.

    Abandoned drafts are the normal case, not a fault: people open a tab, change
    their mind, close it. Nothing is lost by deleting one — a draft has no SQL, no
    target and no audit rows, and its id was only ever a promise.

    Runs from the scheduler loop rather than a cron entry so it also works in the
    vanilla profile, and because the partial index makes it a cheap look at just
    the drafts instead of the whole table.
    """
    hours = cfg.get_int("draft_request_ttl_hours", 24)
    if hours <= 0:
        return 0
    with db.transaction() as cur:
        cur.execute(
            "DELETE FROM requests "
            " WHERE status = 'draft' "
            "   AND created_at < NOW() - make_interval(hours => %s)", (hours,))
        return cur.rowcount


def _claim_draft(cur, draft_id: int | None, user_id: str) -> int | None:
    """Delete the caller's reserved draft so its id can be reused by the real row.

    Returns the id to insert with, or None to let the sequence pick one.

    Deleting and re-inserting with the same id, rather than UPDATEing the draft
    into place, is deliberate: the two INSERTs below carry the rate-limit
    recheck, the audit rows and the auto-approve decision, and a third near-copy
    of that SQL as an UPDATE is how those three drift apart. A draft holds no
    information, so removing it loses nothing — the id was the whole point.

    Fail-open on purpose. A draft that expired, was reaped, or belongs to
    somebody else gives up the reserved number and the submission proceeds with
    a fresh one. Losing a nice-to-have id must never lose a real query.
    """
    if not draft_id:
        return None
    cur.execute(
        "DELETE FROM requests "
        " WHERE id = %s AND status = 'draft' AND requester_slack_id = %s",
        (draft_id, user_id))
    if cur.rowcount == 1:
        return draft_id
    log.info("submit: draft %s not claimable for %s; using a fresh id",
             draft_id, user_id)
    return None


def create_request(
    prep: Prepared, *, supersedes_id: int | None = None,
    draft_id: int | None = None,
) -> Outcome | Rejection:
    """Resolve auto-approval, insert the request (pending or approved/
    scheduled), write audit rows, and — for an edited resubmission —
    withdraw the superseded original in the SAME transaction.

    Returns a Rejection (not raised) if the per-user rate limit or the
    duplicate guard is tripped at INSERT time by a concurrent submission
    that raced validate_submission()."""
    # Auto-approve resolution. Two moments are checked:
    #   - decision(NOW()) — does the user qualify at submit time?
    #   - if scheduled_for is in the future, also evaluate at that moment;
    #     a grant that expires before the run time must fall back to the
    #     normal approval flow (with a note to the user).
    #
    # The decision is auto_approve.decision's, the one every announcement asks.
    # On most targets that is the best covering waiver. On an Athena archive
    # (unless its engine_config says otherwise) it is a read by an admin, the
    # owning team's lead, or the holder of a waiver that covers it, and anybody
    # else's request goes to an approver. `aa_grant` then holds the waiver, or
    # the archive rule's basis (`basis`, no waiver id). The waivers a target
    # turns away (engine_config.auto_approve: false) are kept, so that a holder
    # whose reads skip review everywhere else is told why this one waits.
    #
    # Not for a write that came through the MCP door. There a program wrote the
    # SQL, so a person must read every RW and DDL request before it runs. No
    # waiver, no super-admin self-approval and no cache hit replaces that. RO
    # keeps the person's normal rules: its result is masked, and a review for
    # each read would make the door useless. Any tier that is not exactly `ro`
    # counts as a write, so an unknown value waits for a person too.
    from . import emergency, jr_dba
    human_only = prep.origin == origins.MCP and prep.required_mode != "ro"
    # Not for an unmasked result that a Jr DBA asks for, a read included. Only
    # a super-admin takes the mask off, except on a free server and on a
    # power grant (migration 242).
    jr_power = (prep.jr and not jr_dba.is_closed(prep.target)
                and jr_dba.power(prep.user_id) is not None)
    if prep.unmasked and unmask_waits(prep.user_id, prep.target, jr=prep.jr,
                                      capped=prep.capped_unmask):
        human_only = True
    refused: list[dict] = []
    aa_now = (None if human_only else
              auto_approve.decision(prep.user_id, prep.required_mode, prep.target,
                                    prep.database, refused=refused))
    aa_warn = None
    if aa_now is None and refused:
        log.info("auto-approve: waiver %s not applied for %s on %s: auto-approve "
                 "is off for this target (engine %s)", refused[0]["id"], prep.user_id,
                 prep.target.alias, prep.target.engine)
        aa_warn = (":warning: Auto-approve is off for this connection, so this "
                   "request needs admin approval.")
    # An unmasked read on a power grant has the basis of the grant, so that
    # the run sends its notice. A masked read sends none.
    if (jr_power and prep.unmasked and aa_now is not None
            and aa_now.get("basis") == jr_dba.BASIS_READ):
        aa_now = jr_dba.basis_grant(jr_dba.BASIS_POWER, prep.required_mode,
                                    prep.target)
    aa_grant = aa_now
    if aa_now is not None and prep.sched_for is not None:
        aa_at_sched = auto_approve.decision(prep.user_id, prep.required_mode,
                                            prep.target, prep.database,
                                            at_time=prep.sched_for)
        if aa_at_sched is None:
            aa_grant = None  # fall back to normal approval
            aa_warn = (
                ":warning: Your auto-approve grant expires before the "
                "scheduled run time, so this request needs admin approval."
            )

    # Super-admins have full, self-authorized access: their OWN submissions
    # auto-approve at every tier (RO/RW/DDL), in every channel, always with a
    # full audit trail. Server-enforced from the submitter's identity — never
    # a client-supplied flag. (Scope confirmed with the operator.)
    super_auto = not human_only and admins.is_super_admin(prep.user_id)

    # Fingerprint approval cache (RO only): a repeat RO query whose
    # parameter-agnostic fingerprint matches a prior completed request
    # (same user/target/db, within TTL) auto-approves too. We still compute
    # the fingerprint so this request seeds the cache, but a super-admin
    # already auto-approves as super — matching the cache on top of that
    # would only mislabel the decision as "fingerprint" and send a redundant
    # auto-approve notification, so skip the lookup for them. Where the target
    # does not let everything skip review (an Athena archive) it is skipped for
    # everybody: the fingerprint ignores literal values, and on Athena those
    # decide how much a query scans. A member's repeat archive query is
    # reviewed again.
    #
    # The cache has three layers (auto_approve.fingerprint_cache_hit): the
    # exact fingerprint, the canonical form, and the column footprint. The
    # footprint layer starts in shadow mode: a would-be match is only stored
    # in `approval_shadow` and logged, and the request waits for an admin.
    cache_allowed = engines.auto_approve_allowed(prep.target)
    query_fingerprint: str | None = None
    canonical_fp: str | None = None
    query_fp: dict | None = None
    fp_hit: dict | None = None
    approval_shadow: dict | None = None
    if prep.required_mode == "ro":
        query_fingerprint = ast_safety.fingerprint(prep.query, engine=prep.target.engine)
        canonical_fp = ast_safety.canonical_fingerprint(prep.query, engine=prep.target.engine)
        query_fp = ast_safety.footprint(prep.query, engine=prep.target.engine)
        # The same text under another schema reads other tables, so it must
        # not match a cached approval made for the default path.
        if prep.default_schema:
            if query_fingerprint:
                query_fingerprint = query_fingerprint + "|schema=" + prep.default_schema
            if canonical_fp:
                canonical_fp = canonical_fp + "|schema=" + prep.default_schema
        if (not super_auto and not prep.jr and not prep.capped_unmask
                and aa_grant is None
                and query_fingerprint and cache_allowed):
            fp_hit = auto_approve.fingerprint_cache_hit(
                prep.user_id, prep.target.id, prep.database, query_fingerprint,
                canonical=canonical_fp, footprint=query_fp,
                default_schema=prep.default_schema, risk_summary=prep.risk_summary,
            )
            if fp_hit is not None and fp_hit.get("shadow"):
                approval_shadow = {"layer": fp_hit.get("layer"),
                                   "matched": fp_hit.get("matched") or [fp_hit["id"]]}
                log.info("approval cache (shadow): %s layer would approve %s's "
                         "query on %s/%s, matched requests %s",
                         approval_shadow["layer"], prep.user_id, prep.target.alias,
                         prep.database, approval_shadow["matched"])
                fp_hit = None
    fp_json = json.dumps(query_fp) if query_fp is not None else None
    shadow_json = json.dumps(approval_shadow) if approval_shadow is not None else None

    auto_approved = aa_grant is not None or fp_hit is not None or super_auto
    superseded_row: dict | None = None

    # `query` is stored masked; the original, if it had a password, goes to the
    # executor encrypted (query_secrets.py). The plan is masked too: EXPLAIN
    # prints a filter's constants, and `password = '...'` is one.
    stored_query, query_secret = query_secrets.split(prep.query)
    plan_json = (query_safety.mask_password_literals(json.dumps(prep.explain_plan))
                 if prep.explain_plan is not None else None)
    # Only catalog names are in it, never a value from the SQL.
    deps_json = (json.dumps(prep.ddl_dependents)
                 if prep.ddl_dependents is not None else None)

    with db.transaction() as cur:
        # Serialize this requester's concurrent submissions so the rate-limit
        # and duplicate guards cannot be raced between validate_submission()'s
        # read and this INSERT. The advisory lock is held to
        # the end of the transaction; a losing racer sees the winner's row.
        cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (prep.user_id,))
        conflict = _recheck_open_limits(cur, prep, supersedes_id)
        if conflict is not None:
            return conflict

        # An open emergency session of a Jr DBA. Asked in this transaction, so
        # a close either comes first or cancels this row.
        emergency_session: dict | None = None
        if prep.jr and not auto_approved:
            emergency_session, note = emergency.admit(cur, prep)
            if emergency_session is not None:
                aa_grant = jr_dba.basis_grant(jr_dba.BASIS_EMERGENCY, prep.required_mode,
                                              prep.target)
                auto_approved = True
            elif note:
                aa_warn = f":warning: {note}"

        # Take over the id the requester has been looking at since they opened
        # the tab, if it is still theirs to take. Inside this transaction, so a
        # rejection below leaves the draft alone.
        reserved_id = _claim_draft(cur, draft_id, prep.user_id)
        # Only mention `id` in the INSERT when there is one to force; otherwise
        # the sequence default applies exactly as before.
        id_col = "id, " if reserved_id else ""
        id_ph = "%s, " if reserved_id else ""
        id_val: tuple = (reserved_id,) if reserved_id else ()

        if auto_approved:
            # Skip the pending step and write the final approved/scheduled
            # state directly. decided_by uses the AUTO sentinel so the
            # audit + admin queries can spot it.
            new_status = "scheduled" if prep.sched_for is not None else "approved"
            # decided_by: every auto-approval uses the AUTO sentinel, super-admin
            # access included: QueryHub approves, and nobody else does. The
            # super-admin's id stays on the `submitted` row (the actor) and in
            # the details of the approval row (`authority`), so the trail still
            # shows whose authority applied.
            if aa_grant is not None:
                decided_by_id = auto_approve.AUTO_DECIDED_BY
                decided_name = auto_approve.decided_by_name_for(aa_grant)
            elif fp_hit is not None:
                decided_by_id = auto_approve.AUTO_DECIDED_BY
                decided_name = auto_approve.decided_by_name_for_fingerprint(
                    fp_hit["id"], fp_hit.get("layer", "exact"), fp_hit.get("matched"))
            else:
                decided_by_id = auto_approve.AUTO_DECIDED_BY
                decided_name = auto_approve.decided_by_name_for_super(prep.user_name, prep.user_id)
            cur.execute(
                f"INSERT INTO requests "
                f"({id_col}requester_slack_id, requester_name, target_server_id, database_name, "
                f" query, wants_result, result_format, justification, scheduled_for, "
                f" explain_plan, risk_summary, query_fingerprint, status, "
                f" decided_by_slack_id, decided_by_name, decided_at, decision_reason, "
                f" origin, engine, required_tier, unmasked, query_secret, run_on, "
                f" ai_assisted, result_to_slack, default_schema, ddl_dependents, "
                f" query_canonical_fp, query_footprint) "
                f"VALUES ({id_ph}%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, "
                f"        %s, %s, %s, NOW(), %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, "
                f"        %s::jsonb, %s, %s::jsonb) "
                f"RETURNING {REQUEST_RETURNING}",
                id_val + (
                    prep.user_id,
                    prep.user_name,
                    prep.target.id,
                    prep.database,
                    stored_query,
                    prep.wants_result,
                    prep.result_format,
                    prep.justification,
                    prep.sched_for,
                    plan_json,
                    prep.risk_summary,
                    query_fingerprint,
                    new_status,
                    decided_by_id,
                    decided_name,
                    decided_name,
                    prep.origin,
                    prep.target.engine,
                    prep.required_mode,
                    prep.unmasked,
                    query_secret,
                    prep.run_on,
                    prep.ai_assisted,
                    prep.result_to_slack,
                    prep.default_schema,
                    deps_json,
                    canonical_fp,
                    fp_json,
                ),
            )
            row = cur.fetchone()
            if row is None:
                raise RuntimeError("INSERT requests RETURNING produced no row")
            if prep.session_key and new_status == "approved":
                # Its run uses the session of the editor tab (tab_session.py).
                cur.execute("UPDATE requests SET session_key = %s WHERE id = %s",
                            (prep.session_key, row["id"]))
                row = {**row, "session_key": prep.session_key}
            jr_basis = jr_dba.stored_basis(aa_grant)
            if jr_basis is not None:
                eid = emergency_session["id"] if emergency_session else None
                cur.execute("UPDATE requests SET jr_basis = %s, emergency_id = %s "
                            " WHERE id = %s", (jr_basis, eid, row["id"]))
                row = {**row, "jr_basis": jr_basis, "emergency_id": eid}
            submit_details = {
                "target_alias": prep.target.alias,
                "database": prep.database,
                "wants_result": prep.wants_result,
                "auto_approved": True,
            }
            if prep.origin != "slack":
                submit_details["origin"] = prep.origin
                if prep.client_ip:
                    submit_details["client_ip"] = prep.client_ip
                if prep.user_agent:
                    submit_details["user_agent"] = prep.user_agent
            if prep.run_on:
                submit_details["run_on"] = prep.run_on
            if prep.ai_assisted:
                submit_details["ai_assisted"] = True
            approve_actor_name = None
            if aa_grant is not None:
                # The waiver's id, or the archive rule's basis when no waiver
                # decided: `grant_id` never names something that is not one.
                submit_details.update(auto_approve.audit_details(aa_grant))
                approve_details = {
                    **auto_approve.audit_details(aa_grant),
                    "scheduled_for": str(prep.sched_for) if prep.sched_for else None,
                }
                approve_action = "auto_approved"
            elif fp_hit is not None:
                layer = fp_hit.get("layer", "exact")
                submit_details["fingerprint_match_request_id"] = fp_hit["id"]
                submit_details["cache_layer"] = layer
                approve_details = {
                    "fingerprint_match_request_id": fp_hit["id"],
                    "cache_layer": layer,
                    "scheduled_for": str(prep.sched_for) if prep.sched_for else None,
                }
                if fp_hit.get("matched"):
                    approve_details["cache_matched_request_ids"] = fp_hit["matched"]
                approve_action = "auto_approved_fingerprint"
            else:
                # Super-admin full access, every tier. QueryHub approves under
                # the person's authority, which the details name.
                submit_details["super_admin"] = True
                approve_details = {
                    "reason": "super-admin full access",
                    "authority": prep.user_id,
                    "tier": prep.required_mode,
                    "scheduled_for": str(prep.sched_for) if prep.sched_for else None,
                }
                approve_action = "auto_approved_super"
            audit.log_in(cur, row["id"], prep.user_id, prep.user_name,
                         "submitted", submit_details)
            audit.log_in(cur, row["id"], decided_by_id, approve_actor_name,
                         approve_action, approve_details)
        else:
            cur.execute(
                f"INSERT INTO requests "
                f"({id_col}requester_slack_id, requester_name, target_server_id, database_name, "
                f" query, wants_result, result_format, justification, scheduled_for, "
                f" explain_plan, risk_summary, query_fingerprint, origin, "
                f" engine, required_tier, unmasked, query_secret, run_on, ai_assisted, "
                f" result_to_slack, default_schema, ddl_dependents, "
                f" query_canonical_fp, query_footprint, approval_shadow) "
                f"VALUES ({id_ph}%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, "
                f"        %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s::jsonb, %s::jsonb) "
                f"RETURNING {REQUEST_RETURNING}",
                id_val + (
                    prep.user_id,
                    prep.user_name,
                    prep.target.id,
                    prep.database,
                    stored_query,
                    prep.wants_result,
                    prep.result_format,
                    prep.justification,
                    prep.sched_for,
                    plan_json,
                    prep.risk_summary,
                    query_fingerprint,
                    prep.origin,
                    prep.target.engine,
                    prep.required_mode,
                    prep.unmasked,
                    query_secret,
                    prep.run_on,
                    prep.ai_assisted,
                    prep.result_to_slack,
                    prep.default_schema,
                    deps_json,
                    canonical_fp,
                    fp_json,
                    shadow_json,
                ),
            )
            row = cur.fetchone()
            if row is None:
                raise RuntimeError("INSERT requests RETURNING produced no row")
            submit_details = {
                "target_alias": prep.target.alias,
                "database": prep.database,
                "wants_result": prep.wants_result,
            }
            if prep.origin != "slack":
                submit_details["origin"] = prep.origin
                if prep.client_ip:
                    submit_details["client_ip"] = prep.client_ip
                if prep.user_agent:
                    submit_details["user_agent"] = prep.user_agent
            if prep.run_on:
                submit_details["run_on"] = prep.run_on
            if prep.ai_assisted:
                submit_details["ai_assisted"] = True
            if human_only:
                submit_details["human_approval_forced"] = True
            audit.log_in(cur, row["id"], prep.user_id, prep.user_name,
                         "submitted", submit_details)

        if supersedes_id is not None and supersedes_id != row["id"]:
            # Withdraw the edited-away original — owner + still-pending
            # enforced in the WHERE, so a race with an admin decision
            # simply leaves it in that decided state.
            cur.execute(
                f"UPDATE requests SET status = 'cancelled', "
                f" decision_reason = %s, decided_at = NOW() "
                f"WHERE id = %s AND status = 'pending' "
                f"  AND requester_slack_id = %s "
                f"RETURNING {REQUEST_RETURNING}",
                (f"superseded by request #{row['id']} (edited by requester)",
                 supersedes_id, prep.user_id),
            )
            superseded_row = cur.fetchone()
            if superseded_row is not None:
                audit.log_in(cur, supersedes_id, prep.user_id, prep.user_name,
                             "cancelled", {"by": "requester",
                                           "phase": "pending",
                                           "superseded_by": row["id"]})

    return Outcome(
        row=row,
        auto_approved=auto_approved,
        aa_grant=aa_grant,
        fp_hit=fp_hit,
        aa_warn=aa_warn,
        supersedes_id=supersedes_id,
        superseded_row=superseded_row,
    )


# ---- Step 3: notifications + dispatch --------------------------------------

def _cache_why(fp_hit: dict) -> str:
    """The requester's reason line for an approval-cache match."""
    layer = fp_hit.get("layer", "exact")
    if layer == "canonical":
        return (f"(same query as your completed request #{fp_hit['id']}, "
                "in another form)")
    if layer == "footprint":
        ids = ", ".join(f"#{n}" for n in (fp_hit.get("matched") or [fp_hit["id"]])[:5])
        return f"(your completed requests {ids} read the same columns)"
    return f"(matches your completed request #{fp_hit['id']})"


def _write_outbox_row(row: dict, prep, active_admins: list[dict]) -> None:
    """One `queryhub.request_pending` row for the IDP panel's poller: the same
    admins the Slack fan-out just DMed, and a payload of strings only."""
    try:
        db.execute(
            "INSERT INTO notification_outbox "
            "(event_type, request_id, recipients, payload) "
            "VALUES (%s, %s, %s, %s)",
            (
                "queryhub.request_pending",
                row["id"],
                [admin["slack_user_id"] for admin in active_admins],
                json.dumps({
                    # Ruling P-10: the panel decodes this into Go's
                    # map[string]string, so EVERY value must already be a
                    # string -- a bare int (requestId) or a None (tier /
                    # justification, when unset) fails the whole outbox
                    # fetch on the panel side, not just that one field, and
                    # silently stops every notification from being
                    # delivered. An absent value serialises as "" rather
                    # than null.
                    "requesterName": str(
                        row.get("requester_name") or row.get("requester_slack_id") or ""),
                    "tier": str(row.get("required_tier") or ""),
                    "target": str(prep.target.alias),
                    "justification": str(row.get("justification") or ""),
                    "requestId": str(row["id"]),
                }),
            ),
        )
    except Exception:
        log.exception(
            "failed to write notification_outbox row for request %s; the "
            "request was submitted and admins were DMed, but the IDP panel "
            "will not learn about it until an admin acts from Slack or the "
            "approvals queue", row["id"],
        )


def dispatch_and_notify(
    client,
    prep: Prepared,
    outcome: Outcome,
    *,
    dm_requester: bool = True,
) -> str:
    """Admin-facing fan-out + execution dispatch. `dm_requester=False`
    suppresses the requester-facing Slack DMs (the web UI shows status
    itself) — admin notifications and dispatch always happen.

    Returns one of: dispatched | scheduled | pending | no_admins."""
    # Imported lazily: notifications lives in the slack_app package and
    # pulls Bolt-adjacent modules the web process doesn't need at import.
    from . import executor
    from .slack_app import notifications

    row = outcome.row

    if outcome.auto_approved:
        # Each DM below has its own guard, so a Slack error cannot stop the
        # executor hand-off that follows them.
        if outcome.aa_grant is not None:
            try:
                # An emergency run has its own notices (emergency_notices.py).
                if row.get("emergency_id") is None:
                    notifications.dm_admins_auto_approved(
                        client, row, prep.target, outcome.aa_grant)
            except Exception:
                log.warning("auto-approve admin DM failed for request %s",
                            row["id"], exc_info=True)
            why = (f"({auto_approve.basis_label(outcome.aa_grant)}, "
                   f"max_tier={outcome.aa_grant['max_tier']})")
        elif outcome.fp_hit is not None:
            try:
                notifications.dm_admins_auto_approved_fingerprint(
                    client, row, prep.target, outcome.fp_hit)
            except Exception:
                log.warning("auto-approve admin DM failed for request %s",
                            row["id"], exc_info=True)
            why = _cache_why(outcome.fp_hit)
        else:
            # Super-admin self-authorized auto-approve: no grant and no
            # fingerprint match (create_request set super_auto). Full audit is
            # already written ('auto_approved_super'); there's no grant or
            # fingerprint to describe, and the super IS an admin, so skip the
            # admin auto-approve DM rather than crash on a None fingerprint.
            why = "(super-admin full access)"
        if dm_requester:
            sched_line = ""
            if row.get("scheduled_for"):
                sched_line = (
                    f"\n*Scheduled for:* `{display_time.stamp(row['scheduled_for'])}` "
                    "(auto-approved)"
                )
            try:
                notifications.dm_requester(
                    client, prep.user_id,
                    f":zap: *SQL query request `#{row['id']}` auto-approved* {why}."
                    + sched_line + "\n"
                    + notifications.request_context_with_query_md(row),
                )
            except Exception:
                log.warning("auto-approve DM to requester failed for request %s",
                            row["id"], exc_info=True)
        if prep.sched_for is None:
            executor.submit(row, client)
            return "dispatched"
        # Scheduled auto-approved — the scheduler picks it up on time.
        if dm_requester:
            try:
                notifications.dm_user_scheduled(client, row)
            except Exception:
                log.warning("scheduled DM to requester failed for request %s",
                            row["id"], exc_info=True)
        return "scheduled"

    # Captured ONCE: `notify_admins`'s DM fan-out and the notification_outbox
    # row below must name the same admins, and the only way to make that true
    # by construction (rather than by two call sites happening to agree) is
    # to decide it here and hand the same list to both. See migrations/
    # 102_notification_outbox.sql and its ruling in the PLA-479 SDD ledger.
    #
    # `notify_list` rather than `list_active`: under the new model a role can
    # say "approves for this team", and that person is not in the admins list
    # — so the one feature scoped approval exists for would never have told
    # them a request they could approve was waiting. It takes the request
    # because an approver is listed only when the request is in their scope;
    # an admin is listed either way. See admins.notify_list.
    active_admins = admins.notify_list(row)
    if not active_admins:
        if dm_requester:
            notifications.dm_requester(
                client, prep.user_id,
                f":warning: *SQL query request `#{row['id']}` saved* but no "
                "admins are configured to approve it.\n"
                + notifications.request_context_md(row)
                + "\n\nContact the DBA team.",
            )
        else:
            log.warning("request %s saved but no admins are configured", row["id"])
        return "no_admins"

    notifications.notify_admins(client, row, active_admins)
    # The request already exists and admins are already DMed by this point —
    # this insert is a best-effort extra channel (the IDP panel), not the
    # thing that makes the submission real. A failure here must not turn a
    # successful submission into a client-visible 500 (web/routes_queries.py
    # calls dispatch_and_notify with no guard of its own, after create_request
    # has already committed) or an unhandled exception in the Slack ack path.
    # Same swallow-and-log shape notify_admins already uses per-admin above:
    # a lost outbox row is recoverable (the request still surfaces in the
    # approvals queue); a false 500 sends the requester into a duplicate-
    # detection 409 on retry for a request that already succeeded.
    # Behind `idp_outbox_enabled` (default off). Nothing reads the table until
    # the panel's poller is switched on; before this switch existed every
    # pending submission wrote a row regardless, and 185 of them piled up
    # unread between 7 and 28 September 2026.
    if cfg.get_bool("idp_outbox_enabled", False):
        _write_outbox_row(row, prep, active_admins)
    if dm_requester:
        blocks = notifications.requester_card_blocks(
            row,
            status_emoji=":hourglass_flowing_sand:",
            status_text="Submitted — waiting for admin approval",
            body_extra=outcome.aa_warn,
            with_cancel=True,
        )
        notifications.dm_requester_card_tracked(
            client, row,
            text=f"SQL request #{row['id']} submitted — waiting for admin approval.",
            blocks=blocks,
        )
    return "pending"
