"""Admin-driven access grants — the WRITE side of the /sql grant + /sql
revoke tools. (teams.py resolves grants for query auth; this module hands
them out.)

Granting access also whitelists the user: a user_target_grants row is
dormant unless the person is an enabled `requesters` row, because
requesters gates /sql entry before any grant is consulted. So grant()
upserts both in one transaction — the manual two-step that used to be
done by hand.

Authorization: an admin may grant only if they are a super-admin
(unscoped) or carry admins.can_grant, and only up to their own max_tier
(a super-admin's max_tier is NULL = unlimited). Callers must enforce
this via authz() before calling grant().

A grant can carry an auto-approve waiver (`auto_approve_tier`), written in the
SAME transaction as the grant, so the two cannot be half-applied. The waiver
goes into the legacy `auto_approve_grants` table; the migration-109 mirror
projects it into `access_grant`. A waiver the person already holds, equal or
broader, is not written again — see `covering_waiver`.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

from . import display_time
from . import auto_approve, auto_approve_limits, db, local_users
from . import slack_client

log = logging.getLogger(__name__)

_TIER_RANK = {"ro": 0, "rw": 1, "ddl": 2}

# Fallback only — use control_plane_target_ids(). Hardcoding 1 was true of the
# author's install and of nothing else: on a fresh install target 1 is whatever
# the operator registered first, so the documented promise that "the bot's own
# control-plane DB is never grantable" held nowhere else. A DDL grant there
# means editing `audit_log` and `admins`.
CONTROL_PLANE_TARGET_ID = 1


def control_plane_target_ids() -> set[int]:
    """Target ids that can reach the bot's OWN metadata database.

    1. bot_config `control_plane_target_ids` (comma-separated) wins, for setups
       auto-detection can't see: a pooler, a CNAME, a proxy.
    2. Otherwise detect it: targets whose host+port match BOT_DB_* and whose
       default database is the metadata database. If a same-host target points
       at a different default database, it still counts — a grant there with an
       unrestricted database scope reaches the metadata DB anyway, so this
       errs toward refusing to grant.

    Returns an empty set only when there is genuinely no such target."""
    from . import config as cfg

    try:
        raw = (cfg.get_setting("control_plane_target_ids", "") or "").strip()
    except Exception:
        raw = ""
    if raw:
        explicit = {int(p.strip()) for p in raw.split(",") if p.strip().isdigit()}
        if explicit:
            return explicit

    env = cfg.ENV
    host = (getattr(env, "bot_db_host", "") or "").strip().lower()
    name = (getattr(env, "bot_db_name", "") or "").strip().lower()
    if not host or not name:
        return {CONTROL_PLANE_TARGET_ID}
    try:
        rows = db.fetch_all(
            "SELECT id, default_database FROM target_servers "
            "WHERE lower(host) = %s AND port = %s",
            (host, int(getattr(env, "bot_db_port", 5432) or 5432)),
        )
    except Exception:
        log.warning("control-plane target detection failed; falling back to "
                    "id %s", CONTROL_PLANE_TARGET_ID, exc_info=True)
        return {CONTROL_PLANE_TARGET_ID}
    exact = {r["id"] for r in rows
             if (r["default_database"] or "").strip().lower() == name}
    if exact:
        return exact
    return {r["id"] for r in rows}


#: Lowest first — the ceiling comparison and `allowed_tiers` share this order.
_TIER_ORDER = ("ro", "rw", "ddl")


def authz(principal_id: str) -> dict | None:
    """Grant capability for an admin, or None if they can't grant at all.
    Returns {'super': bool, 'max_tier': str|None}. max_tier None = unlimited.
    """
    from . import teams as teams_mod
    if teams_mod.use_v2():
        return _authz_v2(principal_id)
    return _authz_legacy(principal_id)


def _authz_legacy(principal_id: str) -> dict | None:
    # A scope whose end has passed (migration 147) grants nothing, as the
    # new model's `_authz_v2` reads only live role rows.
    row = db.fetch_one(
        "SELECT can_grant, max_tier, "
        "  (max_tier IS NULL AND scope_team_ids IS NULL "
        "   AND scope_target_ids IS NULL) AS is_super "
        "FROM admins WHERE slack_user_id = %s AND enabled "
        "  AND (expires_at IS NULL OR expires_at > NOW())",
        (principal_id,),
    )
    if row is None:
        return None
    if not (row["is_super"] or row["can_grant"]):
        return None
    return {"super": row["is_super"], "max_tier": row["max_tier"]}


def _authz_v2(principal_id: str) -> dict | None:
    """The same question, asked of the nine-table model.

    `granter` existed in that model's vocabulary and NOTHING read it — the
    authority was still decided by `admins.can_grant`, so a role the Roles
    screen displayed decided nothing. That is the seam this codebase has been
    closing all week: a screen reading one model while the rule reads the other.

    Fleet-wide with no ceiling is the definition of super here, exactly as the
    legacy row's `is_super` expression says. A `granter` row grants the
    capability without the ceiling being expressible on it — the schema forbids
    `max_tier` on a granter — so a granter who also holds a capped admin row
    keeps that cap, and the LOWEST cap wins.
    """
    rows = db.fetch_all(
        "SELECT ra.role, ra.all_teams, ra.all_targets, ra.max_tier "
        "  FROM role_assignment ra "
        "  JOIN principal p ON p.id = ra.principal_id "
        "  JOIN principal_identity i ON i.principal_id = p.id "
        "   AND i.provider = 'slack' AND NOT i.is_deleted "
        " WHERE i.external_id = %s AND p.enabled "
        "   AND NOT ra.is_deleted AND ra.revoked_at IS NULL "
        "   AND (ra.valid_until IS NULL OR ra.valid_until > NOW())",
        (principal_id,),
    )
    if not rows:
        return None
    is_super = any(r["role"] == "admin" and r["all_teams"] and r["all_targets"]
                   and r["max_tier"] is None for r in rows)
    if not (is_super or any(r["role"] == "granter" for r in rows)):
        return None
    caps = [r["max_tier"] for r in rows if r["role"] == "admin" and r["max_tier"]]
    ceiling = None if is_super else (
        min(caps, key=lambda t: _TIER_ORDER.index(t)) if caps else None)
    return {"super": is_super, "max_tier": ceiling}


def allowed_tiers(cap: dict) -> list[str]:
    """Tiers this granter may hand out, lowest-first."""
    if cap.get("max_tier") is None:      # super-admin / unlimited
        return ["ro", "rw", "ddl"]
    ceiling = _TIER_RANK.get(cap["max_tier"], 0)
    return [t for t, r in sorted(_TIER_RANK.items(), key=lambda kv: kv[1])
            if r <= ceiling]


# ---------------------------------------------------------------------------
# auto-approve that rides with a grant
# ---------------------------------------------------------------------------

#: The tiers a waiver written with a grant may carry. DDL is not one of them:
#: a schema change is always looked at by a person, and no screen offers it.
_WAIVER_TIERS = ("ro", "rw")


def check_waiver_tier(mode: str, auto_approve_tier: str | None) -> str | None:
    """The waiver tier to write beside a `mode` grant, or None for no waiver.

    Raises ValueError for DDL, for an unknown tier, and for a tier above the
    grant's own. A waiver above the access it comes with would never apply as
    written — the submit decision caps a waiver at the access (access.py,
    rule 1) — so it would read as more than it does.
    """
    if auto_approve_tier is None:
        return None
    tier = str(auto_approve_tier).strip().lower()
    if tier == "ddl":
        raise auto_approve_limits.TierRefused(
            "tier_not_allowed", auto_approve_limits.TIER_MESSAGE)
    if tier not in _WAIVER_TIERS:
        raise ValueError(f"Auto-approve tier must be RO or RW, not "
                         f"{auto_approve_tier!r}.")
    grant_tier = (mode or "").strip().lower()
    if grant_tier not in _TIER_RANK:
        raise ValueError(f"Unknown grant tier {mode!r}.")
    if _TIER_RANK[tier] > _TIER_RANK[grant_tier]:
        raise ValueError(f"Auto-approve up to {tier.upper()} is above the "
                         f"{grant_tier.upper()} access it comes with. Pick "
                         f"{grant_tier.upper()} or lower.")
    return tier


def check_waiver_end(auto_approve_tier: str | None, expires_at) -> None:
    """Refuse a waiver that would have no end, or too long an end.

    A waiver written with a grant takes the grant's end. A grant may have no
    end, but an auto-approve rule may not (`auto_approve_limits`). So when a
    waiver is asked for, the grant needs an end that a rule can have. Raises
    `auto_approve_limits.EndRefused`, a ValueError. No waiver asked for, no
    check: a grant with no end stays possible.

    Called before anything is written, as `check_waiver_tier` is, and again
    where the waiver row is written (`_write_waivers`)."""
    if auto_approve_tier is None:
        return
    auto_approve_limits.check_end(expires_at)


def waiver_reason(reason: str | None) -> str:
    """The reason a waiver written with a grant carries: the grant's own."""
    why = (reason or "").strip()
    return f"auto-approve with the grant: {why}" if why else "auto-approve with the grant"


