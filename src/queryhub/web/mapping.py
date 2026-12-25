"""Pure mapping helpers: core rows → API_CONTRACT JSON shapes.

Kept side-effect-free so the contract-critical conversions (status
strings, history rows, env labels) are unit-testable without a DB.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable

import json

import logging
import re
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from .. import config as cfg, engines, origins, pre_flight
from .. import pending_expiry, query_safety
from ..access_requests import requested_tier_of
from ..auto_approve import AUTO_DECIDED_BY, is_super_decision

log = logging.getLogger(__name__)

# Timezone the web UI renders timestamps in. bot_config
# `web_display_timezone` (an IANA name like "Europe/Istanbul"); defaults to
# UTC so a fresh install shows unambiguous times. Stored datetimes are UTC.
_TZ_CACHE: dict[str, ZoneInfo] = {}


def _display_tz() -> ZoneInfo:
    name = (cfg.get_setting("web_display_timezone", "UTC") or "UTC").strip() or "UTC"
    tz = _TZ_CACHE.get(name)
    if tz is None:
        try:
            tz = ZoneInfo(name)
        except Exception:
            tz = ZoneInfo("UTC")
        _TZ_CACHE[name] = tz
    return tz


def _to_display(dt):
    """A UTC (or naive-UTC) datetime moved into the display timezone."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(_display_tz())


def fmt_ts_ms(dt) -> str:
    """yyyy-MM-dd HH:mm:ss.fff in the display timezone (millisecond precision)."""
    d = _to_display(dt)
    return f"{d:%Y-%m-%d %H:%M:%S}.{d.microsecond // 1000:03d}" if d else ""


def fmt_time(dt) -> str:
    """HH:mm:ss in the display timezone."""
    d = _to_display(dt)
    return f"{d:%H:%M:%S}" if d else ""

# requests.status → the exact strings the frontend renders
# (pending | approved | running | done | rejected | failed).
_STATUS_TO_WEB = {
    "pending": "pending",
    "approved": "approved",
    "scheduled": "approved",            # approved, waiting for its run time
    "executing": "running",
    # The bot could not run it and a DBA has to. "running" kept the tab on a
    # spinner forever (request 8930): nothing is running, and the page has no
    # state of its own for this yet. "failed" is what the bot's attempt was;
    # the Messages tab says a DBA takes it from here, and `awaitingDba` on the
    # payload lets the page show it as its own state once it has one.
    "awaiting_dba_manual": "failed",
    "completed": "done",
    "failed": "failed",
    "rejected": "rejected",
    "changes_requested": "rejected",    # terminal for this submission; note says why
    "cancelled": "rejected",
    "expired": "rejected",
}


def status_to_web(status: str) -> str:
    return _STATUS_TO_WEB.get(status, "pending")


#: The statuses after which a request changes no more. A request that a DBA
#: runs by hand (`awaiting_dba_manual`) has not ended yet.
ENDED_STATUSES = frozenset({"completed", "failed", "rejected", "changes_requested",
                            "cancelled", "expired"})


def awaiting_dba(status: str | None) -> bool:
    """Handed to a DBA to run by hand. Shown as "failed" (see above), so this
    is the one field that tells the two apart."""
    return status == "awaiting_dba_manual"


# ---- how a request closed without running ----------------------------------
#
# `status_to_web` shows four different ends as `rejected`. A request that its
# requester withdrew then looked like a refusal by a DBA. `outcome` tells the
# four apart, and `status` keeps its values.

#: The audit action of the expiry job. The job writes it in the transaction of
#: its status change (scripts/expire_stale_pending.py).
EXPIRY_ACTION = "request_expired"
#: The audit actions of a cancel before the run. Every path that sets
#: `cancelled` writes one of them in the transaction of its status change:
#: `withdrawn` (cancellation.withdraw, from the web) and `cancelled` (the
#: Slack buttons, the web cancel of a scheduled query, and an edit that
#: replaces a pending request). An admin can cancel a scheduled run too, and
#: that also reads as `withdrawn`: a person stopped the request before it ran.
WITHDRAWAL_ACTIONS = frozenset({"withdrawn", "cancelled"})
#: The audit action of an item that a fleet run did not run, because an earlier
#: item failed and the run stops at the first failure
#: (executor.FLEET_SKIPPED_ACTION). Nobody withdrew it.
FLEET_SKIPPED_ACTION = "fleet_skipped"
#: The audit actions that `request_outcome` reads. A page asks for these only.
OUTCOME_ACTIONS = (EXPIRY_ACTION, FLEET_SKIPPED_ACTION, *sorted(WITHDRAWAL_ACTIONS))
#: The statuses whose outcome comes from the audit log. Every other status
#: gives its outcome alone.
OUTCOME_NEEDS_AUDIT = frozenset({"cancelled"})

_OUTCOME_OF_STATUS = {"rejected": "denied",
                      "changes_requested": "changes_requested"}


def request_outcome(status: str | None,
                    actions: Iterable[str | None] | None) -> str | None:
    """How a request closed without running: `withdrawn`, `expired`, `denied`,
    `changes_requested`, `skipped`, or None.

    `skipped` is an item of a fleet run that stops at the first failure: an
    earlier item failed, so this one never ran.

    None for every other status, and for a request that is still open.
    `actions` holds the audit actions of the request. Only a `cancelled`
    request needs them. The status enum has no `expired` value, so the expiry
    job sets `cancelled` and writes its own audit action.

    A `cancelled` request with no marker gives None, because nothing says how
    it closed. On the live fleet on 2026-10-22, no such request existed."""
    if status in _OUTCOME_OF_STATUS:
        return _OUTCOME_OF_STATUS[status]
    if status not in OUTCOME_NEEDS_AUDIT:
        return None
    acts = set(actions or ())
    if FLEET_SKIPPED_ACTION in acts:
        return "skipped"
    if EXPIRY_ACTION in acts:
        return "expired"
    if acts & WITHDRAWAL_ACTIONS:
        return "withdrawn"
    return None


# ---- one item of a bundle, for the fleet run page -------------------------
#
# GET /bundles/{id} gives each item one of five states. The page counts them
# ("38 ok, 3 failed, 2 not run") and names every failure.

_BUNDLE_ITEM_STATE = {
    "pending": "waiting", "approved": "waiting", "scheduled": "waiting",
    "executing": "running",
    "completed": "ok",
    "failed": "failed",
    # The bot could not run it. Nothing was applied, and a DBA must run it.
    "awaiting_dba_manual": "failed",
}

#: The order of the counts on the page.
BUNDLE_ITEM_STATES = ("ok", "failed", "not_run", "running", "waiting")


def bundle_item_state(status: str | None) -> str:
    """ok | failed | not_run | running | waiting. Every end without a run
    (denied, withdrawn, expired, skipped) is `not_run`."""
    return _BUNDLE_ITEM_STATE.get(status or "", "not_run")


_NOT_RUN_LABEL = {
    "denied": "Denied", "withdrawn": "Withdrawn", "expired": "Expired",
    "changes_requested": "Changes requested", "skipped": "Skipped",
}


def bundle_item_detail(row: dict, outcome: str | None) -> str | None:
    """One line that says why an item failed or did not run. None for an item
    that ran or still waits. The text is the request's own error or reason,
    the same text that GET /queries/{id} shows in Messages."""
    status = row.get("status")
    if status == "failed":
        return row.get("error_message") or "Execution failed."
    if status == "awaiting_dba_manual":
        why = (row.get("error_message") or "").split("—", 1)[-1].strip().rstrip(".")
        return ("QueryHub could not run this" + (f": {why}" if why else "")
                + ". A DBA must run it manually.")
    if bundle_item_state(status) != "not_run":
        return None
    reason = (row.get("error_message") or row.get("decision_reason") or "").strip()
    label = _NOT_RUN_LABEL.get(outcome or "")
    if outcome == "skipped":
        return reason or "Skipped: an earlier item failed."
    if outcome in ("denied", "changes_requested"):
        # The DBA's own note, when there is one.
        return f"{label}: {reason}" if reason else label
    if label:
        # A withdrawal and an expiry have no note to add.
        return label
    return reason or "Not run."


def bundle_counts(states: Iterable[str]) -> dict[str, int]:
    """How many items are in each state. Every state has a key."""
    out = {s: 0 for s in BUNDLE_ITEM_STATES}
    for s in states:
        out[s] = out.get(s, 0) + 1
    return out


def env_of(alias: str) -> str:
    """production | staging — drives the env dot in the UI. The fleet is
    prod-first. Anything that self-describes as test/staging is staging.

    The rule lives in `targets.environment`, because the auto-approve window
    rules ask the same question. One rule, so the dot and the rule agree."""
    from .. import targets
    return targets.environment(alias)


# One label per engine id the database accepts (the `target_servers_engine_check`
# values, which `engines.WIRED_ENGINES` mirrors). The web UI reads the engine
# icon from this text, so each label must keep the words `qhEngineId` looks for.
_ENGINE_LABELS = {"postgres": "PostgreSQL", "mssql": "SQL Server",
                  "clickhouse": "ClickHouse", "athena": "Amazon Athena"}


