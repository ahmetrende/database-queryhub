"""Universal authorization-change DMs, fed by the auth_event_outbox table.

Triggers (migration 060) capture every INSERT/UPDATE/DELETE on the
authorization tables — regardless of the writer, so operator psql and
scripts are covered too. This module turns pending outbox rows into
Slack DMs:

  - `build_notifications(event)` is a pure function mapping one outbox
    row to [(slack_user_id, text), ...] — unit-testable without a DB.
    Team-scoped events resolve recipients via a caller-supplied lookup.
  - `poll_loop(client, stop)` runs as a daemon thread next to the
    scheduler, draining the outbox every few seconds.

Delivery is at-least-once (a crash between send and mark can re-DM
once); rows failing repeatedly are parked with last_error after
_MAX_ATTEMPTS so a bad row can't wedge the queue.
"""
from __future__ import annotations

import json
import logging
import threading
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # only a type hint — no runtime dependency on slack_sdk
    from collections.abc import Callable

    from slack_sdk import WebClient

from . import display_time
from . import config as cfg
from . import db, emergency_notices

log = logging.getLogger(__name__)

_MAX_ATTEMPTS = 5
_TIER_LABEL = {"ro": "RO (read-only)", "rw": "RW (read-write)", "ddl": "DDL"}


def is_enabled() -> bool:
    val = (cfg.get_setting("auth_event_dm_enabled", "on") or "").strip().lower()
    return val in {"on", "1", "true", "yes"}


# --------------------------------------------------------------------------
# Pure helpers — no DB access, unit-tested.
# --------------------------------------------------------------------------

# What the person is told they have become.
#
# These used to be hedged, and the hedge was right at the time: `granter` and
# `importer` could be written on the Roles screen while nothing read them, so a
# DM saying "you can now grant access" would have told somebody about a power
# they did not have. That gap is closed (2026-09-09): `granter` is enforced by
# `grants._authz_v2` when the new model is on, and `importer` was removed
# rather than left as a word that decided nothing. So these say what is true.
_ROLE_LABEL = {
    "admin": "an *admin*",
    "approver": "an *approver*",
    "granter": "able to *grant access* to others",
}


def _fmt_until_suffix(valid_until) -> str:
    """`_fmt_until` reads as a clause; this reads as a tail. A permanent role
    should end the sentence, not trail off with "indefinitely"."""
    return "" if valid_until is None else " " + _fmt_until(valid_until)


def _mention(actor: str | None) -> str:
    """Render granted_by/added_by as a mention when it looks like a Slack
    id, verbatim otherwise, empty when unknown."""
    if not actor:
        return ""
    if actor[:1] in ("U", "W") and actor.isalnum() and len(actor) >= 9:
        return f" by <@{actor}>"
    return f" by {actor}"


def _fmt_dbs(dbs) -> str:
    if not dbs:
        return ""
    if isinstance(dbs, str):
        dbs = [dbs]
    quoted = ", ".join(f"`{d}`" for d in dbs)
    return f" — database(s): {quoted}"


def _fmt_until(expires_at: str | None) -> str:
    """Outbox rows carry timestamps as ISO strings (to_jsonb)."""
    if not expires_at:
        return "*permanent* (no expiry)"
    return f"until `{display_time.stamp(expires_at)}`"


def _scope_phrase(target_alias: str | None, database_name: str | None) -> str:
    if target_alias and database_name:
        return f"`{target_alias}` (db `{database_name}`)"
    if target_alias:
        return f"`{target_alias}` (all databases)"
    return "*all targets*"


def _mask_reach(row: dict, alias_of: "callable") -> str:
    """An exemption's reach as a sentence fragment, narrowest field first.

    NULL is a wildcard in that table, so the reach is decided by the narrowest
    field that is filled in and everything wider is "all of them". Naming the
    wildcard is the point: a row that reaches every server must not read like a
    row whose server was left blank.
    """
    alias = alias_of(row.get("target_server_id")) or "every server"
    dbname = row.get("database_name") or "every database"
    if row.get("column_name"):
        where = f"`{row.get('table_name') or '?'}.{row['column_name']}`"
    elif row.get("table_name"):
        where = f"every column in `{row['table_name']}`"
    elif row.get("schema_name"):
        where = f"every column in schema `{row['schema_name']}`"
    else:
        where = "every column"
    return f"{where} — {dbname} on {alias}"