def normalise_databases(databases: list[str] | None) -> list[str] | None:
    """A grant's database list, or None for every database.

    Each name goes through `auto_approve.normalise_scope`, so `*` (or any other
    spelling of "every database") means every database instead of a database
    literally named `*`, which is accepted, listed, and matches nothing. The
    web grant form's "All databases" is `['*']`. One such entry makes the named
    ones beside it redundant.
    """
    names = [auto_approve.normalise_scope(d) for d in (databases or [])]
    if not names or None in names:
        return None
    return list(dict.fromkeys(n for n in names if n is not None))


def waiver_scopes(databases: list[str] | None) -> list[str | None]:
    """One waiver per granted database; [None] when the grant covers them all."""
    names = normalise_databases(databases)
    return [None] if names is None else list(names)


def _aware(at):
    """A naive datetime read as UTC, so it compares with the stored ones."""
    if at is not None and at.tzinfo is None:
        return at.replace(tzinfo=timezone.utc)
    return at


def covering_waiver(rows: list[dict], tier: str, target_id: int | None,
                    database_name: str | None, expires_at=None) -> dict | None:
    """The row in `rows` that already covers a new waiver of this shape, or None.

    Covering means equal or broader on every axis:
      - scope and tier by `auto_approve.grant_covers`, the rule the submit
        decision itself applies: a NULL target is every target, a NULL database
        is every database, and the tier ranks at least as high;
      - time: it has started, it has not ended, and it does not end before the
        new one would (no end date is only covered by no end date).

    Writing a waiver that an existing one already covers changes no decision.
    It only adds a row, and those rows pile up: 28 per-server waivers once sat
    under a fleet-wide one that made every one of them redundant.

    `rows` are in `auto_approve.active_grants`' shape. The broadest match is
    returned, so a message can name the row that actually does the work.
    """
    now = datetime.now(timezone.utc)
    want_end = _aware(expires_at)

    def broadness(r):
        tid = r.get("target_server_id")
        return (tid is not None,
                tid is not None and r.get("database_name") is not None,
                r.get("expires_at") is not None,
                -_TIER_RANK.get(r.get("max_tier") or "", -1))

    for r in sorted(rows, key=broadness):
        if not auto_approve.grant_covers(r, tier, target_id, database_name):
            continue
        starts, ends = _aware(r.get("starts_at")), _aware(r.get("expires_at"))
        if starts is not None and starts > now:
            continue
        if ends is not None and (ends <= now or want_end is None or ends < want_end):
            continue
        return r
    return None