def engine_label(engine: str | None) -> str:
    return _ENGINE_LABELS.get((engine or "").lower(), engine or "PostgreSQL")


def approver_label(decided_by_slack_id: str | None,
                   decided_by_name: str | None,
                   name_of: "callable" = None,
                   requester_slack_id: str | None = None) -> str | None:
    """Who decided it, as a name. The auto-approver is not a person and keeps
    its own label. A super-admin's own submission approves itself. It records
    the person's id for the audit trail, but nobody approved it. A caller that
    passes the requester gets the same label for it. Everybody else goes
    through `name_of` when the caller has one, because `decided_by_name` is a
    snapshot like every other."""
    if decided_by_slack_id == AUTO_DECIDED_BY or is_super_decision(
            requester_slack_id, decided_by_slack_id, decided_by_name):
        return "auto-approve"
    if name_of:
        return name_of(decided_by_name) if decided_by_name \
            else name_of(decided_by_slack_id)
    return decided_by_name


def iso(dt: datetime | None) -> str | None:
    if not dt:
        return None
    # An aware value is shown in UTC, so the text does not depend on the DB
    # session TimeZone. A naive value is left as it is.
    if dt.tzinfo is not None and dt.utcoffset() is not None:
        dt = dt.astimezone(timezone.utc)
    return dt.isoformat()


def connection_health(row: dict | None) -> dict | None:
    """A stored health check (connection_health.by_target) as a connection
    row shows it, or None when there is no result to show."""
    if not row:
        return None
    return {"ok": bool(row["ok"]), "checkedAt": iso(row["checked_at"]),
            "failingSince": iso(row["failing_since"]), "error": row["error"]}


_SLACK_SHORTCODE = re.compile(r":[a-z0-9_'+-]+:")
_SLACK_LINK = re.compile(r"<([^|>]+)\|([^>]+)>")


def web_text(s: str | None) -> str | None:
    """Strip Slack mrkdwn artifacts (emoji shortcodes, backticks, <url|text>
    links) from a backend string so it renders cleanly in the web UI — the
    web contract must never carry Slack-only formatting. risk_summary and
    other Slack-flavored fields pass through here."""
    if not s:
        return s
    s = _SLACK_LINK.sub(r"\2", s)
    s = _SLACK_SHORTCODE.sub("", s)
    s = s.replace("`", "")
    return " ".join(s.split()).strip()


def history_entry(row: dict, alias_of: "callable",
                  state_of: "callable" = None, name_of: "callable" = None,
                  actions_of: Callable[[int], Iterable[str]] | None = None) -> dict:
    """One requests row → the /history shape.

    `state_of` says whether the caller can still reach that connection, and
    when not, why — see `_conn_state_resolver`. Optional so a caller that does
    not care (or has no viewer) keeps the old shape.

    `actions_of` gives the audit actions of a request id, for `outcome`
    (`request_outcome`). Optional for the same reason.
    """
    return {
        "id": str(row["id"]),
        "sql": row["query"],
        "connectionId": alias_of(row["target_server_id"]) or str(row["target_server_id"]),
        # ok | no_access | retired | gone. The connectionId above is a real
        # alias for the first three and the numeric id for `gone`, so this is
        # the field to branch on rather than trying to read the name.
        **({"connectionState": state_of(row["target_server_id"])}
           if state_of else {}),
        "databaseId": row["database_name"],
        "tier": request_tier(row),
        "status": status_to_web(row["status"]),
        "awaitingDba": awaiting_dba(row["status"]),
        "rowCount": row.get("row_count"),
        "createdAt": iso(row.get("created_at")),
        # Where the request came from. The page opens a tab for each request
        # from Claude, so it has to tell them apart.
        "origin": row.get("origin") or "slack",
        # The SQL came from the AI assistant of the editor. A mark only.
        "aiAssisted": bool(row.get("ai_assisted")),
        # The schema that unqualified names resolve to first, or null.
        "defaultSchema": row.get("default_schema") or None,
        # When the requester first read the request after it ended. The portal
        # keeps a request from Claude in Current session until then.
        "seenAt": iso(row.get("requester_seen_at")),
        "approver": approver_label(row.get("decided_by_slack_id"),
                                   row.get("decided_by_name"), name_of,
                                   row.get("requester_slack_id")),
        # withdrawn | expired | denied | changes_requested | null. `status`
        # shows the first four as `rejected`.
        **({"outcome": request_outcome(row.get("status"), actions_of(row["id"]))}
           if actions_of else {}),
        # How long the run took, in whole ms. Null until both ends are known.
        "durationMs": run_duration_ms(row.get("executed_at"), row.get("completed_at")),
        # The batch or fleet run that holds the request (GET /bundles/{id}).
        "bundleId": str(row["bundle_id"]) if row.get("bundle_id") else None,
    }


def run_duration_ms(executed_at, completed_at) -> int | None:
    """completed_at minus executed_at in whole ms. None when one is missing.
    Never negative: a clock skew gives 0, not a minus sign."""
    if not executed_at or not completed_at:
        return None
    try:
        return max(0, int(round((completed_at - executed_at).total_seconds() * 1000)))
    except Exception:
        return None


def saved_entry(row: dict, alias_of: "callable",
                state_of: "callable" = None) -> dict:
    """One query_favorites row → the /saved shape.

    `state_of` reports why the connection may not resolve, so a saved query
    whose server was retired can say so instead of rendering a dash.
    """
    tid = row.get("target_server_id")
    return {
        "id": str(row["id"]),
        "name": row.get("label") or (row["query"][:40] + ("…" if len(row["query"]) > 40 else "")),
        "connectionId": (alias_of(tid) if tid else None),
        **({"connectionState": state_of(tid)} if state_of else {}),
        "databaseId": row.get("database_name"),
        "defaultSchema": row.get("default_schema"),
        "sql": row["query"],
    }


def snippet_entry(row: dict, viewer: str, names: dict) -> dict:
    """One editor_snippets row → the /snippets shape.

    `mine` tells the editor which snippets the viewer can change. A shared
    snippet of another person carries the owner's name from `names`, or null.
    The owner's principal id never leaves the server."""
    mine = row["owner_id"] == viewer
    return {
        "id": str(row["id"]),
        "key": row["key"],
        "description": row.get("description"),
        "body": row["body"],
        "engine": row.get("engine"),
        "folder": row.get("folder"),
        "shared": bool(row.get("is_shared")),
        "mine": mine,
        "owner": None if mine else names.get(row["owner_id"]),
        "updatedAt": iso(row.get("updated_at")),
    }


def session_entry(row: dict) -> dict:
    """One web_saved_sessions row → the /sessions shape (always dest=server;
    local sessions never reach the server)."""
    return {
        "id": str(row["id"]),
        "name": row["name"],
        "dest": "server",
        "savedAt": iso(row.get("updated_at")),
        "tabs": [{"name": t.get("name"), "sql": t.get("sql") or "",
                  "conn": t.get("connectionId"), "db": t.get("databaseId"),
                  "autoName": t.get("autoName") is True,
                  # Only PUT /sessions/with-schema stores it.
                  **({"defaultSchema": t["defaultSchema"]}
                     if t.get("defaultSchema") else {})}
                 for t in (row.get("tabs") or [])],
    }


def scheduled_entry(row: dict, alias_of: "callable") -> dict:
    """A scheduled `requests` row → the /scheduled shape. The real scheduled
    queries live in `requests` (status='scheduled'), so the panel shows the
    genuine pending runs — not a disconnected client list."""
    sql = row["query"] or ""
    tid = row.get("target_server_id")
    first = sql.strip().splitlines()[0].strip() if sql.strip() else ""
    return {
        "id": str(row["id"]),
        "name": (first[:40] or "Scheduled query"),
        "conn": (alias_of(tid) if tid else None),
        "db": row.get("database_name"),
        "sql": sql,
        "when": iso(row.get("scheduled_for")),
        "createdAt": iso(row.get("created_at")),
        # Where the run will go, as the tab chose it (migration 137). The server
        # applies the choice at run time only while the requester is still a
        # super-admin; the panel says so beside the chip (design 2026-10-06).
        **_scheduled_run_on(row.get("run_on"), alias_of),
    }


def _scheduled_run_on(stored: str | None,
                      alias_of: "Callable[[int], str | None]") -> dict:
    """`requests.run_on` as `{runOn, replicaName}`: 'auto' | 'primary' | 'replica'."""
    if stored == "primary":
        return {"runOn": "primary", "replicaName": None}
    if stored and str(stored).startswith("replica:"):
        rid = str(stored).split(":", 1)[1]
        name = alias_of(int(rid)) if rid.isdigit() else None
        return {"runOn": "replica", "replicaName": name}
    return {"runOn": "auto", "replicaName": None}