_MASK_AUDIENCE = {"super": " for super-admins only", "dba": " for DBAs only"}


def _mask_who_until(row: dict,
                    team_info: Callable[..., tuple[str | None, list[str]]]) -> str:
    """Who the exemption unmasks for, and until when (migration 149), as a
    tail for the DM. Says nothing for "everyone, no end", which is what every
    row meant before the two columns existed. The audience is the one the
    masker applies (`pii.audience_of`), so the DM cannot name a wider one."""
    from .pii import audience_of        # lazy: the DM poller needs no masker
    kind = audience_of(row)
    who = _MASK_AUDIENCE.get(kind, "")
    if kind == "team":
        name, _members = team_info(row.get("audience_team_id"), "team_member")
        who = (f" for team `{name}` only" if name
               else f" for team #{row.get('audience_team_id')} only")
    elif kind == "people":
        # Migration 230. Slack shows a mention as the person's name.
        ids = row.get("audience_user_ids") or []
        who = (" for " + ", ".join(f"<@{u}>" for u in ids) + " only"
               if ids else " for nobody")
    until = f", {_fmt_until(row.get('expires_at'))}" if row.get("expires_at") else ""
    return who + until


def _mask_why(row: dict) -> str:
    """The reason, trimmed onto the end of the DM. An exemption with no reason
    is the one an auditor cannot read, so its absence is said out loud."""
    reason = (row.get("reason") or "").strip()
    if not reason:
        return " No reason was given."
    if len(reason) > 160:
        reason = reason[:157].rstrip() + "…"
    return f" Reason: {reason}"