def _until(at) -> str:
    if at is None:
        return "no expiry"
    return f"until {display_time.stamp(at)}"


def describe_waiver(row: dict) -> str:
    """One plain line naming a waiver, for a message saying why nothing was written."""
    from . import targets as _targets
    tid = row.get("target_server_id")
    if tid is None:
        where = "every server they can reach"
    else:
        t = _targets.get(tid)
        alias = t.alias if t else f"target {tid}"
        where = (f"{alias}/{row['database_name']}" if row.get("database_name")
                 else f"all databases on {alias}")
    return (f"auto-approve #{row['id']} (up to {(row.get('max_tier') or 'ro').upper()} "
            f"on {where}, {_until(row.get('expires_at'))})")


def _waiver_plan(grantee_id: str, tier: str, target_id: int,
                 databases: list[str] | None, expires_at) -> list[dict]:
    """The waivers one grant carries: each database, and what already covers it.

    Read before the transaction opens, so a refusal never holds one open. A
    TEAM's waiver is left out of what counts as covering: this grant is the
    person's own, and their own grant on a server displaces their teams' rows
    there, waivers included (access.py, rule 4). The team's waiver stops
    reaching them the moment this grant commits.

    A held waiver covers only where it may decide (`auto_approve.waiver_applies`):
    on a target whose engine_config turns auto-approve off it decides nothing,
    so "already covered" would be false there.
    """
    from . import targets as _targets
    target = _targets.get(target_id)
    held = [r for r in auto_approve.active_grants(grantee_id)
            if r.get("team_id") is None
            and auto_approve.waiver_applies(target, r)]
    return [{"database": d,
             "covered_by": covering_waiver(held, tier, target_id, d, expires_at)}
            for d in waiver_scopes(databases)]


def _write_waivers(cur, *, plan: list[dict], tier: str, granter_id: str,
                   granter_name: str | None, grantee_id: str, target_id: int,
                   reason: str | None, expires_at) -> dict:
    """Write the planned waivers on the grant's own cursor, one audit row each.

    Same transaction as the grant: a waiver that fails to write takes the
    grant with it, and a grant that fails takes its waiver. The row goes to the
    legacy table, which the migration-109 mirror projects into `access_grant`
    with `auto_approve` set — never written into the new model for a person
    directly, so the mirror stays the one writer of their rows there.
    """
    written: list[dict] = []
    skipped: list[dict] = []
    # The row below is an auto-approve rule made in the app, so it needs an end.
    # Checked here too, where the row is written, so that a caller that skipped
    # `check_waiver_end` cannot write one with no end.
    auto_approve_limits.check_end(expires_at)
    auto_approve_limits.check_tier(tier)
    for item in plan:
        cover = item["covered_by"]
        if cover is not None:
            by = describe_waiver(cover)
            skipped.append({"database": item["database"], "covered_by": str(cover["id"]),
                            "by": by, "reason": "already covered by " + by})
            continue
        cur.execute(
            "INSERT INTO auto_approve_grants "
            "  (slack_user_id, max_tier, target_server_id, database_name, "
            "   expires_at, reason, granted_by) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (grantee_id, tier, target_id, item["database"], expires_at,
             waiver_reason(reason), granter_id))
        wid = cur.fetchone()["id"]
        cur.execute(
            "INSERT INTO audit_log (actor_slack_id, actor_name, action, details) "
            "VALUES (%s, %s, 'auto_approve_granted', %s::jsonb)",
            (granter_id, granter_name, json.dumps({
                "user": grantee_id, "target_id": target_id,
                "database": item["database"], "tier": tier, "grant_id": wid,
                "with_grant": True,
                "expires_at": _aware(expires_at).isoformat() if expires_at else None,
            })))
        written.append({"id": str(wid), "database": item["database"]})
    return {"tier": tier, "written": written, "skipped": skipped}