# ---- GET /admin/queue -------------------------------------------------------

def _initials(name: str | None) -> str:
    parts = [p for p in (name or "").replace(".", " ").split() if p]
    if not parts:
        return "?"
    if len(parts) == 1:
        return parts[0][:2].upper()
    return (parts[0][0] + parts[-1][0]).upper()


def queue_estimate(row: dict) -> tuple[int | None, list[str]]:
    """`(estRows, estTables)` for a queue item, from the plan stored at submit.

    Only an engine with a PostgreSQL-style EXPLAIN stores such a plan. For any
    other engine the answer stays (None, []), as before (PLA-1592 U9)."""
    if not engines.spec(row.get("engine")).supports_explain:
        return None, []
    return pre_flight.plan_estimate(row.get("explain_plan"))


def _ddl_dependents_of(value) -> dict | None:
    """The stored `requests.ddl_dependents` as a dict, or None."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    return value if isinstance(value, dict) else None


def queue_item(row: dict, alias_of: "callable", tags_of=None,
               name_of: "callable" = None, expiry=None) -> dict:
    """One pending `requests` row → the ADMIN_API GET /admin/queue item.

    `trust` has no backend model yet (None). `estRows`/`estTables` come from
    the plan stored at submit (`explain_plan`, see `queue_estimate`), and stay
    null and [] when there is none. The render-ready `risk_summary` is
    surfaced as `riskSummary` either way.

    `tags_of` resolves the target's hosting bag SERVER-side. The client must
    not join it: an approver saying yes to a DDL is being shown where it runs,
    and a client-side join is a stale cloud name next to a DROP.

    `expiry` is `pending_expiry.window()`. With it, `expiresAt` tells when the
    expiry job may close the request. Without it, `expiresAt` is null.
    """
    tid = row.get("target_server_id")
    alias = alias_of(tid) if tid else None
    query = row.get("query") or ""
    tier = request_tier(row)
    # The stored name is a SNAPSHOT of whatever the identity source held at
    # submit time, so for a third of the queue it is a `first.last` login. The
    # roster is kept fresh for everybody, so it answers first and the snapshot
    # is the fallback -- the same order the audit trail resolves in.
    name = row.get("requester_name")
    if name_of:
        name = name_of(name) if name else name_of(row.get("requester_slack_id"))
    est_rows, est_tables = queue_estimate(row)
    return {
        "id": str(row["id"]),
        "submitter": {
            "name": name or row.get("requester_slack_id"),
            "initials": _initials(name),
            "slackId": row.get("requester_slack_id"),
            "trust": None,
        },
        "connectionId": alias or (str(tid) if tid else None),
        "databaseId": row.get("database_name"),
        "tags": (tags_of(tid) if (tags_of and tid) else {}) or {},
        "env": env_of(alias or ""),
        "tier": tier,
        "sql": query,
        "statements": len(classification_of(query)["statements"]),
        "piiCols": pii_preview(query)["columns"],
        "estRows": est_rows,
        "estTables": est_tables,
        # Same field, two names, and only one of them is honest. The write side
        # takes `justification` (POST /queries); this mapper invented `reason`
        # because it was written separately, so the approver's UI reads
        # `it.reason` for a value the requester submitted as `justification`.
        # Both are emitted while the frontend moves over; ADMIN_API.md documents
        # `reason` as the deprecated alias.
        "justification": row.get("justification"),
        "reason": row.get("justification"),
        "riskSummary": web_text(row.get("risk_summary")),
        "submittedAt": iso(row.get("created_at")),
        "escalate": tier == "DDL",
        "bundleId": row.get("bundle_id"),
        # Where this item sits in its batch, and how big the batch is, so the
        # queue can group and order them. Null for a standalone request.
        "bundlePosition": row.get("position") if row.get("bundle_id") else None,
        "bundleSize": row.get("bundle_size") if row.get("bundle_id") else None,
        "origin": (row.get("origin") or "slack"),
        # The SQL came from the AI assistant of the editor. The approver sees
        # a mark. No rule reads it.
        "aiAssisted": bool(row.get("ai_assisted")),
        # The requester asks for a result without masking (a Jr DBA). A plain
        # approve masks it. A super-admin can approve it unmasked.
        "unmaskAsked": bool(row.get("unmasked")),
        # The approver sees the schema that unqualified names resolve to.
        "defaultSchema": row.get("default_schema") or None,
        # What uses each object that a DROP or ALTER names, read at submit.
        # Null means not checked. Shape: ddl_dependents.read.
        "ddlDependents": _ddl_dependents_of(row.get("ddl_dependents")),
        "expiresAt": iso(pending_expiry.expires_at(row, expiry)),
        # Null for every item, because the queue lists pending requests only.
        # The field is here so that a queue item and GET /queries/{id} carry
        # the same fields.
        "outcome": request_outcome(row.get("status"), ()),
    }


# ---- Access control (super-admin) read shapes -------------------------------

def grant_entry(row: dict, alias_of: "callable") -> dict:
    """A user_target_grants / team_target_grants row → admin grant shape.
    The row must carry the synthesized keys `_gid` (stable id) and
    `_subject_type` ('user'|'team'), plus `subject`/`subject_name`.
    `databases` is the allowed_databases list, or "*" for unrestricted —
    grants are per-target with a db list, so there is no single databaseId.
    """
    dbs = row.get("allowed_databases")
    return {
        "id": row["_gid"],
        "subjectType": row["_subject_type"],
        "subject": row.get("subject"),
        "subjectName": row.get("subject_name"),
        "connectionId": alias_of(row.get("target_server_id"))
        or (str(row["target_server_id"]) if row.get("target_server_id") else None),
        "databases": sorted(dbs) if dbs else "*",
        "tier": (row.get("mode") or "ro").upper(),
        "grantedBy": row.get("granted_by"),
        # The resolved name, so the Granted-by column reads like the one on the
        # auto-approve table. Null for a TEAM grant — that table has no
        # granted_by column at all — and for the rows where nothing was
        # recorded. Falls back to the raw value rather than blanking, because a
        # few legacy rows hold a free-text note there instead of a principal id.
        "grantedByName": (row.get("granted_by_name")
                          or row.get("granted_by")),
        "grantedAt": iso(row.get("granted_at")),
        # Real since migration 096. It was hardcoded None because neither
        # grant table could expire — the UI column existed and was permanently
        # empty, which is a control that looks available and is not.
        "expiresAt": iso(row.get("expires_at")),
    }


def auto_grant_entry(row: dict, alias_of: "callable") -> dict:
    """One auto_approve_grants row → admin auto-grant shape. `maxRows` has
    no per-grant model (row caps live in user_row_limit_overrides), so it
    is null here."""
    return {
        "id": str(row["id"]),
        "user": row.get("slack_user_id"),
        # The id stays (it is the identity), but a person reviewing grants
        # needs the name — a raw Slack id says nothing about whose access
        # this is. Falls back to the id when the principal is not in either
        # people table, e.g. an automated granter.
        "userName": row.get("user_name") or row.get("slack_user_id"),
        "tier": (row.get("max_tier") or "ro").upper(),
        "connectionId": alias_of(row.get("target_server_id"))
        or (str(row["target_server_id"]) if row.get("target_server_id") else None),
        "databaseId": row.get("database_name"),
        "maxRows": None,
        "reason": row.get("reason"),
        "expiresAt": iso(row.get("expires_at")),
        "createdBy": row.get("granted_by"),
        "createdByName": row.get("granted_by_name") or row.get("granted_by"),
        "grantedAt": iso(row.get("granted_at")),
    }


# ---- Insights (audit / feedback) -------------------------------------------

# audit_log.action -> the contract's audit kind (approve|reject|changes|grant|
# auto|scope|kill). Only these actions surface in the admin audit trail — so a
# missing key means an entire class of activity is invisible there, which is the
# opposite of what an audit trail is for.
#
# `auto_approved_super` was missing, and it is the action that approves a
# SUPER-ADMIN's own query. The effect: everyone else's executions appeared in the
# audit view and the most privileged user's did not. Reported as "my queries do
# not show up in the audit log"; the rows were in `audit_log` all along, filtered
# out by this allow-list.
#: Actions the audit screen leaves out: the per-request lifecycle, which the
#: queue and history screens already show request by request. 17,657 of the
#: 25,890 rows in this table are these four plus their import equivalents, and
#: an audit trail that is nine parts "somebody submitted a query" is one nobody
#: reads.
#:
#: A DENYLIST, not an allowlist, and that is the whole point. The screen used
#: an allowlist of 37 action names, so of the 132 distinct actions the table
#: actually holds, 110 were invisible -- including `withdrawn`, which is how
#: this was found, and `result_unmasked`, which is a super-admin looking at
#: unmasked personal data. Every action added to the product over months was
#: silently absent until somebody thought to add its name here, and nobody
#: ever did. An audit view must fail towards showing too much.
AUDIT_EXCLUDE = frozenset({
    "submitted", "execution_started", "completed",
    "import_submitted", "import_execution_started", "import_completed",
    "cancel_requested", "scheduled_dispatched",
})

#: The audit actions that say a request did not finish. `failed` used to sit in
#: the hidden lifecycle slice above, so an error was invisible by default: a
#: person who ran a query and got `Permission denied` could not find it on the
#: screen that exists to find things. These rows are shown by default, and the
#: screen can filter to them.
AUDIT_FAILED = frozenset({
    "failed", "failed_manually", "execution_orphaned",
    "execution_runaway_stopped",
})

#: Keyword rules, tried in order, for actions this module has never been told
#: about. The dictionary below still wins where it has an entry; this is what
#: stops the next hundred actions from arriving as "other".
#:
#: The categories are the seven the screen draws, and no more: an eighth needs
#: a chip and a colour, which is a design change rather than a mapping one.
#: Connection and config work therefore lands in `scope`, which is where the
#: screen already puts anything it does not recognise.
_KIND_RULES = (
    ("team_member_idp", "grant"),
    ("team_idp_groups", "grant"),
    ("auto_approve", "auto"),
    ("pii", "grant"),
    ("grant", "grant"),
    ("revoke", "grant"),
    ("unmask", "access"),
    ("download", "access"),
    ("viewed", "access"),
    ("login", "access"),
    ("signout", "access"),
    ("withdraw", "reject"),
    ("cancel", "reject"),
    ("reject", "reject"),
    ("kill", "kill"),
)


def audit_kind(action: str) -> str:
    """The category an audit row is drawn in.

    Explicit mapping first, then keyword rules, then `scope` -- which is what
    the screen falls back to anyway, so an action nobody has classified is
    drawn consistently rather than differently.
    """
    a = (action or "").strip().lower()
    if a in AUDIT_KIND:
        return AUDIT_KIND[a]
    for needle, kind in _KIND_RULES:
        if needle in a:
            return kind
    return "scope"


AUDIT_KIND = {
    "approved": "approve", "auto_approved": "approve",
    "auto_approved_fingerprint": "approve",
    "auto_approved_super": "approve",
    "auto_approve_window_approved": "approve", "import_approved": "approve",
    "completed_manually": "approve",
    "rejected": "reject", "cancelled": "reject", "escalated_to_dba": "reject",
    "withdrawn": "reject", "cancelled_running": "reject",
    "fleet_skipped": "reject",
    "changes_requested": "changes",
    "user_grant_added": "grant", "team_grant_added": "grant",
    "team_grant_removed": "grant", "access_revoked": "grant",
    "user_grant_revoked": "grant", "user_grant_removed": "grant",
    "endpoint_provisioned": "grant", "endpoint_rejected": "reject",
    "access_request_auto_grant": "grant",
    "pii_exemption_added": "grant", "access_granted": "grant",
    "auto_approve_grant_created": "auto", "auto_approve_revoked": "auto",
    "admin_scope_set": "scope", "admin_scope_removed": "scope",
    "team_created": "scope", "team_updated": "scope",
    "team_deleted": "scope", "person_teams_set": "scope",
    "web_login": "access", "web_signout": "access",
    "slack_sql_opened": "access",
    "kill_switch_set": "kill",
    # The count of a pause. Without this entry the keyword rule `cancel`
    # would draw it as a rejected request.
    "kill_switch_cancelled": "kill",
    "emergency_opened": "scope", "emergency_extended": "scope",
    "emergency_closed": "scope",
    "admin_change_asked": "scope", "admin_change_approved": "scope",
    "admin_change_denied": "scope", "admin_change_failed": "scope",
    "admin_change_withdrawn": "scope",
}

# Friendlier event labels for actions whose raw name reads poorly. Anything not
# here falls back to the underscore→space form in admin_audit_entry.
_EVENT_LABEL = {
    "web_login": "Signed in to web",
    "web_signout": "Signed out of web",
    "slack_sql_opened": "Opened /sql in Slack",
    "user_grant_added": "User grant added",
    "user_grant_revoked": "User grant revoked",
    "user_grant_removed": "User grant revoked",
    "access_revoked": "Access revoked",
    "team_grant_added": "Team grant added",
    "team_grant_removed": "Team grant removed",
    # "kill switch cancelled" would read as "the switch went off".
    "kill_switch_cancelled": "Kill switch stopped running reads",
    "grant_expiry_changed": "User grant end changed",
    "team_grant_expiry_changed": "Team grant end changed",
    "auto_approve_disabled": "Auto-approve switched off",
    "auto_approve_enabled": "Auto-approve switched on",
    "fleet_skipped": "Not run: an earlier fleet item failed",
    "emergency_opened": "Emergency session opened",
    "emergency_extended": "Emergency session extended",
    "emergency_closed": "Emergency session closed",
    "admin_change_asked": "Change requested",
    "admin_change_approved": "Change request approved",
    "admin_change_denied": "Change request denied",
    "admin_change_failed": "Approved change failed",
    "admin_change_withdrawn": "Change request withdrawn",
    "row_limit_override_set": "Row limit set",
    "row_limit_override_removed": "Row limit removed",
}


# How a sign-in identifies itself, in words that do not collide with the
# "via <surface>" the request rows use for the SURFACE a query arrived from
# (see origins.py). Two vocabularies, deliberately kept apart:
#
#     provider  →  what proved who you are      Slack SSO / local account
#     origin    →  where the request came from   via web / via Slack
#
# One key per BUILT-IN provider (auth_providers._ALL) — a test fails if one is
# added without a label here, because the fallback below is a safety net and
# not a plan.
#
# Operator-configured OIDC providers cannot be in this map: their ids are
# chosen per deployment and only the environment knows them. They are named
# from the live registry instead, which is why `_provider_label` is a function.
#
# The fallback exists for a row written by an older or newer build than the one
# rendering it, or by a provider since removed from the environment: audit rows
# are permanent and the provider set is not. It shows "<name> sign-in" rather
# than hiding the line, because a login nobody can attribute is precisely what
# an audit reader needs to see.
_PROVIDER_LABELS = {
    "slack": "Slack SSO",
    "local": "local account",
}


def _provider_label(provider: str) -> str:
    name = str(provider).lower()
    fixed = _PROVIDER_LABELS.get(name)
    if fixed:
        return fixed
    from . import auth_providers
    try:
        if name in auth_providers.oidc_ids():
            return f"{name} SSO"
    except Exception:          # never let a label lookup break an audit page
        log.warning("provider label lookup failed for %r", name, exc_info=True)
    return f"{provider} sign-in"


def _audit_info(d: dict) -> str | None:
    """A general, human-readable detail line for an audit row, built from the
    parts of `details` that the fixed columns (actor/event/target/tier) don't
    already show — e.g. sign-in context (provider/IP/user-agent), grant scope
    (reason/expiry/allowed dbs), notes. Returns None when there's nothing extra."""
    if not isinstance(d, dict) or not d:
        return None
    bits: list[str] = []
    if d.get("provider"):
        # Name the identity provider, and do NOT say "via".
        #
        # "via" is already taken in this same list: a submitted request renders
        # "via web" or "via Slack" meaning the SURFACE it arrived from. A sign-in
        # row carries `provider`, which is the thing that proved who you are —
        # so "Signed in to web · via slack" read as a contradiction and was
        # reported as a bug. It was not: someone signed into the web app using
        # Slack SSO, which is both true and the whole point of the provider
        # registry. One word, two meanings, one list.
        bits.append(_provider_label(d["provider"]))
    if d.get("ip"):
        bits.append(f"IP {d['ip']}")
    ua = d.get("user_agent")
    if ua:
        ua = str(ua)
        bits.append(ua if len(ua) <= 72 else ua[:71] + "…")
    ad = d.get("allowed_databases")
    if isinstance(ad, list) and ad:
        bits.append("dbs: " + ", ".join(str(x) for x in ad))
    if d.get("expires_at"):
        bits.append(f"expires {str(d['expires_at'])[:16]}")
    for k in ("reason", "note"):
        if d.get(k):
            bits.append(str(d[k]))
    return " · ".join(bits) or None


