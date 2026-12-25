"""Slash sub-commands for `/sql <subcmd>`.

When the user types `/sql` with no text, the modal opens (legacy
behavior, handled in handlers.handle_slash_sql). When text is present,
dispatch() routes to the appropriate sub-command handler defined here.

All output goes via Slack ephemeral message (respond callback) — only
the invoker sees the result, no channel noise. Tables use fenced code
blocks for column alignment.

Admin-only subcommands check admins.is_admin first.
"""
from __future__ import annotations

import difflib
import functools
import logging
import re
from datetime import timezone

from slack_sdk.web import WebClient

from .. import display_time
from .. import (admins, audit, auto_approve_limits, bundles, csv_import, db, engines, grants, schema_catalog, teams,
                templates)
from .. import config as cfg
from .. import targets as targets_mod
from . import admin_grant, claude_cmd, modal, notifications

log = logging.getLogger(__name__)


def dispatch(text: str, user_id: str, client: WebClient, respond,
             body: dict | None = None) -> None:
    """Route `/sql <text>` to a sub-command. Unknown sub-commands get
    a friendly "did you mean" hint + pointer to /sql help.

    `body` is the raw Slack slash-command payload; sub-commands that
    need to open a modal pull `trigger_id` from it. Most sub-commands
    ignore it (they just print to `respond`)."""
    parts = text.strip().split(maxsplit=1)
    if not parts:
        # Shouldn't reach here — caller checks text non-empty
        _respond(respond, "Run `/sql help` to see the commands.")
        return
    name = parts[0].lower()
    rest = parts[1] if len(parts) > 1 else ""

    for cmd, fn, admin_only, _desc in _SUBCOMMANDS:
        if cmd == name:
            if admin_only and not admins.is_admin(user_id):
                _respond(respond,
                         f":no_entry: Refused: `/sql {name}` is for admins only.")
                return
            try:
                fn(user_id, rest, client, respond, body or {})
            except Exception:
                log.exception("sub-command /sql %s failed", name)
                _respond(respond, f":x: `/sql {name}` failed with an unexpected error. "
                                  f"Check the bot logs.")
            return

    # Unknown.
    known = [c[0] for c in _SUBCOMMANDS]
    close = difflib.get_close_matches(name, known, n=1, cutoff=0.5)
    hint = f"Did you mean `/sql {close[0]}`? " if close else ""
    _respond(respond,
             f":question: `/sql {name}` is not a command. "
             f"{hint}Run `/sql help` to see all commands.")


# ---------- helpers ----------

def _respond(respond, text: str) -> None:
    respond({"response_type": "ephemeral", "text": text})


def _code_block(lines: list[str]) -> str:
    return "```\n" + "\n".join(lines) + "\n```"


def _trunc(s: str, w: int) -> str:
    """Truncate a string to width w, padding right with spaces."""
    s = s or ""
    if len(s) > w:
        return s[: w - 1] + "…"
    return s.ljust(w)


# One `user_grants` entry of p_metrics_who_can_what: `alias[/database](tier)`,
# or `*` for every target (migration 135).
_GRANT_TEXT = re.compile(r"^(?P<head>.*)\((?P<tier>ro|rw|ddl)\)$")


def _engine_lookup():
    """alias -> engine, read on first use and once per command."""
    by_alias: dict | None = None

    def engine_of(alias: str):
        nonlocal by_alias
        if by_alias is None:
            by_alias = {t.alias: t.engine for t in targets_mod.list_all()}
        return by_alias.get(alias)
    return engine_of


def _shown_grant_texts(texts, is_super, engine_of) -> list[str]:
    """`user_grants` as a screen shows them: a grant on an Athena archive reads
    RO unless its holder is a super-admin (`engines.shown_tier`; the row is
    unchanged). `is_super` is asked only for an entry the cap would change, and
    the alias map is read only when an entry is above RO."""
    out = []
    for text in texts or []:
        m = _GRANT_TEXT.match(text)
        if m and m["tier"] != "ro":
            engine = engine_of(m["head"].split("/", 1)[0])
            text = f"{m['head']}({engines.shown_tier(engine, m['tier'], is_super)})"
        out.append(text)
    return out


def _fmt_grants_summary(row: dict) -> str:
    """Compact 'what this user can do' string for the roles table."""
    bits = []
    if row["is_admin"]:
        tier = row["admin_max_tier"] or "super"
        scope_bits = []
        if row["admin_scope_team_ids"]:
            scope_bits.append(f"team-scoped({len(row['admin_scope_team_ids'])})")
        if row["admin_scope_target_ids"]:
            scope_bits.append(f"target-scoped({len(row['admin_scope_target_ids'])})")
        scope = (" " + ",".join(scope_bits)) if scope_bits else ""
        bits.append(f"admin({tier}){scope}")
    if row["is_bypass"]:
        bits.append("bypass")
    if row["teams"]:
        bits.append(f"team={','.join(row['teams'])}")
    if row["user_grants"]:
        bits.append(",".join(row["user_grants"]))
    return " · ".join(bits) if bits else "—"