class PersonDisabled(Exception):
    """A grant was asked for a disabled person. A grant never enables anyone.

    `people` is a list of {"principal", "name"}. `message` is the text for a
    user: it names the people and says what to do."""

    def __init__(self, people: list[dict]):
        self.people = people
        names = [p.get("name") or p["principal"] for p in people]
        if len(names) == 1:
            self.message = ("This person is disabled. Enable the person "
                            "first, then grant access.")
        else:
            self.message = (f"These people are disabled: {', '.join(names)}. "
                            "Enable them first, then grant access.")
        super().__init__(self.message)


def disabled_people(cur, principal_ids: list[str], lock: bool = True) -> list[dict]:
    """The disabled people among `principal_ids`, as {"principal", "name"}.

    Disabled means a `requesters` row with enabled = FALSE, and the person is
    not an admin (the rule of `service_writes.person_state`). A person with no
    row is new and is not listed. With `lock` the rows are locked, so a
    concurrent disable waits for the caller's transaction."""
    ids = list(dict.fromkeys(principal_ids))
    if not ids:
        return []
    cur.execute(
        "SELECT slack_user_id, name FROM requesters "
        " WHERE slack_user_id = ANY(%s) AND NOT enabled "
        " ORDER BY slack_user_id" + (" FOR UPDATE" if lock else ""),
        (ids,))
    rows = cur.fetchall() or []
    if not rows:
        return []
    from . import admins   # lazy: admins imports this module's neighbours
    return [{"principal": r["slack_user_id"], "name": r.get("name")}
            for r in rows if not admins.is_admin(r["slack_user_id"])]


def find_disabled_people(principal_ids: list[str]) -> list[dict]:
    """Read-only `disabled_people` in its own transaction, with no row lock.

    For a pre-check that runs before the grant itself, for example the Slack
    modal. The grant still checks again, under a lock."""
    with db.transaction() as cur:
        return disabled_people(cur, principal_ids, lock=False)


def grant(
    *,
    granter_id: str,
    granter_name: str | None,
    grantee_id: str,
    grantee_profile: dict,
    target_id: int,
    mode: str,
    databases: list[str] | None,
    reason: str | None,
    notify: bool = True,
    expires_at=None,
    auto_approve_tier: str | None = None,
) -> dict:
    """Whitelist a NEW person (create an enabled requester row) + upsert the
    user_target_grants row + audit, in one transaction. `grantee_profile`
    carries name / email / tz pulled from Slack so a freshly-whitelisted user
    gets a complete row. `databases` None/empty = all databases on the
    target. Returns a summary dict.

    A grant never enables anyone. It raises PersonDisabled, before anything is
    written, when the grantee is a disabled person (a disabled requester who
    is not an admin). Only the People screen "Enable" turns a person on.

    When `notify` (default), the grantee gets a DM that they were granted
    access — so ANY grant path (a script, a one-off, the Slack modal)
    tells the user. The Slack /sql grant handler passes notify=False and
    sends its own combined DM (one message covering all picked targets).

    `auto_approve_tier` ('ro' / 'rw') also writes an auto-approve waiver for
    the same target, databases and expiry, in the same transaction: one row per
    granted database, none where a live waiver of theirs already covers it.
    ValueError, before anything is written, for a tier above the grant's or
    DDL. The summary's `auto_approve` says what was written and what was
    skipped, and why; it is None when no waiver was asked for.

    Raises PermissionError for a target that reaches the bot's own metadata
    database. That check lives HERE, not in the callers, because the Slack
    modal had it and the web admin panel did not — so the same operation was
    blocked in one UI and allowed in the other. Any future path is covered by
    construction. A grant there would let someone rewrite `audit_log` and
    `admins`, i.e. edit the record of what they did."""
    if target_id in control_plane_target_ids():
        raise PermissionError(
            "This target is the bot's own control-plane database; granting "
            "access to it would allow tampering with the audit log and the "
            "admin list.")
    waiver_tier = check_waiver_tier(mode, auto_approve_tier)
    check_waiver_end(waiver_tier, expires_at)
    plan = (_waiver_plan(grantee_id, waiver_tier, target_id, databases, expires_at)
            if waiver_tier else None)

    waived = None
    with db.transaction() as cur:
        # This path notifies on its own (notify_grantee / the modal's
        # combined DM) — keep the auth-event outbox from double-DMing.
        cur.execute("SET LOCAL app.auth_dm_suppress = 'on'")
        row, whitelisted_now = _write_grant(
            cur, granter_id=granter_id, granter_name=granter_name,
            grantee_id=grantee_id, grantee_profile=grantee_profile,
            target_id=target_id, mode=mode, databases=databases,
            reason=reason, expires_at=expires_at,
            audit_extra=_plan_audit(waiver_tier, plan))
        if plan is not None and waiver_tier is not None:
            waived = _write_waivers(
                cur, plan=plan, tier=waiver_tier, granter_id=granter_id,
                granter_name=granter_name, grantee_id=grantee_id,
                target_id=target_id, reason=reason, expires_at=expires_at)
    log.info("access_granted: %s -> %s target=%s mode=%s by=%s",
             granter_id, grantee_id, target_id, mode, granter_id)
    if notify:
        from . import targets as _targets
        t = _targets.get(target_id)
        notify_grantee(grantee_id, granter_id,
                       [t.alias if t else str(target_id)],
                       row["mode"], row["allowed_databases"], whitelisted_now,
                       auto_approve_tier=_notified_tier(waived))
    return {"mode": row["mode"], "databases": row["allowed_databases"],
            "whitelisted_now": whitelisted_now, "auto_approve": waived}