def admin_audit_entry(row: dict, kind: str, alias_of: "callable",
                      name_of: "callable" = None) -> dict:
    """audit_log_reportable row (+ its LEFT JOINed request columns, prefixed
    `req_`) -> {id, requestId, time, actor, event, target, tier, rows,
    durationMs, query, kind}. Query decisions link a request (which carries the requester, target,
    tier, row count, timing and full SQL — the audit row's own details do not),
    so the table can show who ran what, where, at which tier, plus rows +
    duration + a copyable query. Grants/scopes fall back to details."""
    action = row.get("action") or ""
    event = _EVENT_LABEL.get(action, action.replace("_", " "))
    d = row.get("details") if isinstance(row.get("details"), dict) else {}
    tier = d.get("mode") or d.get("tier") or d.get("max_tier")

    req_tid = row.get("req_target_server_id")
    req_db = row.get("req_database_name")
    # The roster name beats the copy stored on the request: that copy is a
    # snapshot of whatever Slack said at submit time, so one person shows up
    # under several spellings and often under a login handle. `name_of` returns
    # the id back when it knows nobody, which is not an improvement on the
    # snapshot -- so that case keeps the snapshot.
    req_who = row.get("req_requester_name")
    req_uid = row.get("req_requester_slack_id")
    if req_uid and name_of:
        resolved = name_of(req_uid)
        if resolved and resolved != req_uid:
            req_who = resolved
    req_q = row.get("req_query")

    rows = row.get("req_row_count")
    duration_ms = None
    ex, done = row.get("req_executed_at"), row.get("req_completed_at")
    if ex and done:
        try:
            duration_ms = max(0, int((done - ex).total_seconds() * 1000))
        except Exception:
            duration_ms = None
    query = str(req_q) if req_q else None

    if req_tid or req_db or req_who:
        # A query request is linked — "<who> · <alias>/<db>" (+ tier column).
        loc = "/".join(str(b) for b in [alias_of(req_tid) if req_tid else None, req_db] if b)
        target = " · ".join(p for p in [req_who, loc] if p)
    else:
        # No linked request (grants / auto-grants / scopes / kill) — use details.
        tid = d.get("target_id") or d.get("target_server_id")
        alias = d.get("alias") or (alias_of(tid) if tid else None)
        bits = [b for b in [alias, d.get("database") or d.get("database_name")] if b]
        target = "/".join(str(b) for b in bits)
        grantee = d.get("grantee") or d.get("user") or d.get("slack_user_id")
        if grantee and name_of:
            grantee = name_of(grantee)
        if grantee:
            target = f"{grantee}" + (f" → {target}" if target else "")

    actor = row.get("actor_name") or (name_of(row.get("actor_slack_id")) if name_of
                                      else row.get("actor_slack_id")) or "system"
    if actor in ("AUTO", "auto"):
        actor = "auto-approve"
    # Surface which surface (Slack vs web) a query request came from, on the
    # info sub-line — same "via" wording as the admin DM / web queue. Only for
    # query-linked rows (grants/logins have their own info from details).
    info = _audit_info(d)
    origin = row.get("req_origin")
    if (req_tid or req_db or req_who) and origin:
        via = "via " + origins.label(origin)
        info = via if not info else f"{via} · {info}"
    return {"id": str(row["id"]), "time": iso(row.get("created_at")),
            # The REQUEST id, not this audit row's own id. Every query decision
            # belongs to a request, and the number the requester sees in their tab
            # is the one to search the log by; without it the two views of the
            # same event share no visible key. None for entries with no request
            # behind them (grants, scopes, auto-approve windows, kill switch).
            "requestId": (str(row["request_id"])
                          if row.get("request_id") is not None else None),
            "actor": actor, "event": event, "target": target,
            "tier": (str(tier).upper() if tier else None),
            "rows": rows, "durationMs": duration_ms, "query": query,
            "info": info, "kind": kind}