# ---------- /sql help ----------

def _handle_help(user_id, rest, client, respond, body):
    is_admin = admins.is_admin(user_id)
    lines = []
    for cmd, _fn, admin_only, desc in _SUBCOMMANDS:
        if admin_only and not is_admin:
            continue
        flag = " (admin)" if admin_only else ""
        lines.append(f"  /sql {cmd:<10s} {desc}{flag}")
    lines.append("")
    lines.append("  /sql            Open the SQL request form")
    _respond(respond, "*Available commands:*\n" + _code_block(lines))


# ---------- /sql whoami ----------

def _handle_whoami(user_id, rest, client, respond, body):
    row = db.fetch_one(
        "SELECT * FROM p_metrics_who_can_what WHERE slack_user_id = %s",
        (user_id,),
    )
    # Pull any active temp admin grants — these don't yet flow through
    # p_metrics_who_can_what, so query the view directly. Multiple grants
    # per user possible (we show all so the user sees expiry per grant).
    temp_grants = db.fetch_all(
        "SELECT grant_id, max_tier, scope_team_ids, scope_target_ids, "
        "       starts_at, expires_at, granted_by "
        "  FROM v_active_temp_admins "
        " WHERE slack_user_id = %s "
        " ORDER BY expires_at NULLS LAST",
        (user_id,),
    )

    if row is None and not temp_grants:
        _respond(respond,
                 ":information_source: You are not in the bot's user "
                 "list yet. Ask the DBA team to add you.")
        return

    # row may be NULL but temp_grants set — synthesise a minimal display row.
    if row is None:
        row = {
            "slack_user_id": user_id, "name": "(?)", "email": None,
            "is_admin": False, "is_bypass": False,
            "admin_max_tier": None, "admin_scope_team_ids": None,
            "admin_scope_target_ids": None,
            "teams": [], "user_grants": [],
        }

    lines = [
        f"Slack ID    : {row['slack_user_id']}",
        f"Name        : {row['name']}",
        f"Email       : {row['email'] or '-'}",
        f"Admin       : {'yes' if row['is_admin'] else 'no'}",
    ]
    if row["is_admin"]:
        lines.append(f"  max_tier         : {row['admin_max_tier'] or '(any)'}")
        lines.append(f"  scope_team_ids   : {row['admin_scope_team_ids'] or '(any)'}")
        lines.append(f"  scope_target_ids : {row['admin_scope_target_ids'] or '(any)'}")
    if temp_grants:
        lines.append(f"Temp admin  : yes ({len(temp_grants)} active grant(s))")
        for g in temp_grants:
            until = (f"until {display_time.stamp(g['expires_at'])}"
                     if g["expires_at"] else "no expiry")
            tier = g["max_tier"] or "any"
            lines.append(
                f"  grant #{g['grant_id']:<4d} tier={tier:<3s} {until}"
                f"  (by {g['granted_by']})"
            )
    lines.append(f"Bypass      : {'yes' if row['is_bypass'] else 'no'}")
    lines.append(f"Teams       : {', '.join(row['teams']) if row['teams'] else '-'}")
    user_grants = _shown_grant_texts(
        row["user_grants"], functools.cache(lambda: admins.is_super_admin(user_id)),
        _engine_lookup())
    lines.append(f"User grants : {', '.join(user_grants) if user_grants else '-'}")
    _respond(respond, "*Your roles and grants:*\n" + _code_block(lines))


# ---------- /sql history ----------

def _handle_history(user_id, rest, client, respond, body):
    rows = db.fetch_all(
        "SELECT r.id, r.status, r.created_at, r.executed_at, r.completed_at, "
        "       r.row_count, r.truncated, r.error_message, "
        "       (SELECT alias FROM target_servers WHERE id = r.target_server_id) AS target, "
        "       r.database_name "
        "  FROM requests r "
        " WHERE r.requester_slack_id = %s AND r.status <> 'draft' "
        " ORDER BY r.id DESC LIMIT 10",
        (user_id,),
    )
    if not rows:
        _respond(respond, "_You have no requests yet. Run `/sql` to submit one._")
        return

    from ..executor import _fmt_count, _fmt_duration

    header = (
        f"{_trunc('ID', 5)} "
        f"{_trunc('STATUS', 12)} "
        f"{_trunc('TARGET', 24)} "
        f"{_trunc('DB', 20)} "
        f"{_trunc('ROWS', 8)} "
        f"{_trunc('DUR', 7)} "
        f"CREATED"
    )
    lines = [header]
    for r in rows:
        # Row count: only meaningful once executed and not failed.
        if r["row_count"] is not None:
            rc = _fmt_count(r["row_count"])
            if r["truncated"]:
                rc += "+"  # signals "capped at max_rows, more existed"
        else:
            rc = "—"

        # Duration: prefer executed_at → completed_at; fall back to
        # created_at → completed_at if executed_at isn't populated
        # (rare — happens if execution failed at the targets.get step
        # before _run's UPDATE).
        if r["executed_at"] and r["completed_at"]:
            elapsed = (r["completed_at"] - r["executed_at"]).total_seconds()
            dur = _fmt_duration(elapsed)
        else:
            dur = "—"

        ts = display_time.to_display(r["created_at"]).strftime("%Y-%m-%d %H:%M")
        lines.append(
            f"{_trunc('#'+str(r['id']), 5)} "
            f"{_trunc(r['status'], 12)} "
            f"{_trunc(r['target'] or '?', 24)} "
            f"{_trunc(r['database_name'] or '?', 20)} "
            f"{_trunc(rc, 8)} "
            f"{_trunc(dur, 7)} "
            f"{ts}"
        )
        # Failed: append the scrubbed error message as a continuation
        # line so the user can see what went wrong inline.
        if r["status"] == "failed" and r["error_message"]:
            err = r["error_message"].replace("\n", " ").strip()
            if len(err) > 90:
                err = err[:89] + "…"
            lines.append(f"        └ {err}")

    _respond(respond, "*Your last 10 requests:*\n" + _code_block(lines))