def _plan_audit(tier: str | None, plan: list[dict] | None) -> dict | None:
    """What the grant's own audit row says about the waiver it came with.

    The skipped ones have no audit row of their own, so this is where the
    trail records that auto-approve was asked for and which row already did it.
    """
    if not tier or plan is None:
        return None
    covered = [str(p["covered_by"]["id"]) for p in plan if p["covered_by"] is not None]
    return {"auto_approve": tier,
            **({"auto_approve_covered_by": covered} if covered else {})}


def _notified_tier(waived: dict | None) -> str | None:
    """The tier the grantee's DM mentions: only when a waiver was written."""
    return waived["tier"] if waived and waived["written"] else None


def grant_in(cur, *, granter_id: str, granter_name: str | None, grantee_id: str,
             grantee_profile: dict, target_id: int, mode: str,
             databases: list[str] | None, reason: str | None, expires_at,
             audit_actor_id: str | None = None,
             audit_actor_name: str | None = None,
             audit_extra: dict | None = None):
    """One grant, with no waiver, on a caller's cursor and in its transaction.

    For a caller that writes another row in the same transaction: the service
    door writes its Idempotency-Key answer beside the grant. The control-plane
    target is refused here too, as in `grant()`. The grantee's DM is the
    caller's job, after the commit, so the auth-event DM is suppressed.

    `granter_id` is the person who decided: the row's `granted_by`. The audit
    actor is `audit_actor_id` when it is set, for example `svc:<name>`.
    Returns (the grant row, whitelisted_now). Raises PersonDisabled when the
    grantee is disabled: a grant never enables a person."""
    if target_id in control_plane_target_ids():
        raise PermissionError(
            "This target is the bot's own control-plane database; granting "
            "access to it would allow tampering with the audit log and the "
            "admin list.")
    cur.execute("SET LOCAL app.auth_dm_suppress = 'on'")
    return _write_grant(
        cur, granter_id=granter_id, granter_name=granter_name,
        grantee_id=grantee_id, grantee_profile=grantee_profile,
        target_id=target_id, mode=mode, databases=databases, reason=reason,
        expires_at=expires_at, audit_extra=audit_extra,
        audit_actor_id=audit_actor_id, audit_actor_name=audit_actor_name)