def build_notifications(
    event: dict,
    *,
    alias_of: "callable" = lambda tid: None,
    team_info: "callable" = lambda tid, table=None: (None, []),
    admin_ids: "callable" = lambda: [],
) -> list[tuple[str, str]]:
    """Map one outbox event to [(slack_user_id, message)].

    `alias_of(target_server_id) -> str | None` and
    `team_info(team_id, table) -> (team_name | None, [member_slack_ids])` are
    injected so this stays pure/testable; the poller passes DB-backed
    versions. `table` is passed because the two models number teams in
    separate id spaces — `team_target_grants.team_id` points at `teams`,
    `access_grant.team_id` points at `team` — so the number alone cannot say
    where to look. `admin_ids() -> [slack_user_id]` is the fan-out list for an
    event with no subject of its own -- a masking exemption changes what every
    reader sees, so the people told are the ones who can undo it.
    Returns [] for events that carry no user-visible change.
    """
    table = event["table_name"]
    op = event["op"]
    old = event.get("old_row") or {}
    new = event.get("new_row") or {}
    row = new or old
    user = event.get("slack_user_id")

    if table == "user_target_grants":
        alias = alias_of(row.get("target_server_id")) or f"target #{row.get('target_server_id')}"
        mode = (row.get("mode") or "?").upper()
        dbs = _fmt_dbs(row.get("allowed_databases"))
        if op == "INSERT":
            if new.get("revoked_at"):
                return []  # born-revoked row: historical import, nothing granted
            return [(user, f":key: Access granted: *{mode}* on `{alias}`{dbs}"
                           f"{_mention(new.get('granted_by'))}.")]
        if op == "DELETE":
            return [(user, f":no_entry: Your access to `{alias}` was removed.")]
        # UPDATE — the interesting transitions:
        if not old.get("revoked_at") and new.get("revoked_at"):
            return [(user, f":no_entry: Your access to `{alias}` was revoked.")]
        if old.get("revoked_at") and not new.get("revoked_at"):
            return [(user, f":key: Your access to `{alias}` was restored: "
                           f"*{(new.get('mode') or '?').upper()}*{_fmt_dbs(new.get('allowed_databases'))}.")]
        if new.get("revoked_at"):
            return []  # edits on an already-revoked row: invisible
        changes = []
        if old.get("mode") != new.get("mode"):
            changes.append(f"tier is now *{(new.get('mode') or '?').upper()}*")
        if old.get("allowed_databases") != new.get("allowed_databases"):
            changes.append(f"database scope is now{_fmt_dbs(new.get('allowed_databases')) or ' *all databases*'}")
        # An end date that moved: PATCH /admin/grants extends a grant in place.
        if old.get("expires_at") != new.get("expires_at"):
            changes.append(f"it now lasts {_fmt_until(new.get('expires_at'))}")
        if not changes:
            return []
        return [(user, f":arrows_counterclockwise: Your access on `{alias}` changed: "
                       + "; ".join(changes) + ".")]

    if table == "auto_approve_grants":
        scope = _scope_phrase(
            alias_of(row.get("target_server_id")) if row.get("target_server_id") else None,
            row.get("database_name"),
        )
        tier = _TIER_LABEL.get(row.get("max_tier"), row.get("max_tier"))
        if op == "INSERT":
            return [(user, f":zap: Auto-approve active: up to *{tier}* on {scope}, "
                           f"{_fmt_until(new.get('expires_at'))} — matching queries dispatch "
                           f"immediately, no admin approval needed{_mention(new.get('granted_by'))}.")]
        if op == "DELETE":
            return [(user, f":zap: :x: Your auto-approve (up to *{tier}* on {scope}) was removed — "
                           "queries go through normal admin approval again.")]
        # Migration 146: a rule can be switched off and on again. A missing key
        # (an outbox row written before the column existed) is "on".
        if old.get("enabled", True) != new.get("enabled", True):
            if not user:
                return []          # nobody to tell
            if new.get("enabled", True):
                return [(user, f":zap: Your auto-approve on {scope} is on again. Queries up "
                               f"to *{tier}* run without approval, "
                               f"{_fmt_until(new.get('expires_at'))}.")]
            return [(user, f":zap: :pause_button: Your auto-approve on {scope} is off. "
                           "Your queries go to normal admin approval until an admin "
                           "switches it on again.")]
        if old.get("expires_at") != new.get("expires_at"):
            return [(user, f":zap: Your auto-approve on {scope} now runs "
                           f"{_fmt_until(new.get('expires_at'))}.")]
        if old.get("max_tier") != new.get("max_tier"):
            return [(user, f":zap: Your auto-approve on {scope} is now up to *{tier}*.")]
        return []

    if table == "requesters":
        if op == "INSERT":
            if not new.get("enabled"):
                return []
            return [(user, ":white_check_mark: You've been whitelisted for QueryHub — "
                           "`/sql` is now available to you.")]
        if op == "DELETE":
            return [(user, ":no_entry: Your QueryHub whitelist entry was removed — "
                           "`/sql` is no longer available.")]
        if old.get("enabled") and not new.get("enabled"):
            return [(user, ":no_entry: Your QueryHub access was disabled.")]
        if not old.get("enabled") and new.get("enabled"):
            return [(user, ":white_check_mark: Your QueryHub access was re-enabled — "
                           "`/sql` is available again.")]
        return []

    if table == "admins":
        if op == "INSERT":
            if not new.get("enabled", True):
                return []
            # Migration 147: a scope can end. A permanent one says nothing more.
            return [(user, f":shield: You've been made a QueryHub *admin*"
                           f"{_mention(new.get('added_by'))}"
                           f"{_fmt_until_suffix(new.get('expires_at'))}.")]
        if op == "DELETE":
            return [(user, ":shield: :x: Your QueryHub admin rights were removed.")]
        if old.get("enabled") and not new.get("enabled"):
            return [(user, ":shield: :x: Your QueryHub admin rights were disabled.")]
        if not old.get("enabled") and new.get("enabled"):
            return [(user, ":shield: Your QueryHub admin rights were re-enabled"
                           f"{_fmt_until_suffix(new.get('expires_at'))}.")]
        changes = []
        if old.get("can_grant") != new.get("can_grant"):
            changes.append("you *can now grant access*" if new.get("can_grant")
                           else "you can no longer grant access")
        if old.get("max_tier") != new.get("max_tier"):
            changes.append(f"approval tier cap is now *{(new.get('max_tier') or 'unlimited').upper()}*")
        if (old.get("scope_team_ids") != new.get("scope_team_ids")
                or old.get("scope_target_ids") != new.get("scope_target_ids")):
            changes.append("your admin scope changed")
        if old.get("expires_at") != new.get("expires_at"):
            changes.append(f"they now last {_fmt_until(new.get('expires_at'))}")
        if not changes:
            return []
        return [(user, ":shield: Your QueryHub admin rights changed: " + "; ".join(changes) + ".")]

    if table == "temp_admin_grants":
        tier = _TIER_LABEL.get(row.get("max_tier"), row.get("max_tier") or "unlimited")
        if op == "INSERT":
            return [(user, f":shield: Temporary *admin* rights granted (approve up to *{tier}*), "
                           f"{_fmt_until(new.get('expires_at'))}{_mention(new.get('granted_by'))}.")]
        if op == "DELETE" or (not old.get("revoked_at") and new.get("revoked_at")):
            return [(user, ":shield: :x: Your temporary admin rights were revoked.")]
        return []

    if table == "user_row_limit_overrides":
        if op == "INSERT":
            n = row.get("max_rows")
            return [(user, f":1234: Your queries can now return up to *{n:,}* rows, "
                           f"{_fmt_until(new.get('expires_at'))}{_mention(new.get('granted_by'))}.")]
        if op == "DELETE":
            return [(user, ":1234: :x: Your higher row limit was removed — "
                           "you're back to the normal limit.")]
        changes = []
        if old.get("max_rows") != new.get("max_rows"):
            changes.append(f"now up to *{new.get('max_rows'):,}* rows")
        if old.get("expires_at") != new.get("expires_at"):
            changes.append(f"lasts {_fmt_until(new.get('expires_at'))}")
        if not changes:
            return []
        return [(user, ":1234: Your row limit changed: " + "; ".join(changes) + ".")]

    if table == "team_target_grants":
        team_name, members = team_info(event.get("team_id"), table)
        team_lbl = f"`{team_name}`" if team_name else f"team #{event.get('team_id')}"
        alias = alias_of(row.get("target_server_id")) or f"target #{row.get('target_server_id')}"
        mode = (row.get("mode") or "ro").upper()
        dbs = _fmt_dbs(row.get("allowed_databases"))
        if op == "INSERT":
            text = (f":busts_in_silhouette: Your team {team_lbl} was granted "
                    f"*{mode}* on `{alias}`{dbs}.")
        elif op == "DELETE":
            text = (f":busts_in_silhouette: :no_entry: Your team {team_lbl}'s access "
                    f"to `{alias}` was removed.")
        else:
            changes = []
            if old.get("mode") != new.get("mode"):
                changes.append(f"tier is now *{(new.get('mode') or '?').upper()}*")
            if old.get("allowed_databases") != new.get("allowed_databases"):
                changes.append(f"database scope is now{_fmt_dbs(new.get('allowed_databases')) or ' *all databases*'}")
            if old.get("expires_at") != new.get("expires_at"):
                changes.append(f"it now lasts {_fmt_until(new.get('expires_at'))}")
            if not changes:
                return []
            text = (f":busts_in_silhouette: Your team {team_lbl}'s access on `{alias}` "
                    "changed: " + "; ".join(changes) + ".")
        return [(m, text) for m in members]

    if table == "team_members":
        team_name, _members = team_info(event.get("team_id"), table)
        team_lbl = f"`{team_name}`" if team_name else f"team #{event.get('team_id')}"
        if op == "INSERT":
            return [(user, f":busts_in_silhouette: {_team_joined(team_lbl, row)} — "
                           "its target grants now apply to you (see `/sql teams`).")]
        if op == "DELETE":
            return [(user, f":busts_in_silhouette: :no_entry: {_team_left(team_lbl, row)}"
                           " — its grants no longer apply to you.")]
        return []

    # ---- the nine-table model ------------------------------------------
    #
    # Same events, different columns. `tier` where the old rows said `mode`,
    # one row per database rather than an array, and a subject that is either a
    # principal or a team on the same row. A grant and an auto-approve window
    # are also the same row here, told apart by `auto_approve` — and they read
    # very differently to the person, so they are described separately.

    if table == "access_grant":
        def _target_lbl(r):
            """`every target` is prose and must not be dressed as an alias —
            a backticked "every target" reads as a server somebody could go
            and look for."""
            if r.get("all_targets"):
                return "*every target*"
            name = alias_of(r.get("target_id"))
            return f"`{name}`" if name else f"target #{r.get('target_id')}"

        alias = _target_lbl(row)
        scope = "" if row.get("all_databases") else \
            f" (database `{row.get('database_name')}`)"
        tier = (row.get("tier") or "?").upper()
        waiver = bool(row.get("auto_approve"))

        recipients = [user]
        team_lbl = None
        if row.get("team_id") is not None:
            team_name, members = team_info(event.get("team_id"), table)
            team_lbl = f"`{team_name}`" if team_name else f"team #{row.get('team_id')}"
            recipients = members
        recipients = [r for r in recipients if r]
        if not recipients:
            return []

        whose = f"Your team {team_lbl}'s" if team_lbl else "Your"
        subject = f"team {team_lbl}" if team_lbl else "you"

        def out(text):
            return [(r, text) for r in recipients]

        if op == "INSERT":
            if new.get("revoked_at"):
                return []          # born-revoked: a transcription, not a change
            if waiver:
                return out(f":stopwatch: Approval will be skipped for *{tier}* "
                           f"queries on {_target_lbl(row)}{scope} for {subject}, "
                           f"{_fmt_until(new.get('valid_until'))}.")
            return out(f":key: Access granted: *{tier}* on {alias}{scope}"
                       f" for {subject}.")
        if op == "DELETE":
            return out(f":no_entry: {whose} access to {alias}{scope} was removed.")
        if not old.get("revoked_at") and new.get("revoked_at"):
            what = "automatic approval" if waiver else "access"
            return out(f":no_entry: {whose} {what} on {alias}{scope} was revoked.")
        if new.get("revoked_at"):
            return []              # edits on an already-revoked row: invisible
        # Migration 146: a waiver can be switched off and on again. A missing
        # key (an outbox row from before the column) is "on".
        if waiver and old.get("enabled", True) != new.get("enabled", True):
            if new.get("enabled", True):
                return out(f":stopwatch: Approval is skipped again for *{tier}* "
                           f"queries on {alias}{scope} for {subject}, "
                           f"{_fmt_until(new.get('valid_until'))}.")
            return out(f":stopwatch: :pause_button: Approval is not skipped any more "
                       f"for *{tier}* queries on {alias}{scope} for {subject}. "
                       "An admin switched the rule off.")
        changes = []
        if old.get("tier") != new.get("tier"):
            changes.append(f"tier is now *{(new.get('tier') or '?').upper()}*")
        if old.get("valid_until") != new.get("valid_until"):
            changes.append(f"it now lasts {_fmt_until(new.get('valid_until'))}")
        if old.get("merge_with_team") != new.get("merge_with_team"):
            changes.append("it now adds to your team's access"
                           if new.get("merge_with_team")
                           else "it now replaces your team's access")
        if not changes:
            return []
        return out(f":key: {whose} access on {alias}{scope} changed: "
                   + "; ".join(changes) + ".")

    if table == "role_assignment":
        role = row.get("role") or "?"
        cap = "" if row.get("any_tier") else \
            f", up to *{(row.get('max_tier') or '?').upper()}*"
        where = ""
        if not row.get("all_teams"):
            team_name, _ = team_info(row.get("scope_team_id"), table)
            where = f" for team `{team_name}`" if team_name else \
                f" for team #{row.get('scope_team_id')}"
        elif not row.get("all_targets"):
            where = f" on `{alias_of(row.get('scope_target_id'))}`"
        # Migration 229: the database scope of an approver row. `.get` is
        # for the text only: an outbox row from before the migration has no
        # such key, and it means the whole target.
        if row.get("scope_database_name"):
            where += f" / `{row['scope_database_name']}`"
        elif row.get("excluded_databases"):
            where += ", except " + ", ".join(
                f"`{d}`" for d in sorted(row["excluded_databases"]))
        label = _ROLE_LABEL.get(role, role)
        if op == "INSERT":
            if new.get("revoked_at"):
                return []
            return [(user, f":shield: You are now {label}{where}{cap}"
                           f"{_fmt_until_suffix(new.get('valid_until'))}.")]
        if op == "DELETE" or (not old.get("revoked_at") and new.get("revoked_at")):
            return [(user, f":shield: :x: You are no longer {label}{where}.")]
        if new.get("revoked_at"):
            return []
        changes = []
        if old.get("max_tier") != new.get("max_tier"):
            changes.append(f"you may now approve up to "
                           f"*{(new.get('max_tier') or 'anything').upper()}*")
        if old.get("scope_team_id") != new.get("scope_team_id") or \
                old.get("scope_target_id") != new.get("scope_target_id") or \
                old.get("scope_database_name") != new.get("scope_database_name") or \
                sorted(old.get("excluded_databases") or []) != \
                sorted(new.get("excluded_databases") or []):
            changes.append("your scope changed")
        if not changes:
            return []
        return [(user, f":shield: Your {label} rights changed: "
                       + "; ".join(changes) + ".")]

    if table == "team_member":
        team_name, _members = team_info(row.get("team_id"), table)
        team_lbl = f"`{team_name}`" if team_name else f"team #{row.get('team_id')}"
        added: list[tuple[str, str]] = [(
            user, f":busts_in_silhouette: {_team_joined(team_lbl, row)} — "
                  "its grants now apply to you.")]
        removed: list[tuple[str, str]] = [(
            user, f":busts_in_silhouette: :no_entry: {_team_left(team_lbl, row)} — "
                  "its grants no longer apply to you.")]
        if op == "INSERT":
            return [] if new.get("is_deleted") else added
        if op == "DELETE":
            # A purge of a membership that already ended changes nothing.
            return [] if old.get("is_deleted") else removed
        # This model removes a member with a soft delete (an UPDATE of
        # is_deleted), not with a DELETE. The admin team editor, the team
        # delete and the company-SSO group sync all remove members this way.
        if bool(old.get("is_deleted")) != bool(new.get("is_deleted")):
            return removed if new.get("is_deleted") else added
        if new.get("is_deleted"):
            return []              # edits on an ended membership: invisible
        if old.get("is_lead") != new.get("is_lead"):
            return [(user, f":busts_in_silhouette: You are "
                           f"{'now' if new.get('is_lead') else 'no longer'} "
                           f"the lead of team {team_lbl}.")]
        return []

    if table == "principal":
        # The whitelist. Everything else about a person is cosmetic here.
        if op == "UPDATE" and old.get("enabled") != new.get("enabled"):
            return [(user, ":white_check_mark: Your QueryHub access was enabled."
                     if new.get("enabled") else
                     ":no_entry: Your QueryHub access was switched off — "
                     "your grants are unchanged but nothing will run.")]
        return []

    if table == "principal_setting":
        key = row.get("setting_key")
        if key == "max_rows":
            if op == "DELETE":
                return [(user, ":1234: :x: Your higher row limit was removed — "
                               "you're back to the normal limit.")]
            return [(user, f":1234: Your queries can now return up to "
                           f"*{row.get('setting_value')}* rows, "
                           f"{_fmt_until(new.get('valid_until'))}.")]
        return []          # exclude_from_metrics and friends: nothing to say

    if table == "pii_masking_exemptions":
        # The one table here whose rows REMOVE a protection, and the one with
        # no subject to address: an exemption changes what every reader of that
        # column sees. So it fans out to the admins, who are the people who can
        # undo it, and it says the reach in the row's own words rather than a
        # row id -- "column X on Y" is what somebody can act on at 02:00;
        # "exemption 31 changed" is something they have to go look up.
        reach = _mask_reach(row, alias_of)
        if op == "INSERT":
            if not row.get("enabled"):
                return []          # written switched off: nothing is unmasked
            return [(uid, f":unlock: Masking turned OFF for {reach}"
                          f"{_mask_who_until(row, team_info)}"
                          f"{_mention(row.get('created_by'))}."
                          f"{_mask_why(row)}")
                    for uid in admin_ids()]
        if op == "DELETE":
            if not row.get("enabled"):
                return []          # removing a switched-off row changes nothing
            return [(uid, f":lock: Masking exemption removed — {reach} "
                          "is masked again.") for uid in admin_ids()]
        if old.get("enabled") != new.get("enabled"):
            return [(uid, f":lock: Masking exemption for {reach} was switched "
                          "back ON — that data is masked again."
                     if not new.get("enabled") else
                     f":unlock: Masking exemption for {reach} was switched back "
                     "off — that data is unmasked again.")
                    for uid in admin_ids()]
        # Reach or strength edited on a row that is already live. Anything else
        # (reason typo) is not worth fifteen DMs.
        #
        # The RECORD and the NOTIFICATION are deliberately different widths: the
        # audit row is written for every edit, including a reason corrected to
        # itself, so the trail is complete. Only a change to what the exemption
        # DOES reaches people's DMs. Anybody who later wants the two to match
        # should widen this, not narrow the audit.
        # Who it is for and until when (migration 149) change what readers see
        # as much as the reach does, so they DM too.
        if any(old.get(k) != new.get(k) for k in
               ("target_server_id", "database_name", "schema_name",
                "table_name", "column_name", "keep_value_scan",
                "apply_in_joins", "super_admin_only",
                "audience", "audience_team_id", "audience_user_ids",
                "expires_at")):
            return [(uid, f":unlock: A live masking exemption changed — it now "
                          f"covers {reach}{_mask_who_until(new, team_info)}."
                          f"{_mask_why(new)}")
                    for uid in admin_ids()]
        return []

    log.warning("auth_events: no builder for table %r — marking processed", table)
    return []