# ---------- /sql roles (admin) ----------

def _handle_roles(user_id, rest, client, respond, body):
    rows = db.fetch_all("SELECT * FROM p_metrics_who_can_what")
    if not rows:
        _respond(respond, "_There are no users in the system._")
        return
    header = f"{_trunc('NAME', 22)} {_trunc('SLACK_ID', 13)} ROLE / GRANTS"
    lines = [header]
    is_super = functools.cache(admins.is_super_admin)
    engine_of = _engine_lookup()
    for r in rows:
        r = {**r, "user_grants": _shown_grant_texts(
            r["user_grants"], functools.partial(is_super, r["slack_user_id"]), engine_of)}
        lines.append(
            f"{_trunc(r['name'], 22)} "
            f"{_trunc(r['slack_user_id'], 13)} "
            f"{_fmt_grants_summary(r)}"
        )
    _respond(respond, f"*All users ({len(rows)}):*\n" + _code_block(lines))


# ---------- /sql pending (admin) ----------

def _handle_pending(user_id, rest, client, respond, body):
    rows = db.fetch_all(
        "SELECT r.id, r.status, r.created_at, r.query, "
        "       r.requester_slack_id, r.requester_name, "
        "       (SELECT alias FROM target_servers WHERE id = r.target_server_id) AS target "
        "  FROM requests r "
        " WHERE r.status IN ('pending','approved','scheduled','executing','awaiting_dba_manual','changes_requested') "
        " ORDER BY (r.status = 'pending') DESC, r.created_at"   # pending first, then oldest
    )
    if not rows:
        _respond(respond, ":sparkles: _There are no unfinished requests now._")
        return

    from datetime import datetime
    now = datetime.now(timezone.utc)

    def _age(dt) -> str:
        s = (now - dt).total_seconds()
        if s < 60:    return f"{int(s)}s"
        if s < 3600:  return f"{int(s // 60)}m"
        if s < 86400: return f"{int(s // 3600)}h"
        return f"{int(s // 86400)}d"

    # Slack caps a message at 50 blocks; each request renders as up to 3
    # (section + actions + divider), so cap the detailed list.
    MAX_DETAIL = 15
    blocks: list[dict] = [{
        "type": "section",
        "text": {"type": "mrkdwn",
                 "text": f"*Unfinished requests ({len(rows)})*. Pending requests are first."},
    }]
    for i, r in enumerate(rows):
        if i >= MAX_DETAIL:
            blocks.append({"type": "context", "elements": [{"type": "mrkdwn",
                "text": f"_This list does not show {len(rows) - MAX_DETAIL} more requests._"}]})
            break
        name = r["requester_name"] or r["requester_slack_id"]
        q = " ".join((r["query"] or "").split())        # collapse whitespace to one line
        preview = (q[:100] + "…") if len(q) > 100 else q
        text = (
            f"*#{r['id']}* · `{r['status']}` · _{name}_ → `{r['target'] or '?'}`\n"
            f"_submitted {display_time.stamp(r['created_at'])} · {_age(r['created_at'])} ago_"
        )
        if preview:
            text += f"\n```{preview}```"
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": text}})
        # Approve / Reject buttons reuse the existing notification handlers
        # (they read request_id from the button value), so acting from here
        # decides the request + updates its original admin DM. Pending only.
        if r["status"] == "pending":
            blocks.append({
                "type": "actions",
                "block_id": f"pending_act_{r['id']}",
                "elements": [
                    {"type": "button", "style": "primary",
                     "action_id": notifications.ACTION_APPROVE,
                     "text": {"type": "plain_text", "text": "Approve"}, "value": str(r["id"])},
                    {"type": "button", "style": "danger",
                     "action_id": notifications.ACTION_REJECT,
                     "text": {"type": "plain_text", "text": "Reject"}, "value": str(r["id"])},
                ],
            })
        blocks.append({"type": "divider"})

    blocks.append({"type": "context", "elements": [{"type": "mrkdwn",
        "text": "_Approve and Reject decide the request and notify the requester. "
                "Run `/sql pending` again to refresh this list._"}]})
    respond({"response_type": "ephemeral",
             "text": f"Unfinished requests ({len(rows)})", "blocks": blocks})