def _write_grant(cur, *, granter_id, granter_name, grantee_id, grantee_profile,
             target_id, mode, databases, reason, expires_at, audit_extra=None,
             audit_actor_id=None, audit_actor_name=None):
    """The three statements one grant is made of, on a caller's cursor.

    Split out so several grants can share ONE transaction: granting the same
    access to five people is one act, and five transactions can leave three
    written and two not — a half-applied authorization is not something anyone
    can repair from the grants table, because nothing there records what was
    intended. `grant()` keeps its own transaction for the single case.

    `audit_extra` is merged into the audit row's details. The audit actor is
    the granter unless `audit_actor_id` names another one.

    A grant never enables a person. Raises PersonDisabled, before any write,
    when the grantee is disabled. A person with no `requesters` row is new:
    the grant creates the row, enabled. Only the People screen "Enable"
    turns a disabled person back on."""
    off = disabled_people(cur, [grantee_id])
    if off:
        raise PersonDisabled(off)
    name = grantee_profile.get("name")
    email = grantee_profile.get("email")
    tz = grantee_profile.get("tz")
    dbs = normalise_databases(databases)

    cur.execute(
        "INSERT INTO requesters "
        "  (slack_user_id, email, name, enabled, added_at, added_by, tz, "
        "   bypass_team_grants) "
        "VALUES (%s, %s, %s, TRUE, NOW(), %s, %s, FALSE) "
        "ON CONFLICT (slack_user_id) DO UPDATE "
        "  SET email = COALESCE(requesters.email, EXCLUDED.email), "
        "      name  = COALESCE(requesters.name,  EXCLUDED.name), "
        "      tz    = COALESCE(requesters.tz,    EXCLUDED.tz) "
        "RETURNING (xmax = 0) AS inserted",
        (grantee_id, email, name, granter_id, tz),
    )
    whitelisted_now = bool(cur.fetchone()["inserted"])

    cur.execute(
        "INSERT INTO user_target_grants "
        "  (slack_user_id, target_server_id, allowed_databases, mode, "
        "   granted_at, granted_by, revoked_at, expires_at) "
        "VALUES (%s, %s, %s, %s, NOW(), %s, NULL, %s) "
        "ON CONFLICT (slack_user_id, target_server_id) DO UPDATE "
        "  SET allowed_databases = EXCLUDED.allowed_databases, "
        "      mode = EXCLUDED.mode, granted_at = NOW(), "
        "      granted_by = EXCLUDED.granted_by, revoked_at = NULL, "
            # Re-granting REPLACES the expiry, including clearing it: an admin
            # re-issuing a grant with no date means "no date", not "keep the
            # old one". The alternative silently preserves a lapse the admin
            # thought they had just removed.
        "      expires_at = EXCLUDED.expires_at "
        "RETURNING mode, allowed_databases, expires_at",
        (grantee_id, target_id, dbs, mode, granter_id, expires_at),
    )
    row = cur.fetchone()

    cur.execute(
        "INSERT INTO audit_log (actor_slack_id, actor_name, action, details) "
        "VALUES (%s, %s, 'access_granted', %s::jsonb)",
        (audit_actor_id or granter_id,
         audit_actor_name if audit_actor_id else granter_name, json.dumps({
            "grantee": grantee_id, "target_id": target_id, "mode": mode,
            "databases": dbs, "whitelisted": whitelisted_now,
            "reason": reason, **(audit_extra or {}),
        })),
    )
    return row, whitelisted_now


def grant_many(
    *,
    granter_id: str,
    granter_name: str | None,
    grantees: list[tuple[str, dict]],
    target_id: int,
    mode: str,
    databases: list[str] | None,
    reason: str | None,
    notify: bool = True,
    expires_at=None,
    auto_approve_tier: str | None = None,
) -> list[dict]:
    """The same grant for several people, in ONE transaction.

    All or nothing, deliberately: the admin screen asks for "these five, this
    tier, this server", and an answer of "three of the five were written" is
    not a state anyone can act on — the table records what exists, never what
    was meant, so the operator cannot tell a partial write from a deliberate
    one. Anything that can refuse a row (a bad principal, a control-plane
    target, a waiver tier above the grant's) refuses the whole call before a
    single statement runs.

    `auto_approve_tier` works as in `grant()`: each grantee's waivers are
    written in this same transaction, and each result carries its own
    `auto_approve` outcome, since what already covers one person says nothing
    about the next.

    Raises PersonDisabled, before any grant is written, when one or more of
    the grantees are disabled. The error names all of them. A grant never
    enables a person.

    `grantees` is (principal_id, profile) pairs. Notifications are sent AFTER
    the commit, one DM per grantee, and a failure to notify never rolls a
    written grant back — the access exists whether or not Slack was reachable.
    """
    if target_id in control_plane_target_ids():
        raise PermissionError(
            "This target is the bot's own control-plane database; granting "
            "access to it would allow tampering with the audit log and the "
            "admin list.")
    waiver_tier = check_waiver_tier(mode, auto_approve_tier)
    check_waiver_end(waiver_tier, expires_at)
    if not grantees:
        return []
    plans = {gid: _waiver_plan(gid, waiver_tier, target_id, databases, expires_at)
             for gid, _profile in grantees} if waiver_tier else {}

    results: list[dict] = []
    with db.transaction() as cur:
        cur.execute("SET LOCAL app.auth_dm_suppress = 'on'")
        # One check for everyone, before any write: a refusal names all the
        # disabled people at once, and nothing is written.
        off = disabled_people(cur, [gid for gid, _profile in grantees])
        if off:
            raise PersonDisabled(off)
        for gid, profile in grantees:
            plan = plans.get(gid)
            row, whitelisted_now = _write_grant(
                cur, granter_id=granter_id, granter_name=granter_name,
                grantee_id=gid, grantee_profile=profile, target_id=target_id,
                mode=mode, databases=databases, reason=reason,
                expires_at=expires_at, audit_extra=_plan_audit(waiver_tier, plan))
            waived = None
            if plan is not None and waiver_tier is not None:
                waived = _write_waivers(
                    cur, plan=plan, tier=waiver_tier, granter_id=granter_id,
                    granter_name=granter_name, grantee_id=gid,
                    target_id=target_id, reason=reason, expires_at=expires_at)
            results.append({"grantee_id": gid, "mode": row["mode"],
                            "databases": row["allowed_databases"],
                            "whitelisted_now": whitelisted_now,
                            "auto_approve": waived})
    for r in results:
        log.info("access_granted: %s -> %s target=%s mode=%s by=%s",
                 granter_id, r["grantee_id"], target_id, mode, granter_id)
    if notify:
        from . import targets as _targets
        t = _targets.get(target_id)
        alias = [t.alias if t else str(target_id)]
        for r in results:
            notify_grantee(r["grantee_id"], granter_id, alias, r["mode"],
                           r["databases"], r["whitelisted_now"],
                           auto_approve_tier=_notified_tier(r["auto_approve"]))
    return results