def feedback_entry(row: dict, name_of: "callable" = None) -> dict:
    """request_ratings_reportable row -> {id, user, score, comment, queryId, when}.

    `name_of` resolves a principal to a display name; without it the row is
    whatever the join found, which is a handle for anybody whose profile never
    carried a name."""
    who = row.get("name") or row.get("slack_user_id")
    return {
        "id": str(row["id"]),
        "user": name_of(who) if name_of else who,
        "score": row.get("rating"),
        "comment": row.get("feedback_text"),
        "queryId": str(row["request_id"]) if row.get("request_id") else None,
        "when": iso(row.get("rated_at")),
    }


#: The states of an access request, in the words the screen filters on.
#: The table stores `pending / approved / rejected`. The design calls them
#: `submitted / provisioned / rejected`, and `POST /endpoint-requests` already
#: answers `submitted`. Sending the stored word left the pending list and the
#: sidebar count empty, so a request could not be approved on the screen.
_ENDPOINT_STATUS = {
    "pending": "submitted",
    "approved": "provisioned",
    "rejected": "rejected",
    # The requester withdrew it (migration 160). Not `rejected`: no admin
    # refused it.
    "withdrawn": "withdrawn",
}


def endpoint_request_entry(row: dict, alias_of: "callable",
                           name_of: "callable" = None) -> dict:
    """One access_requests row → admin endpoint-request shape. `tier` is the
    tier Provision will grant: the requested one, RO when none was stated
    (`access_requests.requested_tier_of`, the rule `decide()` uses)."""
    status = row.get("status")
    return {
        "id": f"er_{row['id']}",
        "requester": (lambda w: name_of(w) if name_of else w)(
            row.get("requester_name") or row.get("requester_slack_id")),
        "requesterId": row.get("requester_slack_id"),
        "server": alias_of(row.get("target_server_id"))
        or (str(row["target_server_id"]) if row.get("target_server_id") else None),
        "database": row.get("database_name"),
        "tier": requested_tier_of(row).upper(),
        "reason": row.get("reason"),
        "status": _ENDPOINT_STATUS.get(status or "", status),
        "requestedAt": iso(row.get("created_at")),
    }


def own_endpoint_request_entry(row: dict, alias_of: Callable[[int | None], str | None],
                               name_of: Callable[[str], str] | None = None) -> dict:
    """One access_requests row → the requester's own list
    (GET /endpoint-requests). The admin shape, plus how the request ended.

    `decidedAt` is when an admin decided it, or when the requester withdrew
    it. `decidedBy` and `decisionNote` are null while the request is pending,
    and for a withdrawn request, because no admin decided it."""
    entry = endpoint_request_entry(row, alias_of, name_of)
    decider = row.get("decided_by_name") or row.get("decided_by_slack_id")
    entry.update({
        "decidedAt": iso(row.get("decided_at")),
        "decidedBy": name_of(decider) if (name_of and decider) else decider,
        "decisionNote": row.get("decision_reason"),
    })
    return entry


# ---- POST /queries response pieces ------------------------------------------

_PII_LABELS = {
    "email": "Email address", "phone": "Phone number", "tckn": "National ID",
    "vkn": "Tax ID", "iban": "IBAN", "card": "Card number", "name": "Name",
    "address": "Address",
}
_PII_MASK_STYLE = {
    "email": "partial", "phone": "partial", "iban": "partial",
    "card": "partial", "name": "partial",
    "tckn": "full", "vkn": "full", "address": "full",
}


def classification_of(query: str, *, engine: str = "postgres",
                      unrestricted: bool = False,
                      tier: str | None = None) -> dict:
    """Server-authoritative echo of the frontend's qhClassify shape:
    {tier, statements: [{kw, tier}], multi}.

    `tier` is the stored `requests.required_tier` when the caller has a row.
    It wins, because it is the tier the request was checked and run at.
    `unrestricted` is the requester's super-admin standing. Without it a
    super-admin's DO block is blocked, and a blocked query reports RO. Request
    20209 showed "Classified as RO" for a DO block that ran at DDL.

    The keyword of a statement is read after its comments. A script that
    starts each statement with a `--` line showed "--" as the keyword.
    """
    import sqlparse

    from .. import query_safety
    rep = query_safety.analyze(query or "", engine=engine,
                               unrestricted=unrestricted)
    statements: list[dict] = []
    if not rep.blocked and rep.statements:
        for st in rep.statements:
            kind = "ro" if st.kind == "set" else st.kind
            statements.append({"kw": (st.leading or "").upper(),
                               "tier": kind.upper()})
        derived = rep.main_tier
    else:
        for stmt in sqlparse.split(query or ""):
            body = query_safety._strip_sql_comments(stmt).strip().rstrip(";").strip()
            if not body:
                continue
            kw = body.split(None, 1)[0].upper()
            statements.append({"kw": kw, "tier": query_safety.required_mode(
                stmt, engine=engine, unrestricted=unrestricted).upper()})
        derived = query_safety.required_mode(query or "", engine=engine,
                                             unrestricted=unrestricted)
    return {
        "tier": (tier or derived or "ro").upper(),
        "statements": statements,
        "multi": len(statements) > 1,
    }


def pii_preview(query: str) -> dict:
    """Best-effort pre-execution PII hint: which referenced columns match
    the catalog + whether SELECT * appears. The authoritative masking
    happens at delivery; this mirrors it for the submit response."""
    from .. import pii
    cols: list[str] = []
    star = False
    try:
        import sqlglot
        from sqlglot import exp
        for s in sqlglot.parse(query, read="postgres"):
            if s is None:
                continue
            star = star or bool(list(s.find_all(exp.Star)))
            for c in s.find_all(exp.Column):
                if c.name:
                    cols.append(c.name)
    except Exception:
        pass  # unparseable → empty preview; execution-time masking still applies
    seen: dict[str, str] = {}
    pii_map = pii.column_pii_map(cols)
    for idx, ptype in pii_map.items():
        seen.setdefault(cols[idx].lower(), ptype)
    return {
        "columns": [
            {"col": col, "label": _PII_LABELS.get(pt, pt),
             "mask": _PII_MASK_STYLE.get(pt, "full")}
            for col, pt in seen.items()
        ],
        "star": star,
    }