# ---------- /sql kill (admin) ----------

def _handle_kill(user_id, rest, client, respond, body):
    # The DBA level, the same as the web Kill switch (PLA-1592 U4a): a
    # permanent, unscoped admin. The dispatcher's `admin_only` flag only asks
    # for an admin, so the same fleet-wide stop had two different privilege
    # levels depending on which door you came through: a scoped DBA admin
    # could stop every target from Slack and would be refused for the same
    # action on the web. An authority that differs by door is one nobody can
    # reason about, and this is the most consequential command in the
    # product. tests/test_dba_level.py fails when one door changes alone.
    if not admins.is_dba(user_id):
        _respond(respond, ":lock: Refused: you need DBA access to set the kill switch.")
        return
    arg = rest.strip().lower()
    current = (db.fetch_one("SELECT value FROM bot_config WHERE key = 'kill_switch'") or {}).get("value", "off")
    if not arg:
        _respond(respond,
                 f"Current state: `kill_switch = {current}`\n"
                 f"Usage: `/sql kill on` or `/sql kill off`")
        return
    if arg not in ("on", "off"):
        _respond(respond, ":warning: Usage: `/sql kill on` or `/sql kill off`.")
        return
    from .. import jr_dba
    if arg == "off" and jr_dba.is_jr(user_id):
        _respond(respond, f":lock: {jr_dba.KILL_OFF_MESSAGE}")
        return
    user_name = db.fetch_one(
        "SELECT name FROM admins WHERE slack_user_id = %s", (user_id,)
    )
    actor = (user_name or {}).get("name") or user_id
    from .. import core_submit, kill_switch
    # The config write and the audit row go in ONE transaction. This wrote
    # the switch and then only `log.warning`, so the single most consequential
    # toggle in the product -- it halts every query on every target -- left no
    # trace an auditor can read: journald rotates, `audit_log` does not. The
    # web route beside it has always written one. A crash between the two
    # statements would otherwise leave the fleet stopped with no record of who
    # stopped it.
    with db.transaction() as cur:
        cur.execute("UPDATE bot_config SET value = %s, updated_at = NOW() "
                    " WHERE key = 'kill_switch'", (arg,))
        audit.log_in(cur, None, user_id, actor, "kill_switch_set",
                     {"enabled": arg == "on", "from": current, "to": arg,
                      "via": "slack",
                      **({"message": core_submit.kill_switch_message()}
                         if arg == "on" else {})})
    cfg.invalidate_cache()   # the kill switch must take effect on the next call
    log.warning("kill_switch toggled to %s by %s", arg, actor)
    # The switch is on now, so no new query starts. Then the running reads of
    # every user stop, as on the web door. Writes and DDL keep running.
    cancelled = kill_switch.stop_running_reads(user_id, actor) if arg == "on" else 0
    stopped = ""
    if arg == "on":
        stopped = (" QueryHub could not read the running queries, so it cancelled none."
                   if cancelled is None else
                   f" It cancelled {cancelled} running read-only "
                   f"{'query' if cancelled == 1 else 'queries'}. "
                   "Writes and DDL continue to run.")
    _respond(respond,
             f":zap: {actor} set `kill_switch` to *{arg}*. "
             f"It was `{current}`.{stopped}")


# ---------- /sql teams ----------

def _handle_teams(user_id, rest, client, respond, body):
    """Two shapes:
      /sql teams                  → all teams with member + grant counts
      /sql teams <name>           → drill into one team: members + grants
    """
    arg = rest.strip().split()[0] if rest.strip() else ""
    if arg:
        _handle_one_team(arg, respond)
        return

    rows = teams.list_team_summaries()
    if not rows:
        _respond(respond, "_There are no teams yet._")
        return
    header = (f"{_trunc('TEAM', 22)} {_trunc('MEMBERS', 9)} "
              f"{_trunc('GRANTS', 8)} DESCRIPTION")
    lines = [header]
    for r in rows:
        lines.append(
            f"{_trunc(r['name'], 22)} "
            f"{_trunc(str(r['member_count']), 9)} "
            f"{_trunc(str(r['grant_count']), 8)} "
            f"{(r['description'] or '—')[:60]}"
        )
    _respond(respond,
             f"*Teams ({len(rows)}):*\n" + _code_block(lines)
             + "\nTo see one team: `/sql teams <name>`")