def notify_grantee(grantee_id: str, granter_id: str | None,
                   aliases: list[str], mode: str,
                   databases: list[str] | None,
                   whitelisted: bool = False,
                   auto_approve_tier: str | None = None,
                   expires_at=None, via: str | None = None) -> None:
    """The ONE 'you were granted access' DM, used by every grant path so the
    wording is identical whether the grant came from /sql grant, a script,
    or anywhere else. `aliases` is one or more target aliases sharing the
    same tier + database scope (the Slack modal grants several at once).
    `auto_approve_tier` adds one line when an auto-approve waiver was written
    with the grant. `expires_at` names the day the access ends. `via` names
    the service that wrote the grant for the granter. Best-effort
    and self-contained (builds its own Slack client from the bot token);
    never raises — a notification failure must not undo a committed grant."""
    if not local_users.has_slack(grantee_id):
        return
    try:

        from .config import ENV

        client = slack_client.make(token=ENV.slack_bot_token)
        opened = client.conversations_open(users=grantee_id)
        client.chat_postMessage(
            channel=opened["channel"]["id"],
            text=grant_message(aliases, mode, databases, granter_id,
                               whitelisted, auto_approve_tier, expires_at,
                               via=via),
        )
    except Exception:
        log.exception("grantee notification failed for %s", grantee_id)


def until_text(expires_at) -> str:
    """` until <date>` for a Slack message, or `""` when there is no end.

    The time is in the display timezone, the same for every reader.
    Slack's own date token shows each reader's zone, so it is not used."""
    if not expires_at:
        return ""
    at = _aware(expires_at)
    return f" until {display_time.stamp(at)}"


def _by(actor_id: str | None, via: str | None) -> str:
    """` by <@U…>`, plus ` via <service>` when a service wrote the change."""
    by = f" by <@{actor_id}>" if actor_id else ""
    return f"{by} via {via}" if via else by


def grant_message(aliases: list[str], mode: str, databases: list[str] | None,
                  granter_id: str | None = None, whitelisted: bool = False,
                  auto_approve_tier: str | None = None, expires_at=None,
                  via: str | None = None) -> str:
    """The text of the grantee's DM, apart from sending it."""
    tlist = ", ".join(f"`{a}`" for a in aliases) if aliases else "a target"
    scope = ", ".join(databases) if databases else "all databases"
    by = _by(granter_id, via)
    until = until_text(expires_at)
    extra = " You're now set up in QueryHub." if whitelisted else ""
    auto = ""
    if auto_approve_tier:
        where = "on these" if len(aliases or []) > 1 else "there"
        auto = (f" Queries up to *{auto_approve_tier.upper()}* {where} run "
                f"without waiting for approval.")
    return (f":white_check_mark: You've been granted *{mode.upper()}* "
            f"access to {tlist} ({scope}){by}{until}.{extra}{auto} "
            f"Use `/sql` to submit queries.")


def revoke(
    *,
    granter_id: str,
    granter_name: str | None,
    grantee_id: str,
    target_id: int,
    reason: str | None = None,
    notify: bool = True,
) -> dict | None:
    """Revoke one active user grant (sets revoked_at). Does NOT touch the
    requester row — the user may still hold access elsewhere. Returns the
    revoked row, or None if there was no active grant (already gone / raced).

    When `notify` (default), the grantee gets a DM that their access was
    revoked — so ANY revoke path (script, one-off, the Slack modal) tells
    the user, symmetric with grant()."""
    with db.transaction() as cur:
        row = revoke_in(cur, actor_id=granter_id, actor_name=granter_name,
                        grantee_id=grantee_id, target_id=target_id, reason=reason)
        if row is None:
            return None
    log.info("access_revoked: %s revoked %s on target=%s",
             granter_id, grantee_id, target_id)
    if notify:
        from . import targets as _targets
        t = _targets.get(target_id)
        notify_grantee_revoked(grantee_id, granter_id,
                               t.alias if t else str(target_id), row["mode"])
    return dict(row)