# --------------------------------------------------------------------------
# DB-backed lookups + poller
# --------------------------------------------------------------------------

def _alias_of(target_id) -> str | None:
    if target_id is None:
        return None
    from . import targets
    t = targets.get(int(target_id))
    return t.alias if t else None


def _sso_group(row: dict) -> str | None:
    """The company-SSO group behind a membership that the group sync wrote.

    A person who did nothing in QueryHub and finds a team change needs the
    reason. A row from before migration 222 has no `source` key: manual.
    """
    if row.get("source") != "idp":
        return None
    return row.get("idp_group") or None


def _team_joined(team_lbl: str, row: dict) -> str:
    group = _sso_group(row)
    if group:
        return (f"QueryHub added you to team {team_lbl} because you are in "
                f"the company SSO group `{group}`")
    return f"You were added to team {team_lbl}"


def _team_left(team_lbl: str, row: dict) -> str:
    group = _sso_group(row)
    if group:
        return (f"QueryHub removed you from team {team_lbl} because you are "
                f"no longer in the company SSO group `{group}`")
    return f"You were removed from team {team_lbl}"


_NEW_MODEL_TABLES = {"access_grant", "role_assignment", "team_member",
                     "principal", "principal_setting"}


def _team_info(team_id, table: str | None = None) -> tuple[str | None, list[str]]:
    """Name and members of a team, from whichever model the event came from.

    Chosen by the table the event was captured on, NOT by the flag: an outbox
    row written before the switch must still resolve correctly after it, and
    the two models number teams independently — team 3 is a different team in
    each. Reading the wrong one would name the wrong team and DM the wrong
    people.
    """
    if team_id is None:
        return None, []
    if table in _NEW_MODEL_TABLES:
        row = db.fetch_one(
            "SELECT COALESCE(display_name, name) AS name FROM team WHERE id = %s",
            (team_id,))
        members = db.fetch_all(
            "SELECT i.external_id AS slack_user_id "
            "  FROM team_member tm "
            "  JOIN principal_identity i ON i.principal_id = tm.principal_id "
            "   AND i.provider = 'slack' AND NOT i.is_deleted "
            " WHERE tm.team_id = %s AND NOT tm.is_deleted", (team_id,))
    else:
        row = db.fetch_one("SELECT name FROM teams WHERE id = %s", (team_id,))
        members = db.fetch_all(
            "SELECT slack_user_id FROM team_members WHERE team_id = %s", (team_id,))
    return (row["name"] if row else None,
            [m["slack_user_id"] for m in members])