def _handle_one_team(team_name, respond):
    # Both shapes go through teams.py so they follow `access_model_v2` with
    # the resolver. Reading the legacy tables here would have been correct
    # today — the mirror keeps them equal — and wrong the day writes move,
    # which is the kind of correctness that expires without failing.
    detail = teams.team_detail(team_name)
    if detail is None:
        _respond(respond,
                 f":question: There is no team with the name `{team_name}`. "
                 "Run `/sql teams` to see all teams.")
        return
    team, grants, members = detail["team"], detail["grants"], detail["members"]

    lines = [
        f"Team        : {team['name']}",
        f"Description : {team['description'] or '—'}",
        f"Created     : {team['created_at']:%Y-%m-%d}",
        "",
    ]
    lines.append(f"Members ({len(members)}):")
    if members:
        for m in members:
            lines.append(f"  • {_trunc(m['name'], 24)} {m['slack_user_id']}")
    else:
        lines.append("  (none)")
    lines.append("")
    lines.append(f"Grants ({len(grants)}):")
    if grants:
        for g in grants:
            dbs = "all DBs" if not g["allowed_databases"] else\
                  f"DBs: {', '.join(g['allowed_databases'][:5])}" +\
                  (f" (+{len(g['allowed_databases']) - 5} more)"
                   if len(g["allowed_databases"]) > 5 else "")
            role_bit = f" role={g['target_role']}" if g["target_role"] else ""
            # A team is never a super-admin: on an Athena archive it reads RO.
            mode = engines.shown_tier(g.get("engine"), g["mode"])
            lines.append(
                f"  • {_trunc(g['alias'], 28)} [{mode.upper():>3}] "
                f"{dbs}{role_bit}"
            )
    else:
        lines.append("  (none)")

    _respond(respond, f"*Team `{team['name']}`:*\n" + _code_block(lines))


# ---------- /sql templates ----------

def _handle_templates(user_id, rest, client, respond, body):
    """Management surface for saved templates. To USE a template, pick
    it from the dropdown at the top of the /sql modal. This subcommand
    handles the rarer operations:

        /sql templates                       → list own + shared
        /sql templates delete <name>         → drop (owner only)
        /sql templates share <name>          → flip is_shared TRUE
        /sql templates unshare <name>        → flip is_shared FALSE
    """
    parts = rest.strip().split(maxsplit=1)
    head = parts[0].lower() if parts else ""
    tail = parts[1].strip() if len(parts) > 1 else ""

    if not head:
        _list_templates(user_id, respond)
        return
    if head in ("delete", "rm", "remove"):
        if not tail:
            _respond(respond, "Usage: `/sql templates delete <name>`")
            return
        ok = templates.delete(user_id, tail)
        if ok:
            _respond(respond, f":wastebasket: You deleted the template `{tail}`.")
        else:
            _respond(respond,
                     f":question: You do not own a template with the name `{tail}`. "
                     f"Only the owner can delete a shared template.")
        return
    if head in ("share", "unshare"):
        if not tail:
            _respond(respond, f"Usage: `/sql templates {head} <name>`")
            return
        is_shared = (head == "share")
        ok = templates.set_shared(user_id, tail, is_shared)
        if ok:
            done = (f"You shared the template `{tail}` with the workspace."
                    if is_shared else f"You made the template `{tail}` personal.")
            _respond(respond, f":lock_with_ink_pen: {done}")
        else:
            _respond(respond,
                     f":question: You do not own a template with the name `{tail}`. "
                     f"Only the owner can change the share setting.")
        return

    # Anything else (e.g. someone typing `/sql templates foo`) → point
    # them at the modal, which is the primary way to use a template now.
    _respond(respond,
             f":bulb: To use the template `{rest.strip()}`:\n"
             f"1. Run `/sql`.\n"
             f"2. Pick the template in *Load from a saved template*, "
             f"near the bottom of the form.\n"
             f"Other actions: `/sql templates delete <name>`, `share <name>`, "
             f"`unshare <name>`.")


def _list_templates(user_id, respond):
    data = templates.list_for(user_id)
    own = data["own"]
    shared = data["shared"]
    if not own and not shared:
        _respond(respond,
                 "_You have no saved templates yet._ To save one:\n"
                 "1. Run `/sql`.\n"
                 "2. Complete the form.\n"
                 "3. Type a name in *Save as template*.\n"
                 "4. Submit the form. QueryHub saves the query as a template "
                 "when you submit it.")
        return

    sections = []
    if own:
        header = (f"{_trunc('NAME', 24)} {_trunc('TARGET', 26)} "
                  f"{_trunc('DB', 18)} {_trunc('USES', 5)} SHARED")
        lines = [header]
        for r in own:
            shared_mark = "yes" if r["is_shared"] else "no"
            lines.append(
                f"{_trunc(r['name'], 24)} "
                f"{_trunc(r['target_alias'] or '—', 26)} "
                f"{_trunc(r['database_name'] or '—', 18)} "
                f"{_trunc(str(r['use_count']), 5)} "
                f"{shared_mark}"
            )
        sections.append(f"*Your templates ({len(own)}):*\n" + _code_block(lines))

    if shared:
        header = (f"{_trunc('NAME', 22)} {_trunc('OWNER', 13)} "
                  f"{_trunc('TARGET', 26)} {_trunc('DB', 18)} USES")
        lines = [header]
        for r in shared:
            lines.append(
                f"{_trunc(r['name'], 22)} "
                f"{_trunc(r['owner_slack_id'], 13)} "
                f"{_trunc(r['target_alias'] or '—', 26)} "
                f"{_trunc(r['database_name'] or '—', 18)} "
                f"{r['use_count']}"
            )
        sections.append(f"*Shared templates ({len(shared)}):*\n" + _code_block(lines))

    sections.append("How to use a template: `/sql templates <name>`")
    sections.append("Manage: `/sql templates delete <name>` · `/sql templates share <name>`")
    _respond(respond, "\n\n".join(sections))