def revoke_in(cur, *, actor_id: str, actor_name: str | None, grantee_id: str,
              target_id: int, reason: str | None = None,
              audit_extra: dict | None = None) -> dict | None:
    """`revoke()`'s two statements, on a caller's cursor and in its
    transaction. The DM is the caller's job, after the commit, so the
    auth-event DM is suppressed. Returns the revoked row, or None when there
    was no active grant: then nothing is written."""
    cur.execute("SET LOCAL app.auth_dm_suppress = 'on'")
    cur.execute(
        "UPDATE user_target_grants SET revoked_at = NOW() "
        "WHERE slack_user_id = %s AND target_server_id = %s "
        "  AND revoked_at IS NULL "
        "RETURNING slack_user_id, target_server_id, mode",
        (grantee_id, target_id),
    )
    row = cur.fetchone()
    if row is None:
        return None
    cur.execute(
        "INSERT INTO audit_log (actor_slack_id, actor_name, action, details) "
        "VALUES (%s, %s, 'access_revoked', %s::jsonb)",
        (actor_id, actor_name, json.dumps({
            "grantee": grantee_id, "target_id": target_id,
            "mode": row["mode"],
            **({"reason": reason} if reason else {}),
            **(audit_extra or {}),
        })),
    )
    return row


class GrantEnded(Exception):
    """The grant has ended. Readers treat it as no access, so moving its end
    would give access again."""

    def __init__(self, ended_at):
        super().__init__(f"the grant ended at {ended_at}")
        self.ended_at = ended_at


def extend_user_grant_in(cur, *, grantee_id: str, target_id: int, new_end):
    """Move the end of a person's live grant, on a caller's cursor.

    Returns the old end. Raises LookupError when there is no live grant and
    `GrantEnded` when it has ended. The auth-event DM is NOT suppressed: the
    trigger tells the grantee that their access now ends at another time."""
    cur.execute(
        "SELECT expires_at AS ends, "
        "       (expires_at IS NOT NULL AND expires_at <= NOW()) AS ended "
        "  FROM user_target_grants "
        " WHERE slack_user_id = %s AND target_server_id = %s "
        "   AND revoked_at IS NULL FOR UPDATE", (grantee_id, target_id))
    row = cur.fetchone()
    if row is None:
        raise LookupError("no live grant")
    if row["ended"]:
        raise GrantEnded(row["ends"])
    cur.execute(
        "UPDATE user_target_grants SET expires_at = %s "
        " WHERE slack_user_id = %s AND target_server_id = %s "
        "   AND revoked_at IS NULL", (new_end, grantee_id, target_id))
    return row["ends"]


def notify_grantee_revoked(grantee_id: str, actor_id: str | None,
                           alias: str, mode: str, via: str | None = None) -> None:
    """The ONE 'your access was revoked' DM, used by every revoke path —
    symmetric with notify_grantee. Best-effort, self-contained, never
    raises (a notification failure must not undo a committed revoke)."""
    if not local_users.has_slack(grantee_id):
        return
    try:

        from .config import ENV

        by = _by(actor_id, via)
        client = slack_client.make(token=ENV.slack_bot_token)
        opened = client.conversations_open(users=grantee_id)
        client.chat_postMessage(
            channel=opened["channel"]["id"],
            text=(f":lock: Your *{mode.upper()}* access to `{alias}` in "
                  f"QueryHub was revoked{by}."),
        )
    except Exception:
        log.exception("revoke notification failed for %s", grantee_id)


def list_active_grants(grantee_id: str) -> list[dict]:
    """Active per-user grants for the revoke UI (target alias + mode + dbs)."""
    return db.fetch_all(
        "SELECT g.target_server_id, ts.alias, g.mode, g.allowed_databases, "
        "       g.granted_at "
        "FROM user_target_grants g "
        "LEFT JOIN target_servers ts ON ts.id = g.target_server_id "
        "WHERE g.slack_user_id = %s AND g.revoked_at IS NULL "
        "ORDER BY ts.alias",
        (grantee_id,),
    )


def list_granted_users(typed: str = "", limit: int = 50) -> list[dict]:
    """Users who currently hold at least one active per-user grant — the
    only users worth showing in the revoke picker (NOT the whole Slack
    workspace). Optional name/id substring filter for the typeahead."""
    like = f"%{typed}%"
    return db.fetch_all(
        "SELECT g.slack_user_id, r.name, count(*) AS n_grants "
        "FROM user_target_grants g "
        "LEFT JOIN requesters r ON r.slack_user_id = g.slack_user_id "
        "WHERE g.revoked_at IS NULL "
        "  AND (%s = '' OR g.slack_user_id ILIKE %s OR r.name ILIKE %s) "
        "GROUP BY g.slack_user_id, r.name "
        "ORDER BY r.name NULLS LAST, g.slack_user_id "
        "LIMIT %s",
        (typed, like, like, limit),
    )