def _admin_ids() -> list[str]:
    """Who hears about a change with no subject of its own. Active admins only,
    and Slack ids only: a `local:` principal has no DM to send to, and asking
    Slack to open one is a per-event failure that would retry forever."""
    from . import admins
    return sorted({a["slack_user_id"] for a in admins.list_active()
                   if (a.get("slack_user_id") or "").startswith("U")})


def combine_notes(notes: list[str]) -> str:
    """One message for several changes to the same person.

    A single change keeps its message EXACTLY as it was — that is the common
    case and the wording people already recognise. Only a burst gets wrapped.

    Bursts are ordinary: granting one person read access across the servers
    they can reach is one decision to the admin making it and one row per
    server in the table, so thirteen rows meant thirteen separate DMs. The
    trigger fires per row and there is nothing wrong with that; coalescing
    belongs here, where the recipient is known.
    """
    if len(notes) == 1:
        return notes[0]
    return (f"*{len(notes)} access changes*\n"
            + "\n".join(f"• {n}" for n in notes))


def process_pending(client: WebClient, limit: int = 50) -> int:
    """Drain up to `limit` outbox rows; returns how many were handled.
    Rows are locked with SKIP LOCKED so a concurrent run can't double-send
    (delivery stays at-least-once across process crashes).

    Events are grouped by RECIPIENT before sending, so one admin action that
    writes many rows arrives as one message. An event that fails to build is
    charged to itself and cannot stop the rest; an event that fails to SEND
    stays unprocessed and is retried, which is the same at-least-once
    behaviour as before.
    """
    handled = 0
    with db.transaction() as cur:
        cur.execute(
            """SELECT id, table_name, op, slack_user_id, team_id,
                      old_row, new_row, attempts
                 FROM auth_event_outbox
                WHERE processed_at IS NULL
                ORDER BY id
                LIMIT %s
                FOR UPDATE SKIP LOCKED""",
            (limit,),
        )
        events = cur.fetchall()

        # 1. Build every message first. A row whose builder raises is failed
        #    on its own here rather than taking its batch-mates with it.
        by_user: dict[str, list[str]] = {}
        contributors: dict[str, list[dict]] = {}
        for ev in events:
            try:
                notes = build_notifications(
                    ev, alias_of=_alias_of, team_info=_team_info,
                    admin_ids=_admin_ids)
            except Exception as e:  # noqa: BLE001 — one bad row must not wedge the queue
                log.exception("auth_events: event %s failed to build", ev["id"])
                _fail(cur, ev, e)
                continue
            if not notes:
                # Nothing user-visible: still terminal, or it is re-read forever.
                cur.execute(
                    "UPDATE auth_event_outbox "
                    "   SET processed_at = NOW(), attempts = attempts + 1 "
                    " WHERE id = %s", (ev["id"],))
                handled += 1
                continue
            for uid, text in notes:
                if not uid:
                    continue
                by_user.setdefault(uid, []).append(text)
                contributors.setdefault(uid, []).append(ev)

        # 2. One DM per recipient.
        from .slack_app import notifications
        sent_ok: set[int] = set()
        failed: dict[int, Exception] = {}
        for uid, notes in by_user.items():
            try:
                notifications.dm_requester(client, uid, combine_notes(notes))
                for ev in contributors[uid]:
                    sent_ok.add(ev["id"])
            except Exception as e:  # noqa: BLE001
                log.exception("auth_events: DM to %s failed", uid)
                for ev in contributors[uid]:
                    failed[ev["id"]] = e

        # 3. An event delivered to every one of its recipients is done. One
        #    that failed for ANY of them is retried whole — the same
        #    at-least-once trade the previous loop made.
        for ev in events:
            if ev["id"] in failed:
                _fail(cur, ev, failed[ev["id"]])
            elif ev["id"] in sent_ok:
                cur.execute(
                    "UPDATE auth_event_outbox "
                    "   SET processed_at = NOW(), attempts = attempts + 1 "
                    " WHERE id = %s", (ev["id"],))
                handled += 1
    return handled