# ---------- /sql batch ----------

def _handle_batch(user_id, rest, client, respond, body):
    """Open the batch modal. Gated by bot_config.batch_enabled so we
    can ship the wiring dark and flip it on after smoke-testing."""
    if not bundles.is_enabled():
        _respond(respond,
                 ":information_source: Batch mode is disabled. "
                 "Use `/sql` to submit a single query.")
        return
    trigger_id = body.get("trigger_id")
    if not trigger_id:
        _respond(respond, ":x: The batch form did not open: "
                          "the Slack request has no `trigger_id`.")
        return
    try:
        client.views_open(
            trigger_id=trigger_id,
            view=modal.build_batch_modal(
                item_count=1,
                max_items=bundles.max_items(),
                principal_id=user_id,
            ),
        )
    except Exception:
        log.exception("views_open failed for /sql batch")
        _respond(respond, ":x: The batch form did not open. Check the bot logs.")


def _handle_import(user_id, rest, client, respond, body):
    """Open the CSV import modal. Gated by bot_config.csv_import_enabled
    and the per-user import grant."""
    if not csv_import.is_enabled():
        _respond(respond, ":information_source: CSV import is disabled.")
        return
    if not csv_import.can_import(user_id):
        _respond(respond,
                 ":no_entry: Refused: you do not have import permission. "
                 "Ask the DBA team for CSV import access.")
        return
    trigger_id = body.get("trigger_id")
    if not trigger_id:
        _respond(respond, ":x: The import form did not open: "
                          "the Slack request has no `trigger_id`.")
        return
    try:
        client.views_open(trigger_id=trigger_id, view=modal.build_import_modal())
    except Exception:
        log.exception("views_open failed for /sql import")
        _respond(respond, ":x: The import form did not open. Check the bot logs.")


# ---------- schema catalog (tables / schema / findcol) ----------


def _allowed_schema_targets(user_id: str) -> list:
    """Targets whose schema this user may browse: admins see every enabled
    target, everyone else the targets they hold a grant on."""
    if admins.is_admin(user_id):
        return targets_mod.list_enabled()
    return teams.list_targets_for_user(user_id)


def _split_target_db(token: str) -> tuple[str, str | None]:
    """`target/db` → (target, db); bare `target` → (target, None)."""
    if "/" in token:
        target_part, database = token.split("/", 1)
        return target_part, (database or None)
    return token, None


def _resolve_target(user_id: str, name: str):
    """Match `name` against the user's browsable targets: exact alias
    first, then unique substring. Returns (target, error_text)."""
    allowed = _allowed_schema_targets(user_id)
    exact = [t for t in allowed if t.alias == name]
    if exact:
        return exact[0], None
    subs = [t for t in allowed if name.lower() in t.alias.lower()]
    if len(subs) == 1:
        return subs[0], None
    if len(subs) > 1:
        opts = ", ".join(f"`{t.alias}`" for t in subs[:8])
        return None, (f"`{name}` matches more than one target. "
                      f"Did you mean one of these: {opts}?")
    return None, (f"No target that you can browse matches `{name}`. "
                  f"Run `/sql whoami` to see your grants.")


def _resolve_database(user_id: str, target,
                      database: str | None) -> tuple[str | None, str | None]:
    """Default to the target's default database; verify the user's grant covers
    it AND that a snapshot exists. Returns (database, error_text).

    The grant check is the part that was missing. `_resolve_target` filters by
    TARGET grant, so a user with a grant on the target could browse the schema
    of a database that grant does not include. Reproduced on this deployment
    2026-07-30 against a real restricted grant: `teams.can_use_database` said
    False for a database outside the grant, and this function returned it
    anyway. Table and column names are not row data, but they are the map of
    somebody else's system — and the web UI already gates the same view by
    database (`routes_data._granted_db`), so the two transports disagreed about
    who may see what.

    `teams.can_use_database` is the same helper the submit path uses, so there
    is one rule rather than a second copy that can drift from it.
    """
    database = database or target.default_database
    if database and not teams.can_use_database(user_id, target.id, database):
        allowed = teams.allowed_databases_for_user(user_id, target.id)
        if allowed:
            sample = ", ".join(f"`{d}`" for d in sorted(allowed)[:8])
            more = "" if len(allowed) <= 8 else f" (+{len(allowed) - 8} more)"
            return None, (f"Your grant on `{target.alias}` does not include "
                          f"the database `{database}`. Allowed databases: {sample}{more}.")
        return None, (f"Your grant on `{target.alias}` does not include "
                      f"the database `{database}`. Run `/sql whoami` to see your grants.")
    snapshotted = schema_catalog.list_snapshot_databases(target.id)
    if database in snapshotted:
        return database, None
    if snapshotted:
        return None, (f"There is no schema snapshot for `{target.alias}/{database}`. "
                      f"Databases with a snapshot: "
                      + ", ".join(f"`{d}`" for d in snapshotted))
    return None, (f"There is no schema snapshot for `{target.alias}`. "
                  f"Cause: the hourly catalog job did not read it yet, "
                  f"or its RO credential is missing.")