# ---- GET /queries/:id pieces -------------------------------------------------

def run_ms(row: dict) -> int | None:
    a, b = row.get("executed_at"), row.get("completed_at")
    if a and b:
        return int((b - a).total_seconds() * 1000)
    return None


def audit_entries(rows: list[dict], caller_id: str) -> list[dict]:
    """audit_log slice → contract audit[] {time, actor, event}."""
    out = []
    for r in rows:
        actor = r.get("actor_slack_id")
        # Whoever the row records, the system decided. A super-admin's own id
        # stays on the row for the trail, but "you" would read as a person
        # approving the request.
        if actor == "AUTO" or r.get("action") in AUTO_APPROVAL_ACTIONS:
            label = "auto-approve"
        elif actor == caller_id:
            label = "you"
        elif actor is None or actor == "SYSTEM":
            label = "system"
        else:
            label = r.get("actor_name") or actor
        out.append({
            "time": fmt_ts_ms(r.get("created_at")),
            "actor": label,
            "event": (r.get("action") or "").replace("_", " "),
        })
    return out


def _run_notes_of(row: dict) -> dict | None:
    notes = row.get("run_notes")
    if isinstance(notes, str):
        try:
            notes = json.loads(notes)
        except Exception:
            return None
    return notes if isinstance(notes, dict) else None


def statement_kinds(row: dict) -> str:
    """The statements of a finished run by leading keyword: "4 GRANT, 2 ALTER,
    DO". Empty when the run recorded no statements."""
    notes = _run_notes_of(row) or {}
    kinds: dict[str, int] = {}
    for st in notes.get("statements") or []:
        k = (st.get("leading") or "?").upper()
        kinds[k] = kinds.get(k, 0) + 1
    return ", ".join(f"{c} {k}" if c > 1 else k
                     for k, c in sorted(kinds.items(), key=lambda kv: -kv[1]))


#: Why a run with a tab key used its own connection (tab_session.SKIP_*).
_SESSION_SKIP_TEXT = {
    "person_cap": "you already have the most tab sessions open",
    "total_cap": "QueryHub already has the most tab sessions open",
    "replica": "it ran on a chosen read replica",
    "no_role": "this connection has no super-admin role",
    "off": "tab sessions are turned off",
}


def _session_note_text(session: dict) -> str | None:
    """One Messages line about the session of the editor tab, or None."""
    state = session.get("state")
    if state == "new":
        from .. import tab_session
        minutes = max(1, round(tab_session.idle_sec() / 60))
        return ("This tab opened a new session. Temp tables, SET values and "
                "WITH HOLD cursors stay for the next run in this tab. The "
                f"session closes after {minutes} minutes without a run.")
    if state == "reused":
        return "This ran in the session of this tab."
    if state == "skipped":
        why = _SESSION_SKIP_TEXT.get(session.get("reason") or "")
        if why:
            return (f"This ran on its own connection, because {why}. "
                    f"The next run in this tab cannot see its temp tables.")
    return None


def _run_note_messages(row: dict, when: str,
                       replica_name: str | None = None) -> list[dict]:
    """The statement summary and the server's own output, for the Messages tab.

    Both exist because a script that returns no rows used to finish with one
    line saying "0 rows". Nine statements had run and the only evidence was in
    the audit log. The summary answers "did they all run"; the notices are the
    script's own voice, and for an idempotent role script they are the only
    thing that distinguishes "created" from "already there".
    """
    notes = _run_notes_of(row)
    if notes is None:
        return []

    out: list[dict] = []
    stmts = notes.get("statements") or []
    if stmts:
        parts = statement_kinds(row)
        n = len(stmts)
        # "executed", not "ran": the line above this one says "Execution
        # started", and the row's own columns are executed_at / executed_tier.
        # The `finished` step of the timeline shows the same summary.
        out.append({"time": when, "kind": "info", "step": "finished",
                    "text": f"{n} statement{'' if n == 1 else 's'} executed: {parts}."})

    # Only the AUTOMATIC routing's replica has a line here. A node a
    # super-admin chose has none: the client builds that sentence from
    # `ranOn`, and a server copy would show twice. The executor never records
    # `replica` for a chosen run, so none can appear.
    session = notes.get("session")
    if isinstance(session, dict):
        text = _session_note_text(session)
        if text:
            # `detail`: the timeline shows it under its step. A step line
            # without it is folded into the step and never shown.
            out.append({"time": when, "kind": "info", "step": "started",
                        "detail": True, "text": text})

    replica = notes.get("replica")
    if isinstance(replica, dict):
        from .. import replicas
        out.append({"time": when, "kind": "info", "step": "started",
                    "detail": True,
                    "text": replicas.served_note(replica.get("lag_s"),
                                                 replica_name)})

    for note in notes.get("notices") or []:
        sev = (note.get("severity") or "NOTICE").upper()
        text = note.get("text") or ""
        idx = note.get("i")
        where = f" (statement {idx})" if idx and len(stmts) > 1 else ""
        # `db`: the database's own output. The web UI shows these lines in
        # their own block on the request card. An older client shows them as
        # plain lines, as before.
        out.append({"time": when,
                    "kind": "err" if sev in ("WARNING", "EXCEPTION") else "info",
                    "db": True,
                    "text": f"{sev}{where}: {text}"})
    if notes.get("truncated"):
        out.append({"time": when, "kind": "info",
                    "text": "The server sent more messages than this list shows."})
    return out


def _details_of(audit_rows: list[dict], action: str) -> dict | None:
    """The details of the LAST `action` row, as a dict, or None."""
    for r in reversed(audit_rows or []):
        if r.get("action") != action:
            continue
        d = r.get("details")
        if isinstance(d, str):
            try:
                d = json.loads(d)
            except Exception:
                d = None
        return d if isinstance(d, dict) else {}
    return None


def _lag(value) -> float | None:
    try:
        return None if value is None else round(float(value), 1)
    except (TypeError, ValueError):
        return None


def ran_on(row: dict, audit_rows: list[dict], alias_of) -> dict | None:
    """`ranOn` for GET /queries/:id and each GET /history row:
    {kind, name, forced, lagSeconds}. The web client builds the "ran on"
    sentence from it; the server writes none for a forced run.

    None until the request has started running (the claim sets executed_at;
    a request refused before that never ran anywhere).

    `forced` is true only when a super-admin's choice (`requests.run_on`) was
    HONOURED, and that is read from the `execution_run_on_forced` audit row, not
    from the column: the column is intent, and the executor ignores it for a
    requester who has lost the standing -- the same split `result_unmasked`
    makes for masking. A forced replica is named; otherwise `name` is the
    connection's own name, because an automatic replica is never named.

    Also None for a read on SQL Server that nobody forced: the executor sends
    it to the availability group's readable secondary without recording which
    node served it, and "primary" would be a guess.
    """
    if not row.get("executed_at"):
        return None
    forced = _details_of(audit_rows, "execution_run_on_forced")
    if forced is not None:
        kind = "replica" if forced.get("ran_on") == "replica" else "primary"
        return {"kind": kind,
                "name": forced.get("target") or alias_of(row.get("target_server_id")) or "",
                "forced": True,
                "lagSeconds": _lag(forced.get("lag_s")) if kind == "replica" else None}
    engine = (row.get("engine") or "postgres").lower()
    if engine == "mssql" and (row.get("executed_tier") or "ro") == "ro":
        return None
    name = alias_of(row.get("target_server_id")) or ""
    if row.get("executed_target_id"):
        started = _details_of(audit_rows, "execution_started") or {}
        return {"kind": "replica", "name": name, "forced": False,
                "lagSeconds": _lag(started.get("replica_lag_s"))}
    return {"kind": "primary", "name": name, "forced": False, "lagSeconds": None}


# The three approvals that QueryHub gives by itself, at submit time: a waiver
# (or the archive rule), the fingerprint cache, and a super-admin's own access.
# The submit writes one of these audit actions for each.
AUTO_APPROVAL_ACTIONS = ("auto_approved", "auto_approved_fingerprint",
                         "auto_approved_super")


def _auto_basis(action: str, details: dict) -> str | None:
    """Why QueryHub approved it, in one phrase, from the audit row's details."""
    if action == "auto_approved_super":
        return "super-admin access"
    if action == "auto_approved_fingerprint":
        n = details.get("fingerprint_match_request_id")
        layer = details.get("cache_layer")
        if layer == "footprint":
            ids = details.get("cache_matched_request_ids") or ([n] if n is not None else [])
            return ("same columns as requests " + ", ".join(f"#{i}" for i in ids[:5])
                    if ids else "same columns as earlier requests")
        if layer == "canonical":
            return (f"same query in another form as request #{n}" if n is not None
                    else "same query in another form as an earlier request")
        return (f"same query as request #{n}" if n is not None
                else "same query as an earlier request")
    basis = details.get("basis")
    if basis:
        # The archive rule's reason, for example "archive: admin".
        text = str(basis)
        return (f"archive rule ({text[len('archive: '):]})"
                if text.startswith("archive: ") else text)
    if details.get("grant_id") is not None:
        return f"auto-approve grant #{details['grant_id']}"
    return None