def _fail(cur, ev: dict, exc: Exception) -> None:
    """Charge one failure to one event, giving up after _MAX_ATTEMPTS."""
    give_up = ev["attempts"] + 1 >= _MAX_ATTEMPTS
    cur.execute(
        "UPDATE auth_event_outbox "
        "   SET attempts = attempts + 1, last_error = %s, "
        "       processed_at = CASE WHEN %s THEN NOW() END "
        " WHERE id = %s",
        (str(exc)[:500], give_up, ev["id"]))


def _poll_seconds(last: int) -> int:
    """The poll interval, read live from bot_config. At least one second.

    A failed read keeps the last good value. The read goes to the metadata
    database. It used to sit in the `while` condition, outside the `try`, so
    one database blip ended the thread and no DM went out for two and a half
    days. A value of zero or less would make the loop spin, so one second is the
    floor.
    """
    try:
        return max(1, cfg.get_int("auth_event_poll_seconds", 20))
    except Exception:  # noqa: BLE001 — the loop must survive a failed read
        log.warning("auth_events: could not read auth_event_poll_seconds; "
                    "keeping %ss", last, exc_info=True)
        return last


def poll_loop(client: WebClient, stop: threading.Event) -> None:
    """Daemon loop: drain the outbox every auth_event_poll_seconds (default
    20s; runtime-effective). Mirrors executor.scheduler_loop's shape. Nothing
    in it may end the loop, so the interval is read by _poll_seconds()."""
    log.info("auth-events poller started")
    interval = 20
    while not stop.wait(timeout=interval):
        interval = _poll_seconds(interval)
        emergency_notices.tick(client)
        try:
            if not is_enabled():
                continue
            n = process_pending(client)
            if n:
                log.info("auth_events: processed %d event(s)", n)
        except Exception:  # noqa: BLE001 — the loop must survive anything
            log.exception("auth_events poll tick failed")
    log.info("auth-events poller stopped")


def _json_default(o):  # pragma: no cover — debugging aid
    return str(o)


def debug_dump(event: dict) -> str:  # pragma: no cover — operator helper
    return json.dumps(event, default=_json_default, indent=2)