def _snapshot_note(target_id: int, database: str) -> str:
    ts = schema_catalog.snapshot_info(target_id, database)
    if ts is None:
        return ""
    return f"_snapshot {display_time.stamp(ts)}_"


def _handle_tables(user_id, rest, client, respond, body):
    """`/sql tables <target>[/<db>] [pattern]` — list tables from the
    schema snapshot (partitions collapsed into their parent)."""
    parts = rest.strip().split(maxsplit=1)
    if not parts:
        _respond(respond, "Usage: `/sql tables <target>[/<db>] [pattern]`")
        return
    target_part, database = _split_target_db(parts[0])
    pattern = parts[1].strip() if len(parts) > 1 else ""
    target, err = _resolve_target(user_id, target_part)
    if err:
        _respond(respond, err)
        return
    database, err = _resolve_database(user_id, target, database)
    if err:
        _respond(respond, err)
        return
    rows = schema_catalog.search_tables(target.id, database, pattern, limit=40)
    if not rows:
        _respond(respond,
                 f"No table in `{target.alias}/{database}` matches `{pattern}`.")
        return
    name_w = min(max(len(f"{r['schema_name']}.{r['table_name']}") for r in rows), 44)
    lines = [
        f"{_trunc(r['schema_name'] + '.' + r['table_name'], name_w):<{name_w}}  "
        f"{schema_catalog.table_summary_line(r)}"
        for r in rows
    ]
    head = (f"*{target.alias}/{database}* — {len(rows)} table(s)"
            + (f" matching `{pattern}`" if pattern else "")
            + (" (top 40 by size)" if len(rows) == 40 else ""))
    _respond(respond, f"{head}\n{_code_block(lines)}\n"
                      f"{_snapshot_note(target.id, database)}")


def _handle_schema(user_id, rest, client, respond, body):
    """`/sql schema <target>[/<db>] <table>` — columns, indexes and FKs
    for one table, from the schema snapshot."""
    parts = rest.strip().split(maxsplit=1)
    if len(parts) < 2:
        _respond(respond, "Usage: `/sql schema <target>[/<db>] <table>`")
        return
    target_part, database = _split_target_db(parts[0])
    table_ref = parts[1].strip()
    target, err = _resolve_target(user_id, target_part)
    if err:
        _respond(respond, err)
        return
    database, err = _resolve_database(user_id, target, database)
    if err:
        _respond(respond, err)
        return
    res = schema_catalog.get_table(target.id, database, table_ref)
    if res is None:
        hits = schema_catalog.search_tables(target.id, database, table_ref, limit=8)
        hint = ""
        if hits:
            hint = ("\nClose matches: "
                    + ", ".join(f"`{r['schema_name']}.{r['table_name']}`"
                                for r in hits))
        _respond(respond,
                 f"There is no table `{table_ref}` in `{target.alias}/{database}`.{hint}")
        return
    if isinstance(res, list):
        opts = ", ".join(f"`{r['schema_name']}.{r['table_name']}`" for r in res)
        _respond(respond,
                 f"`{table_ref}` exists in more than one schema: {opts}. "
                 f"Type the name with its schema, as `schema.table`.")
        return
    trow, cols = res
    name = f"{trow['schema_name']}.{trow['table_name']}"
    out = [f"*{name}*  ·  {schema_catalog.table_summary_line(trow)}",
           _code_block(schema_catalog.format_columns(cols).split("\n"))]
    idx_line = schema_catalog.format_indexes(trow.get("indexes"))
    if idx_line:
        out.append(f"*Indexes:* {idx_line}"[:2900])
    fk_line = schema_catalog.format_fks(trow.get("foreign_keys"))
    if fk_line:
        out.append(f"*Foreign keys:* {fk_line}"[:2900])
    out.append(_snapshot_note(target.id, database))
    _respond(respond, "\n".join(out))