def auto_approval(row: dict, audit_rows: list[dict] | None = None) -> dict | None:
    """Whether QueryHub approved this request by itself, and why:
    {"basis": phrase or None}. None means that a person decided, or nobody has.

    The audit row that the submit wrote is the exact answer. A caller without
    audit rows still gets two of the three paths from the request row. One is
    the AUTO marker. The other is a super-admin's own id with the label that
    only the submit path writes."""
    for action in AUTO_APPROVAL_ACTIONS:
        details = _details_of(audit_rows or [], action)
        if details is not None:
            return {"basis": _auto_basis(action, details)}
    if row.get("decided_by_slack_id") == AUTO_DECIDED_BY:
        return {"basis": None}
    if is_super_decision(row.get("requester_slack_id"),
                         row.get("decided_by_slack_id"),
                         row.get("decided_by_name")):
        return {"basis": "super-admin access"}
    return None


def request_tier(row: dict) -> str:
    """The tier of a request as RO, RW or DDL: the one the submit stored.

    The submit classified the whole script, statement by statement. Reading the
    stored query text again gets a script wrong: one that starts with a `DO`
    block reads as RO, so a DDL script was announced as "Submitted RO query".
    A row from before the column existed falls back to the text."""
    stored = row.get("required_tier")
    if stored:
        return str(stored).upper()
    try:
        return query_safety.required_mode(row["query"]).upper()
    except Exception:
        return "?"


def done_line(row_count: int | None, elapsed_ms: int | None) -> str:
    """The success line of the Messages tab: "184 rows in 412 ms."

    Both numbers must exist. A request with no row count or no run time (an
    older row, or a hand-run) keeps the old wording, "Done — N row(s).", so that
    the line never invents a number."""
    if row_count is None or elapsed_ms is None:
        return f"Done — {row_count if row_count is not None else '?'} row(s)."
    n = int(row_count)
    return f"{n:,} row{'' if n == 1 else 's'} in {max(0, int(elapsed_ms)):,} ms."


#: How many masked column names the line spells out. The rest become a count.
MASKED_NAMES_SHOWN = 5


def masked_line(columns: Iterable[str] | None) -> str | None:
    """"1 PII column masked: iban." for the Messages tab, or None when no column
    was masked.

    NAMES only. The argument holds column names from the header of the stored
    result, and no function on this path reads a row, so a masked VALUE cannot
    reach the line. Duplicate names count once, in first-seen order."""
    names: list[str] = []
    for c in columns or ():
        name = " ".join(str(c).split())[:60]
        if name and name not in names:
            names.append(name)
    if not names:
        return None
    n = len(names)
    more = f" and {n - MASKED_NAMES_SHOWN} more" if n > MASKED_NAMES_SHOWN else ""
    return (f"{n} PII column{'' if n == 1 else 's'} masked: "
            f"{', '.join(names[:MASKED_NAMES_SHOWN])}{more}.")


def status_messages(row: dict, audit_rows: list[dict] | None = None,
                    masked_columns: Iterable[str] | None = None,
                    replica_name: str | None = None) -> list[dict]:
    """Derived, human-readable message feed {time, kind, text} the UI
    shows under the editor. kind ∈ info | ok | err (exact strings).

    A line that the `timeline` already shows carries `step` (sent, decided,
    started or finished). The web UI hides it when it draws the timeline, so
    the same event is not listed twice. With `detail` set, the UI shows the
    text on that step's row. A client that knows neither key shows every line,
    as before.

    The first line names the request, so that the number in the tab bar and the
    number in a conversation about it are the same one.

    A request that QueryHub approved by itself was never sent to a DBA, and no
    person approved it. The feed says so, and names QueryHub as the approver.

    A finished request ends with its row count and run time ("184 rows in 412
    ms."), and, when the run masked columns, with their names
    (`masked_columns`, names only). `replica_name` names the replica that an
    automatic route used. The caller passes it only for a reader who may see
    replica names (a super-admin); with None the line stays unnamed."""
    def t(dt):
        # Full yyyy-MM-dd HH:mm:ss.fff (display tz) — the Messages tab renders
        # this verbatim, matching the audit feed and the design's client stamp.
        return fmt_ts_ms(dt)

    msgs: list[dict] = []
    tier = request_tier(row)
    auto = auto_approval(row, audit_rows)
    rid = row.get("id")
    what = f"Submitted {tier} query" + (f" as request #{rid}" if rid is not None else "")
    msgs.append({"time": t(row.get("created_at")), "kind": "info", "step": "sent",
                 "text": what + ("." if auto else " for DBA approval.")})
    status = row.get("status")
    sf = row.get("scheduled_for")
    if sf and not row.get("executed_at"):
        msgs.append({"time": t(row.get("created_at")), "kind": "info",
                     "text": f"Scheduled for {_to_display(sf):%Y-%m-%d %H:%M}. "
                             "The query runs automatically. QueryHub notifies you "
                             "when it finishes."})
    if row.get("decided_at"):
        approver = approver_label(row.get("decided_by_slack_id"),
                                  row.get("decided_by_name"))
        if status in ("rejected", "changes_requested"):
            note = row.get("decision_reason") or "No reason given."
            msgs.append({"time": t(row.get("decided_at")), "kind": "err",
                         "text": f"Rejected by {approver}: {note}"})
        elif status == "cancelled":
            msgs.append({"time": t(row.get("decided_at")), "kind": "err",
                         "text": "Cancelled."})
        elif auto:
            why = f": {auto['basis']}" if auto["basis"] else ""
            msgs.append({"time": t(row.get("decided_at")), "kind": "ok",
                         "step": "decided",
                         "text": f"Auto-approved by QueryHub{why}."})
        else:
            msgs.append({"time": t(row.get("decided_at")), "kind": "ok",
                         "step": "decided",
                         "text": f"Approved by {approver}."})
    if row.get("executed_at"):
        msgs.append({"time": t(row.get("executed_at")), "kind": "info",
                     "step": "started", "text": "Execution started."})
    if status == "completed":
        msgs.extend(_run_note_messages(row, t(row.get("completed_at")),
                                       replica_name=replica_name))
        msgs.append({"time": t(row.get("completed_at")), "kind": "ok",
                     "step": "finished",
                     "text": done_line(row.get("row_count"), run_ms(row))})
        masked = masked_line(masked_columns)
        if masked:
            msgs.append({"time": t(row.get("completed_at")), "kind": "info",
                         "text": masked})
    elif status == "failed":
        msgs.append({"time": t(row.get("completed_at") or row.get("executed_at")),
                     "kind": "err",
                     "text": row.get("error_message") or "Execution failed."})
    elif status == "awaiting_dba_manual":
        # error_message reads "requires DBA manual execution — <why>".
        why = (row.get("error_message") or "").split("—", 1)[-1].strip().rstrip(".")
        msgs.append({"time": t(row.get("executed_at")), "kind": "err",
                     "text": "QueryHub could not run this"
                             + (f": {why}" if why else "") + "."})
        msgs.append({"time": t(row.get("executed_at")), "kind": "info",
                     "text": "QueryHub applied nothing. A DBA must run it manually. "
                             "The request closes when the DBA marks it done or "
                             "failed."})
    return msgs


def db_run_ms(row: dict) -> int | None:
    """How long the query ran on the database, in milliseconds: from the first
    statement sent to the last one returned. None for a request that has no
    such record (older requests, or a run that never reached the database)."""
    a, b = row.get("db_started_at"), row.get("db_finished_at")
    if a and b and b >= a:
        return int((b - a).total_seconds() * 1000)
    return None