def _handle_findcol(user_id, rest, client, respond, body):
    """`/sql findcol <pattern>` — search column names across every target
    the user can browse. The one thing a per-DB IDE can't do."""
    pattern = rest.strip()
    if not pattern:
        _respond(respond, "Usage: `/sql findcol <column-name-pattern>`")
        return
    allowed = _allowed_schema_targets(user_id)
    if not allowed:
        _respond(respond, "You do not have access to any target yet.")
        return
    by_id = {t.id: t for t in allowed}
    rows = schema_catalog.find_column(pattern, list(by_id), limit=40)
    if not rows:
        _respond(respond,
                 f"No column on your {len(by_id)} target(s) "
                 f"matches `{pattern}`.")
        return
    lines = []
    for r in rows:
        alias = by_id[r["target_server_id"]].alias
        loc = f"{alias}/{r['database_name']}"
        tbl = f"{r['schema_name']}.{r['table_name']}.{r['column_name']}"
        lines.append(f"{_trunc(loc, 30):<30}  {_trunc(tbl, 52):<52}  {r['data_type']}")
    head = (f"*{len(rows)} column(s)* matching `{pattern}` across "
            f"{len(by_id)} target(s)"
            + (" (top 40 by table size)" if len(rows) == 40 else ""))
    _respond(respond, f"{head}\n{_code_block(lines)}")


# NO DM PREFILL, and this is a platform rule rather than a missing feature.
#
# `/sql grant` is usually typed in the conversation where the access was asked
# for, so opening the modal with that person already picked is the obvious
# thing to want. It cannot be done: a DM between two PEOPLE is a conversation
# the bot is not a member of, and a bot token may only read conversations it
# belongs to. `conversations.info` on that channel answers `channel_not_found`
# — measured 2026-08-31 — and no scope changes that; `im:read` covers the
# bot's own DMs only. The slash-command payload carries `channel_id` and
# `channel_name: "directmessage"`, and nothing that names the other person.
#
# The way to get this is a MESSAGE SHORTCUT ("Grant QueryHub access" on the
# message that asked for it): that payload does carry `message.user`, works in
# a DM the app is not in, and hands over the request text as the reason. It
# needs the shortcut registered on the Slack app before any code here is worth
# writing.


def _handle_grant(user_id, rest, client, respond, body):
    """Open the access-grant modal. Admin-gated by the registry; finer
    `can_grant` capability is re-checked here (a plain admin without
    can_grant / super-admin gets a clear no)."""
    cap = grants.authz(user_id)
    if cap is None:
        _respond(respond,
                 ":no_entry: Refused: you do not have permission to grant access. "
                 "Ask a super-admin to enable `can_grant` for you.")
        return
    trigger_id = body.get("trigger_id")
    if not trigger_id:
        _respond(respond, ":x: The grant form did not open: "
                          "the Slack request has no `trigger_id`.")
        return
    try:
        client.views_open(
            trigger_id=trigger_id,
            view=admin_grant.grant_modal(
                allowed_tiers=grants.allowed_tiers(cap),
                max_days=auto_approve_limits.max_days()),
        )
    except Exception:
        log.exception("views_open failed for /sql grant")
        _respond(respond, ":x: The grant form did not open. Check the bot logs.")


def _handle_revoke(user_id, rest, client, respond, body):
    """Open the revoke modal (pick a user → see + remove their grants)."""
    if grants.authz(user_id) is None:
        _respond(respond, ":no_entry: Refused: you do not have permission to revoke access.")
        return
    trigger_id = body.get("trigger_id")
    if not trigger_id:
        _respond(respond, ":x: The revoke form did not open: "
                          "the Slack request has no `trigger_id`.")
        return
    try:
        client.views_open(trigger_id=trigger_id, view=admin_grant.revoke_modal())
    except Exception:
        log.exception("views_open failed for /sql revoke")
        _respond(respond, ":x: The revoke form did not open. Check the bot logs.")


# ---------- registry ----------

# (name, handler, admin_only, description)
_SUBCOMMANDS: list[tuple[str, callable, bool, str]] = [
    ("help",    _handle_help,    False, "Show this command list"),
    ("whoami",  _handle_whoami,  False, "Show your roles and grants"),
    ("history", _handle_history, False, "Show your last 10 requests"),
    ("teams",   _handle_teams,   False, "List the teams. To see one team: `/sql teams <name>`"),
    ("templates", _handle_templates, False, "Manage your saved templates: list, delete, share. To use a template, pick it in the /sql form."),
    ("batch",   _handle_batch,   False, "Submit up to N queries in one approval round"),
    ("import",  _handle_import,  False, "Load a CSV file into the dba schema. You need import permission."),
    ("tables",  _handle_tables,  False, "List the tables on a target: `/sql tables <target>[/<db>] [pattern]`"),
    ("schema",  _handle_schema,  False, "Show the columns and indexes of a table: `/sql schema <target>[/<db>] <table>`"),
    ("findcol", _handle_findcol, False, "Search column names on all your targets: `/sql findcol <pattern>`"),
    ("claude",  claude_cmd.handle, False, claude_cmd.DESCRIPTION),
    ("grant",   _handle_grant,   True,  "Grant a user access to a target. You pick the user, the RDS and the tier."),
    ("revoke",  _handle_revoke,  True,  "Revoke a user's access to a target"),
    ("roles",   _handle_roles,   True,  "Show the roles and grants of all users"),
    ("pending", _handle_pending, True,  "Show the unfinished requests"),
    ("kill",    _handle_kill,    True,  "Set the master kill switch to on or off"),
]