def timeline(row: dict, audit_rows: list[dict] | None = None,
             name_of: Callable[[str], str | None] | None = None,
             requester_slack_id: str | None = None,
             is_dba: Callable[[str], bool] | None = None) -> list[dict]:
    """The steps of one request: sent, decided, started, finished.

    A step is present when its timestamp is set, in that order. Every value is
    a string. `at` is the ISO time. `time` is the same instant in the display
    timezone, with milliseconds, in the format of the Messages lines, so that
    both lists show one clock. `decided` carries `outcome` (`approved`, or the
    value of `request_outcome`) and `by`, a person's name. QueryHub is the name
    when it approved the request by itself. `finished` carries `completed` or
    `failed`. The list holds no SQL text, no row count and no result value.

    `detail` is short plain text for the row, when there is one: the reason
    for an automatic approval ("super-admin access"), and for a completed run
    the statements by keyword ("4 GRANT, 2 ALTER, DO").

    `started` and `finished` are the run on the database when the executor
    recorded it (`db_started_at`, `db_finished_at`). An older request keeps
    the executor's own times. `finished` then carries `ms`, the execution
    time on the database, only when both database times are there.
    `decided` carries `role: "dba"` when the approver is an admin
    (`is_dba`), so the card can say "by a DBA (name)".

    The detail route serves it. The list routes do not, to keep them small."""
    def stamp(name: str, dt: datetime) -> dict:
        return {"step": name, "at": iso(dt), "time": fmt_ts_ms(dt)}

    steps: list[dict] = []
    if row.get("created_at"):
        steps.append(stamp("sent", row["created_at"]))
    if row.get("decided_at"):
        status = row.get("status")
        actions = {a.get("action") for a in (audit_rows or [])}
        auto = auto_approval(row, audit_rows)
        step = stamp("decided", row["decided_at"])
        outcome = request_outcome(status, actions)
        if outcome is None and status != "cancelled":
            outcome = "approved"
        if outcome:
            step["outcome"] = outcome
        if auto and outcome == "approved":
            step["by"] = "QueryHub"
            if auto.get("basis"):
                step["detail"] = str(auto["basis"])
        else:
            who = approver_label(row.get("decided_by_slack_id"),
                                 row.get("decided_by_name"), name_of,
                                 requester_slack_id)
            if who and who != row.get("decided_by_slack_id"):
                step["by"] = str(who)
                decider = row.get("decided_by_slack_id")
                try:
                    if decider and is_dba and is_dba(decider):
                        step["role"] = "dba"
                except Exception:
                    pass
        steps.append(step)
    started = row.get("db_started_at") or row.get("executed_at")
    if started:
        steps.append(stamp("started", started))
    finished = ((row.get("db_finished_at") if row.get("db_started_at") else None)
                or row.get("completed_at"))
    if finished:
        step = stamp("finished", finished)
        ms = db_run_ms(row)
        if ms is not None:
            step["ms"] = ms
        if row.get("status") in ("completed", "failed"):
            step["outcome"] = row["status"]
        if row.get("status") == "completed":
            kinds = statement_kinds(row)
            if kinds:
                step["detail"] = kinds
        steps.append(step)
    return steps


# ---- schema tree (SSMS-style) -----------------------------------------------

import re as _re

# The PostgreSQL pg_get_indexdef text up to the "(" of the key list. A name
# part is bare or in double quotes.
_PG_NAME = r'(?:"(?:[^"]|"")*"|[^\s"])+'
_PG_IDX_HEAD_RE = _re.compile(
    r"^\s*CREATE\s+(?P<unique>UNIQUE\s+)?INDEX\s+(?:CONCURRENTLY\s+)?(?:IF\s+NOT\s+EXISTS\s+)?"
    + _PG_NAME + r"\s+ON\s+(?:ONLY\s+)?" + _PG_NAME + r"\s+USING\s+\w+\s*\(", _re.I)
_INCLUDE_RE = _re.compile(r"\s*INCLUDE\s*\(", _re.I)
# The flags at the end of a SQL Server def (mssql_exec._CATALOG_INDEXES_SQL).
_MS_FLAGS_RE = _re.compile(r"^\s*(?P<unique>UNIQUE)?\s*(?P<pk>PRIMARY\s+KEY)?\s*$", _re.I)
_FK_RE = _re.compile(r"FOREIGN KEY\s*\((?P<cols>[^)]+)\)\s*REFERENCES\s+(?P<ref>[^\s(]+)\s*\((?P<refcols>[^)]+)\)", _re.I)


def _split_cols(s: str) -> list[str]:
    return [c.strip().strip('"') for c in s.split(",") if c.strip()]


def _paren_group(s: str, start: int, quotes: bool = True) -> tuple[str, int] | None:
    """s[start] is "(". Returns (the text inside, the index after the
    matching ")"), or None when it does not close. With `quotes`, a "(" or
    ")" inside '...' or "..." does not count."""
    depth, q = 0, None
    for j in range(start, len(s)):
        ch = s[j]
        if q:
            if ch == q:
                q = None
        elif quotes and ch in "\"'":
            q = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return s[start + 1:j], j + 1
    return None


def _split_top(s: str, quotes: bool = True) -> list[str]:
    """Splits a column list at the commas outside parentheses (and outside
    quotes when `quotes`). An expression such as coalesce(a, b) stays one
    item. A "quoted" name loses its quotes."""
    items: list[str] = []
    buf: list[str] = []
    depth = 0
    q: str | None = None
    for ch in s:
        if q:
            if ch == q:
                q = None
        elif quotes and ch in "\"'":
            q = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == "," and depth == 0:
            items.append("".join(buf))
            buf = []
            continue
        buf.append(ch)
    items.append("".join(buf))
    out: list[str] = []
    for item in (i.strip() for i in items):
        if not item:
            continue
        if quotes and _re.fullmatch(r'"(?:[^"]|"")*"', item):
            item = item[1:-1].replace('""', '"')
        out.append(item)
    return out


def parse_index(idx: dict) -> dict:
    """One schema_tables.indexes entry {name, def} → {name, cols, unique, pk,
    include}. `include` holds the INCLUDE columns, [] when there are none.

    It reads two def forms:
    - PostgreSQL (pg_get_indexdef): CREATE [UNIQUE] INDEX n ON t USING m
      (keys) [INCLUDE (cols)] [WITH ...] [WHERE ...]. `pk` is True when the
      name ends in _pkey.
    - SQL Server (mssql_exec): (keys)[ INCLUDE (cols)][ UNIQUE][ PRIMARY KEY].
      `pk` comes from the PRIMARY KEY flag.
    """
    d = (idx.get("def") or "").strip()
    name = idx.get("name") or ""
    out: dict[str, Any] = {"name": name, "cols": [], "unique": False,
                           "pk": name.endswith("_pkey"), "include": []}
    m = _PG_IDX_HEAD_RE.match(d)
    if m:
        out["unique"] = bool(m.group("unique"))
        g = _paren_group(d, m.end() - 1)
        if g:
            out["cols"] = _split_top(g[0])
            mi = _INCLUDE_RE.match(d, g[1])
            gi = _paren_group(d, mi.end() - 1) if mi else None
            if gi:
                out["include"] = _split_top(gi[0])
        return out
    if d.startswith("("):
        # SQL Server names come without quotes, so a quote char is a plain char.
        g = _paren_group(d, 0, quotes=False)
        if not g:
            return out
        cols, rest, include = _split_top(g[0], quotes=False), d[g[1]:], []
        mi = _INCLUDE_RE.match(rest)
        if mi:
            gi = _paren_group(rest, mi.end() - 1, quotes=False)
            if not gi:
                return out
            include, rest = _split_top(gi[0], quotes=False), rest[gi[1]:]
        mf = _MS_FLAGS_RE.match(rest)
        if mf:
            out.update(cols=cols, include=include, unique=bool(mf.group("unique")), pk=bool(mf.group("pk")))
    return out


def _fk_ref(fk: dict, ref: str) -> str:
    """The referenced table of one FK as 'schema.table', or 'table' when no
    schema is known. The def names the schema only when the catalog session
    could not see the table without it. The `ref_schema` key of newer
    snapshots fills the gap. Older snapshots keep the bare name."""
    parts = [p.strip('"') for p in ref.split(".") if p]
    if not parts:
        return ""
    if len(parts) >= 2:
        return f"{parts[-2]}.{parts[-1]}"
    schema = fk.get("ref_schema")
    return f"{schema}.{parts[-1]}" if schema else parts[-1]


def fk_map(foreign_keys) -> dict[str, str]:
    """table.foreign_keys jsonb → {local_col: 'schema.reftable.refcol'}, for
    the column-level `fk` hint. The schema is kept, so a client can tell two
    tables with one name apart. It is 'reftable.refcol' only when the
    snapshot does not know the schema."""
    out: dict[str, str] = {}
    for fk in foreign_keys or []:
        m = _FK_RE.search(fk.get("def") or "")
        if not m:
            continue
        locals_ = _split_cols(m.group("cols"))
        refs = _split_cols(m.group("refcols"))
        ref_tbl = _fk_ref(fk, m.group("ref") or "")
        if not ref_tbl:
            continue
        for i, lc in enumerate(locals_):
            rc = refs[i] if i < len(refs) else (refs[0] if refs else "")
            out[lc] = f"{ref_tbl}.{rc}"
    return out


def fk_groups(foreign_keys) -> dict[str, list[str]]:
    """table.foreign_keys jsonb → {local_col: [all local cols of its FK]},
    for FKs with two or more columns only. A client joins on all the pairs
    of a composite FK, never on a part of it."""
    out: dict[str, list[str]] = {}
    for fk in foreign_keys or []:
        m = _FK_RE.search(fk.get("def") or "")
        if not m:
            continue
        locals_ = _split_cols(m.group("cols"))
        if len(locals_) < 2:
            continue
        for lc in locals_:
            out[lc] = list(locals_)
    return out
