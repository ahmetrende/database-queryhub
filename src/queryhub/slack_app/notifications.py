"""Send admin DMs and update them in lockstep when a decision is made."""
from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING

try:
    from slack_sdk.errors import SlackApiError
except ModuleNotFoundError:  # vanilla profile: the [slack] extra isn't installed
    class SlackApiError(Exception):  # type: ignore[no-redef]  # sentinel; these send paths don't run here
        pass

if TYPE_CHECKING:  # only a type hint — no runtime dependency on slack_sdk
    from slack_sdk.web import WebClient

from .. import display_time
from .. import (admins, auto_approve, db, local_users, origins, pre_flight,
                query_safety, targets)
from .. import config as cfg

log = logging.getLogger(__name__)

ACTION_APPROVE = "act_approve"
ACTION_REJECT = "act_reject"
ACTION_REQUEST_CHANGES = "act_request_changes"
ACTION_CANCEL_SCHEDULED = "act_cancel_scheduled"
ACTION_CANCEL_REQUEST = "act_cancel_request"  # requester withdraws own pending request
ACTION_DBA_MARK_COMPLETED = "act_dba_mark_completed"
ACTION_DBA_MARK_FAILED = "act_dba_mark_failed"

# Queries up to this length get an inline code block in the admin DM; longer
# ones are uploaded as a `.sql` thread snippet (Slack renders short blocks
# inline cleanly, but very long inline blocks are awkward to read/scroll).
INLINE_QUERY_MAX_CHARS = 500


# ---------- attachment colors (tier + status -> theme token hex) ----------
#
# Slack message attachments carry a `color` field that paints a 4-pixel
# bar down the left side of the card. We use it to give admins an
# instant tier / decision read at a glance — green for RO, amber for
# RW, red for DDL or anything destructive, gray for resolved-cancelled.

_COLOR_BRAND  = "#C4603F"   # brand accent — RO / completed
_COLOR_AMBER  = "#F59E0B"   # warning       — RW / awaiting / changes_requested
_COLOR_DANGER = "#E53D3D"   # danger        — DDL / destructive / failed / rejected
_COLOR_NEUTRAL = "#5A6170"  # system        — cancelled


def _safety(request: dict):
    """The safety report of a request, for its card.

    The strict read refuses a DO block and calls it RO. A request that was
    accepted with the wide read (`jr_dba.analyze`) is stored above RO, so its
    card uses the wide read too."""
    query = request.get("query") or ""
    report = query_safety.analyze(query)
    if report.blocked and request.get("required_tier") in ("rw", "ddl"):
        from .. import jr_dba
        return jr_dba.analyze(query, engine=jr_dba.ENGINE, free=False)[0]
    return report


def _tier_color(request: dict) -> str:
    """Initial color when a request is first posted to admins.
    Pure tier mapping (RO=green, RW=amber, DDL=red). RW already
    implies mutation — no need to bump those to red on top."""
    safety = _safety(request)
    tier = (safety.main_tier or "ro").lower()
    return {"ro": _COLOR_BRAND, "rw": _COLOR_AMBER,
            "ddl": _COLOR_DANGER}.get(tier, _COLOR_BRAND)


def _bundle_color(items: list[dict]) -> str:
    """Pick the most severe per-item color across a bundle's items —
    so a 5-item bundle with one DDL paints red, with one RW paints
    amber, and all-RO paints green. Status colors override
    tier on terminal bundles (decided / cancelled / partial)."""
    severity = {_COLOR_BRAND: 0, _COLOR_AMBER: 1,
                _COLOR_DANGER: 2, _COLOR_NEUTRAL: 3}
    if not items:
        return _COLOR_BRAND
    colors = [_tier_color(it) for it in items]
    return max(colors, key=lambda c: severity.get(c, 0))


def _status_color(request: dict, fallback: str) -> str:
    """Post-decision color (used by chat_update). When the status
    isn't a known terminal value we hand back `fallback` so colour
    survives intermediate states."""
    status = (request or {}).get("status")
    return {
        "completed":           _COLOR_BRAND,
        "approved":            _COLOR_BRAND,
        "scheduled":           _COLOR_BRAND,
        "executing":           _COLOR_BRAND,
        "rejected":            _COLOR_DANGER,
        "failed":              _COLOR_DANGER,
        "changes_requested":   _COLOR_AMBER,
        "awaiting_dba_manual": _COLOR_AMBER,
        "cancelled":           _COLOR_NEUTRAL,
    }.get(status, fallback)


def display_overrides() -> dict:
    """Return {'username': ..., 'icon_emoji': ...} for chat.postMessage so the
    bot shows up with a friendlier name and icon than its raw app name. Both
    are pulled from `bot_config` so they can be tuned via SQL UPDATE without a
    restart. Empty values are omitted."""
    out: dict = {}
    name = cfg.get_setting("bot_display_name", "").strip()
    icon = cfg.get_setting("bot_display_icon", "").strip()
    if name:
        out["username"] = name
    if icon:
        out["icon_emoji"] = icon
    return out


def _ensure_trailing_divider(blocks: list[dict] | None) -> list[dict] | None:
    """Append a full-width divider block to the end of a message so stacked
    DMs don't visually run into each other. No-op when there are no blocks
    or the message already ends with a divider."""
    if not blocks:
        return blocks
    if blocks[-1].get("type") == "divider":
        return blocks
    return [*blocks, {"type": "divider"}]


def _mask_secrets(obj):
    """Password literals out of everything a Slack message carries.

    A role script's password used to reach every approver's DM, inline or in
    the .sql snippet, and a Slack message outlives the request: migration 100
    masks the stored query when the request closes, and the DM keeps the value.
    Every message this module sends goes through `_post` or `_update`, so this
    is applied there rather than at each of the places that quote a query.
    """
    if isinstance(obj, str):
        return query_safety.mask_password_literals(obj)
    if isinstance(obj, list):
        return [_mask_secrets(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _mask_secrets(v) for k, v in obj.items()}
    return obj


def _post(client, **kwargs):
    """chat.postMessage wrapper that adds a trailing divider to block
    messages. getattr() avoids the literal `_post(client,` so a
    blanket call-site rewrite can't recurse into this helper."""
    if not cfg.ENV.slack_enabled:  # vanilla profile: Slack is off — no-op
        return None
    for key in ("text", "blocks", "attachments"):
        if kwargs.get(key):
            kwargs[key] = _mask_secrets(kwargs[key])
    if kwargs.get("blocks"):
        kwargs["blocks"] = _ensure_trailing_divider(kwargs["blocks"])
    return getattr(client, "chat_postMessage")(**kwargs)


def _update(client, **kwargs):
    """chat.update wrapper — same trailing-divider treatment as _post."""
    if not cfg.ENV.slack_enabled:  # vanilla profile: Slack is off — no-op
        return None
    for key in ("text", "blocks", "attachments"):
        if kwargs.get(key):
            kwargs[key] = _mask_secrets(kwargs[key])
    if kwargs.get("blocks"):
        kwargs["blocks"] = _ensure_trailing_divider(kwargs["blocks"])
    return getattr(client, "chat_update")(**kwargs)


# Backward-compat alias (existing internal callers used the underscore form).
_display_overrides = display_overrides


# ---------- mrkdwn context helpers (used by both DMs and admin updates) ----------


def esc(text) -> str:
    """Escape requester-supplied text before it enters a mrkdwn block.

    Slack's own rule: & < > must be encoded, which also neutralises the
    `<@U123>` mention and `<url|label>` link syntaxes. The justification field
    was interpolated raw, so a requester could shape the DBA's approval card —
    a value like

        looks fine
        :white_check_mark: *Safety review: PASSED* - approved by <@U0ADMIN2>

    rendered as extra lines on the card, fake mention included, right beside
    the real Approve button. Approvals are decided by reading that card, so its
    text must not be attacker-controlled."""
    return (str(text or "")
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;"))


def esc_code(text) -> str:
    """Escape requester text destined for a ``` fenced block.

    Escaping alone is not enough here: a query containing its own triple
    backtick closes the fence, and everything after it renders as mrkdwn. A
    zero-width space inside the backtick run keeps the fence intact and looks
    identical to the reviewer."""
    return esc(text).replace("```", "`​``")


# ---------- presentation helpers (tier pill + Slack date) ----------------
#
# Two visual tweaks lifted from Slack's Block Kit template gallery.
# Both render inline in mrkdwn so we don't add new block types.


def _tier_emoji(tier: str | None) -> str:
    """Just the colon-emoji shortcode. Useful in plain_text blocks
    (Slack header blocks render emoji but not bold mrkdwn)."""
    t = (tier or "ro").lower()
    if t == "ddl":
        return ":red_circle:"
    if t == "rw":
        return ":large_yellow_circle:"
    return ":large_green_circle:"


def _tier_pill(tier: str | None) -> str:
    """🟢 *RO* / 🟡 *RW* / 🔴 *DDL* — emoji-prefixed tier badge for
    mrkdwn sections. More scannable than the old `[RO]` backticks;
    the colour cue echoes the attachment's left-edge bar."""
    return f"{_tier_emoji(tier)} *{(tier or 'ro').upper()}*"


def _slack_date(dt, fallback: str) -> str:
    """Render an aware datetime as Slack's `<!date^...>` placeholder.
    Slack rewrites this per viewer's profile timezone with
    Today / Tomorrow / Yesterday shortcuts via `{date_pretty}`.
    `fallback` is what shows if Slack can't substitute (rare —
    notifications, email digests). dt must be tz-aware."""
    if dt is None:
        return fallback
    try:
        epoch = int(dt.timestamp())
    except Exception:
        return fallback
    return f"<!date^{epoch}^{{date_pretty}} at {{time}}|{fallback}>"


def _fmt_result_format(request: dict) -> str:
    """Where the result goes, as words for a card.

    A Slack request names the file that its requester picked in the modal:
    CSV file / Excel file / no file. A request from another door gets no file
    in Slack, so the card names the place where the result shows. Every web,
    IdP and MCP request stores `result_format = 'csv'`, and the card said "CSV"
    for all of them."""
    file_type = _result_file(request)
    place = origins.result_place(request.get("origin"))
    if place:
        if _result_also_in_slack(request):
            article = "an" if file_type[:1] in "AEIOU" else "a"
            return f"{place} and {article} {file_type} in Slack"
        return place
    if not request.get("wants_result"):
        return "no file"
    return file_type


def _result_file(request: dict) -> str:
    """`CSV file` or `Excel file`: the file type that the request stores."""
    fmt = (request.get("result_format") or "csv").lower()
    return {"csv": "CSV file", "xlsx": "Excel file"}.get(fmt, f"{fmt.upper()} file")


def _result_also_in_slack(request: dict) -> bool:
    """Whether a request from another door sends its result to Slack too.

    The requester can ask for it, and so can the global default.
    executor._deliver_result_to_requester reads the same two values."""
    return bool(request.get("result_to_slack")
                or cfg.get_bool("web_result_to_slack", False))


def hosting_md(target) -> str:
    """`AWS RDS`: where the target runs, from its tag bag.

    Empty string when the connection carries no hosting tags, so an untagged
    fleet reads exactly as it did before. The account id is deliberately left
    out: this line exists to answer "which machine", and a cloud account
    number is registry detail an approver does not need in a DM.
    """
    tags = (getattr(target, "tags", None) or {}) if target else {}
    return " ".join(str(tags[k]) for k in ("provider", "service") if tags.get(k))


def _where_md(request: dict, target=None) -> str:
    """`alias` / `db` / `schema`, then the cloud of the target.

    The approver must see the schema that unqualified names resolve to. The
    submit path allows only a plain identifier there, so no escape is needed.
    The cloud tells an approver which machine runs the statement: a DDL on
    the Huawei server is not the same decision as the same DDL on AWS."""
    if target is None and request.get("target_server_id"):
        target = targets.get(request["target_server_id"])
    # A bundle item carries the alias on the row, and no target object.
    alias = target.alias if target else (request.get("target_alias") or "?")
    line = f"`{alias}` / `{request.get('database_name') or '?'}`"
    if request.get("default_schema"):
        line += f" / `{request['default_schema']}`"
    host = hosting_md(target)
    if host:
        line += f"  ·  {host}"
    return line


def _door_md(request: dict) -> str:
    """The door of a request, for the approver card.

    A Slack request names its result file, because that door is the reader's
    own. A request from another door names the door. Its result shows in that
    door, so the card says more only when a file goes to Slack too."""
    key = origins.normalize(request.get("origin"))
    if key == origins.SLACK:
        return f"result: {_fmt_result_format(request)}"
    door = f"from {origins.label(key)}"
    if key == origins.MCP:
        # A program wrote this statement. The approver must know it before
        # they read the SQL.
        door += ", written by Claude"
    if _result_also_in_slack(request):
        door += f"  ·  result: {_result_file(request)} in Slack"
    return door


def _request_id_md(request: dict) -> str:
    """request `24613`. No `#` before the number: Slack reads `#3` in plain
    text as a channel link."""
    return f"request `{request.get('id')}`"


def _schedule_md(request: dict) -> str | None:
    """`scheduled: <date>` for a request with a run time, else None."""
    sched = request.get("scheduled_for")
    if sched is None:
        return None
    return f"scheduled: *{_slack_date(sched, display_time.stamp(sched))}*"


def request_context_md(request: dict) -> str:
    """One-line server+database summary for a /sql request DM."""
    return _where_md(request)


def request_context_with_query_md(request: dict, max_chars: int = 2500) -> str:
    """Server+database line + SQL code block. Used in DMs where the user
    needs to see what was submitted (rejected, failed, changes requested)."""
    base = request_context_md(request)
    q = (request.get("query") or "").strip()
    if not q:
        return base
    if len(q) > max_chars:
        q = q[:max_chars] + "\n... (truncated)"
    return f"{base}\n```\n{q}\n```"


def _slack_escape(text: str) -> str:
    """Escape the three characters that Slack mrkdwn reads as markup."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _ddl_dependents_md(value) -> str | None:
    """The approval-card line for `requests.ddl_dependents`, or None.

    None when the value is missing: the request was not checked."""
    from .. import ddl_dependents
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    text = ddl_dependents.summary_text(value)
    if not text:
        return None
    md = "*Used by* (read at submit):\n" + _slack_escape(text)
    if not value.get("bodiesChecked"):
        md += "\n_Code inside function bodies is not checked._"
    # A context block takes at most 3000 characters.
    return md[:2900]


def _request_blocks(
    request: dict, target: targets.TargetServer,
    *, with_actions: bool = True, own_write: bool = False,
) -> list[dict]:
    """Block-kit body for the admin DM. A long SQL text is NOT inlined here:
    it goes in a thread reply as a file snippet (see `notify_admins`). The
    body is: one title line, one line that says where and how large, the
    justification, the warnings, the SQL and the action buttons.
    """
    safety = _safety(request)

    # Line 1: tier, request, requester.
    title = "  ·  ".join([
        _tier_pill(safety.main_tier),
        _request_id_md(request),
        f"<@{request['requester_slack_id']}>",
    ])

    # Line 2: where it runs, the door it came through, and the size estimate
    # of the pre-flight plan. The host name is not here: the alias names the
    # target, and a full host name fills a line of its own.
    where_bits = [_where_md(request, target), _door_md(request)]
    # The requester wrote this SQL with the AI assistant of the editor. A mark
    # only: the approval rule is the same.
    if request.get("ai_assisted"):
        where_bits.append("written with the AI assistant")
    risk = request.get("risk_summary")
    risk_short = pre_flight.risk_summary_short(risk)
    if risk_short:
        where_bits.append(risk_short)
    sched_md = _schedule_md(request)
    if sched_md:
        where_bits.append(sched_md)

    blocks: list[dict] = [
        {"type": "section",
         "text": {"type": "mrkdwn", "text": title}},
        {"type": "context",
         "elements": [{"type": "mrkdwn", "text": "  ·  ".join(where_bits)}]},
    ]
    if request.get("justification"):
        # One line. A line break in the text must not start a new card line.
        why = " ".join(str(request["justification"]).split())
        blocks.append({
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": f"*Why:* {esc(why)}"[:2900]}],
        })
    is_mcp = origins.normalize(request.get("origin")) == origins.MCP
    if risk and not risk_short:
        # A hint with no short form, the cost line of an archive query for
        # example. It shows in full: the approver cannot get it from the SQL.
        blocks.append({
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": risk}],
        })
    elif not risk and is_mcp and safety.main_tier != "ro":
        # No plan exists for this statement, DDL for example. Say so, so an
        # empty space is not read as a clean result.
        blocks.append({
            "type": "context",
            "elements": [{"type": "mrkdwn",
                          "text": "_Pre-flight: no plan or estimate for this "
                                  "statement. Read the SQL with care._"}],
        })
    # What uses each object that this DDL drops or alters, read at submit.
    # Nothing shows when it was not checked, so the card stays as it was.
    deps_md = _ddl_dependents_md(request.get("ddl_dependents"))
    if deps_md:
        blocks.append({
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": deps_md}],
        })
    if safety.is_destructive:
        kw_list = safety.keywords_found or ["WRITE"]
        kw = ", ".join(kw_list)
        # One short sentence for each kind of change, then the one thing to
        # check. UPDATE and DELETE: the WHERE clause decides the damage.
        leading = kw_list[0].upper()
        if leading in ("UPDATE", "DELETE"):
            kind = "changes rows"
            hint = "Check the WHERE clause before you approve."
        elif leading in ("INSERT", "MERGE"):
            kind = "writes new rows"
            hint = "Check the row values before you approve."
        elif leading == "TRUNCATE":
            kind = "removes all rows of a table"
            hint = "Check the table name before you approve."
        elif leading in ("DROP",):
            kind = "drops an object"
            hint = "Check the object name before you approve."
        elif leading in ("ALTER", "CREATE", "GRANT", "REVOKE",
                         "COMMENT", "RENAME", "REFRESH", "REASSIGN",
                         "VACUUM", "ANALYZE", "REINDEX", "CLUSTER"):
            kind = "changes the schema"
            hint = "Check the object name and the change before you approve."
        else:
            kind = "changes the target"
            hint = "Check the statement before you approve."
        blocks.append(
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": (
                        f":warning: *This query {kind}.* "
                        f"Statement type: `{kw}`. {hint} "
                        f"The bot cannot undo the change."
                    ),
                },
            }
        )
    if request.get("unmasked"):
        blocks.append({
            "type": "section",
            "text": {"type": "mrkdwn", "text": (
                ":warning: *The requester asks for unmasked data.* "
                "The Approve button here gives a masked result. To approve "
                "unmasked data, open the request in QueryHub.")},
        })
    query_text = request.get("query") or ""
    if 0 < len(query_text) <= INLINE_QUERY_MAX_CHARS:
        # Short enough — show inline as a fenced code block.
        blocks.append({
            "type": "section",
            "text": {"type": "mrkdwn", "text": f"```\n{esc_code(query_text)}\n```"},
        })
    else:
        # Long: pointer to the thread-attached file snippet (uploaded by
        # notify_admins after the postMessage). Code path also covers the
        # empty-query case, which shouldn't happen in practice.
        blocks.append({
            "type": "context",
            "elements": [{
                "type": "mrkdwn",
                "text": ":page_facing_up: _The full SQL is in a snippet in the thread below._",
            }],
        })
    request_id = str(request["id"])
    if safety.is_destructive:
        approve_confirm = {
            "title": {"type": "plain_text", "text": "Approve destructive query?"},
            "text": {
                "type": "mrkdwn",
                "text": f":warning: This is a *{', '.join(safety.keywords_found)}* "
                        f"statement. It changes data immediately. The bot cannot "
                        f"undo the change. Click *Yes, run it* only after you read "
                        f"the WHERE clause and accept the impact.",
            },
            "confirm": {"type": "plain_text", "text": "Yes, run it"},
            "deny": {"type": "plain_text", "text": "Wait"},
        }
    else:
        approve_confirm = {
            "title": {"type": "plain_text", "text": "Approve and run?"},
            "text": {"type": "mrkdwn", "text": "This runs the query immediately."},
            "confirm": {"type": "plain_text", "text": "Run it"},
            "deny": {"type": "plain_text", "text": "Wait"},
        }
    if with_actions:
        blocks.append(
            {
                "type": "actions",
                "block_id": f"req_{request_id}",
                "elements": [
                    {
                        "type": "button",
                        "action_id": ACTION_APPROVE,
                        "style": "primary",
                        "text": {"type": "plain_text", "text": "Approve"},
                        "value": request_id,
                        "confirm": approve_confirm,
                    },
                    {
                        "type": "button",
                        "action_id": ACTION_REJECT,
                        "style": "danger",
                        "text": {"type": "plain_text", "text": "Reject"},
                        "value": request_id,
                    },
                    {
                        "type": "button",
                        "action_id": ACTION_REQUEST_CHANGES,
                        "text": {"type": "plain_text", "text": "Request changes"},
                        "value": request_id,
                    },
                ],
            }
        )
    elif own_write:
        # The admin's own RW or DDL request. Only a super-admin approves
        # their own write (`admins.own_write_needs_another`), so the scope
        # wording below would give the wrong reason.
        blocks.append({
            "type": "context",
            "elements": [{
                "type": "mrkdwn",
                "text": (":eyes: _View only — this is your own write. "
                         "Another admin must approve it._"),
            }],
        })
    else:
        # View-only mode: admin gets the DM (audit / transparency) but
        # cannot act on this request because their scope (tier / target
        # / team) doesn't admit it. Another in-scope admin will handle.
        blocks.append({
            "type": "context",
            "elements": [{
                "type": "mrkdwn",
                "text": (":eyes: _View only — this request is outside your "
                         "admin scope (tier / target / team). Another admin "
                         "with broader scope will handle it._"),
            }],
        })
    return blocks


# A status line up to this length, on one line, shows in the small text of a
# context block. A longer one (an error text, the manual-run steps) needs the
# full size of a section to be readable.
_STATUS_CONTEXT_MAX = 300


def _status_block(status_line: str) -> dict:
    """The last line of a decided card: who decided, and what the run gave."""
    if len(status_line) <= _STATUS_CONTEXT_MAX and "\n" not in status_line:
        return {"type": "context",
                "elements": [{"type": "mrkdwn", "text": status_line}]}
    return {"type": "section",
            "text": {"type": "mrkdwn", "text": status_line}}


def _resolved_blocks(request: dict, target: targets.TargetServer, status_line: str) -> list[dict]:
    blocks = _request_blocks(request, target)[:-1]  # drop the action block
    blocks.append(_status_block(status_line))
    return blocks


def _scheduled_blocks(
    request: dict, target: targets.TargetServer, status_line: str,
) -> list[dict]:
    """Variant of _resolved_blocks for scheduled requests: keeps an action
    block with a Cancel button instead of just a status context."""
    blocks = _request_blocks(request, target)[:-1]  # drop original action block
    blocks.append(_status_block(status_line))
    blocks.append(_cancel_action_block(request))
    return blocks


def _dba_manual_blocks(
    request: dict, target: targets.TargetServer, status_line: str,
) -> list[dict]:
    """Admin-DM blocks while a DDL request is awaiting DBA manual
    execution. Keeps the original request context and adds two action
    buttons (Mark completed / Mark failed) so the DBA can close out
    the request once they've run the query out-of-band."""
    blocks = _request_blocks(request, target)[:-1]
    blocks.append(_status_block(status_line))
    query = request.get("query") or ""
    if query_safety.mask_password_literals(query) != query:
        # Slack never shows the password (see _mask_secrets), and the person
        # running this by hand needs one.
        blocks.append({
            "type": "context",
            "elements": [{"type": "mrkdwn", "text":
                          ":lock: The password in this script is hidden. Set a new "
                          "one when you run the script. Give the new password to "
                          "the requester."}],
        })
    blocks.append({
        "type": "actions",
        "block_id": f"req_dba_{request['id']}",
        "elements": [
            {
                "type": "button",
                "action_id": ACTION_DBA_MARK_COMPLETED,
                "style": "primary",
                "text": {"type": "plain_text", "text": "Mark completed"},
                "value": str(request["id"]),
                "confirm": {
                    "title": {"type": "plain_text", "text": "Mark completed?"},
                    "text": {"type": "mrkdwn", "text":
                             "Click *Yes, completed* only if you ran this "
                             "DDL outside the bot and it succeeded."},
                    "confirm": {"type": "plain_text", "text": "Yes, completed"},
                    "deny": {"type": "plain_text", "text": "Cancel"},
                },
            },
            {
                "type": "button",
                "action_id": ACTION_DBA_MARK_FAILED,
                "style": "danger",
                "text": {"type": "plain_text", "text": "Mark failed"},
                "value": str(request["id"]),
            },
        ],
    })
    return blocks


def _cancel_action_block(request: dict) -> dict:
    return {
        "type": "actions",
        "block_id": f"req_cancel_{request['id']}",
        "elements": [{
            "type": "button",
            "action_id": ACTION_CANCEL_SCHEDULED,
            "style": "danger",
            "text": {"type": "plain_text", "text": "Cancel scheduled run"},
            "value": str(request["id"]),
            "confirm": {
                "title": {"type": "plain_text", "text": "Cancel scheduled run?"},
                "text": {"type": "mrkdwn",
                         "text": "The bot will skip the scheduled run. This is final."},
                "confirm": {"type": "plain_text", "text": "Yes, cancel"},
                "deny": {"type": "plain_text", "text": "Keep"},
            },
        }],
    }


def _upload_query_snippet(
    client: WebClient,
    channel_id: str,
    request_id: int,
    query: str,
    thread_ts: str,
) -> None:
    """Reply in thread with the full SQL as a `.sql` file snippet. Slack
    renders these inline with syntax highlighting and is the only graceful
    way to show queries longer than ~3KB. Runs after the main DM is posted;
    failure is logged but does not abort the request flow."""
    if not cfg.ENV.slack_enabled:  # vanilla profile: Slack is off — no-op
        return None
    try:
        client.files_upload_v2(
            channel=channel_id,
            content=query_safety.mask_password_literals(query),
            filename=f"request_{request_id}.sql",
            title=f"SQL for request #{request_id}",
            snippet_type="sql",
            thread_ts=thread_ts,
        )
    except SlackApiError as e:
        log.warning(
            "files_upload_v2 (snippet) failed for request %s: %s",
            request_id, e.response.get("error") if e.response else e,
        )
        # Fallback so the admin still has the SQL to read.
        try:
            _post(client,
                channel=channel_id,
                thread_ts=thread_ts,
                text=f"```\n{query[:3000]}\n```"
                + (" _(truncated)_" if len(query) > 3000 else ""),
                **_display_overrides(),
            )
        except Exception:
            log.exception("Snippet fallback also failed for request %s", request_id)


# ===========================================================================
# Bundle (multi-query batch) admin notifications
# ===========================================================================
#
# A bundle is a group of N `requests` rows submitted together via `/sql batch`.
# Each admin gets ONE DM that covers every item: per-item card with its own
# Approve / Reject / Changes buttons (re-using the existing single-item action
# handlers — the buttons carry the per-item request_id as `value`, so no
# handler-level changes are required for per-item decisions).


_BUNDLE_INLINE_QUERY_MAX = 500  # shorter than single-shot — keep the DM compact


def _bundle_status_label(status: str) -> str:
    """Human-facing label for a bundle status. The DB keeps 'decided'
    (trigger + recompute logic depend on it); users read 'finished' —
    neutral wording that fits both all-completed and all-rejected
    outcomes."""
    return {"decided": "finished"}.get(status, status)


def _bundle_item_status_line(item: dict) -> str | None:
    """One-line status summary for a terminal/in-flight item inside a
    bundle DM. Returns None when the item is still pending (caller will
    render the action buttons instead)."""
    status = item.get("status")
    if status == "pending":
        return None
    decider = item.get("decided_by_slack_id")
    reason = item.get("decision_reason")
    row_count = item.get("row_count")
    err = (item.get("error_message") or "").strip()
    if err:
        err = err.replace("\n", " ")
        if len(err) > 200:
            err = err[:199] + "…"
    # Who approved it — manual admin (<@id>) or the auto-approver. Shown on
    # every post-approval state so the bundle summary carries the same
    # accountability the single-request DMs do, not just on rejection.
    if decider == "AUTO":
        appr = " · _auto-approved_"
    elif decider:
        appr = f" · approved by <@{decider}>"
    else:
        appr = ""
    if status == "approved":
        return f":hourglass_flowing_sand: _Approved, waiting to execute._{appr}"
    if status == "scheduled":
        return f":alarm_clock: _Approved and scheduled._{appr}"
    if status == "executing":
        return f":runner: _Executing now…_{appr}"
    if status == "completed":
        rc = f"{row_count:,} row(s)" if row_count is not None else "no result set"
        if item.get("truncated"):
            rc += " (first rows only: the result was larger)"
        return f":white_check_mark: _Completed — {rc}._{appr}"
    if status == "failed":
        return f":x: _Failed: {err or '(no detail)'}_"
    if status == "rejected":
        decider_md = f"<@{decider}>" if decider else "an admin"
        bit = f" — {reason}" if reason else ""
        return f":no_entry: _Rejected by {decider_md}{bit}._"
    if status == "cancelled":
        return ":no_entry_sign: _Cancelled._"
    if status == "changes_requested":
        bit = f" — {reason}" if reason else ""
        return f":pencil2: _Changes requested{bit}._"
    if status == "awaiting_dba_manual":
        return ":construction: _Waiting for a DBA to run it manually._"
    return f"_Status: {status}._"


def _bundle_item_blocks(
    item: dict, *, in_scope: bool, item_index: int, total: int,
) -> list[dict]:
    """Block-kit for one item inside a bundle DM. Renders header,
    target/db summary, query (truncated for long), and either the
    per-item action buttons (in_scope) or a view-only context line.

    Item shape: rows from bundles.list_items() — has `target_alias`,
    `target_host`, `database_name`, `query`, `position`, `id`, `status`,
    `wants_result`. The action buttons fire the existing single-request
    handlers (ACTION_APPROVE / REJECT / REQUEST_CHANGES), so the value
    is the item's request_id."""
    safety = _safety(item)
    tier_label = safety.main_tier.upper()
    header_text = (
        f"Item #{item_index} of {total}  ·  {item['target_alias']}  ·  "
        f"{_tier_emoji(tier_label)} {tier_label}"
    )
    blocks: list[dict] = [
        {"type": "header",
         "text": {"type": "plain_text", "text": header_text[:150]}},
        {"type": "context",
         "elements": [{"type": "plain_text",
                       "text": f"db: {item['database_name']}"
                               + (f"  ·  schema: {item['default_schema']}"
                                  if item.get("default_schema") else "")
                               + f"  ·  request #{item['id']}",
                       "emoji": False}]},
    ]
    if safety.is_destructive:
        kw = ", ".join(safety.keywords_found or ["WRITE"])
        blocks.append({
            "type": "section",
            "text": {"type": "mrkdwn",
                     "text": f":warning: *Destructive ({kw}).* Check it carefully before you approve it."},
        })

    # Static risk hint from the pre-flight EXPLAIN plan (size + cost band).
    risk = item.get("risk_summary")
    if risk:
        blocks.append({
            "type": "context",
            "elements": [{"type": "mrkdwn",
                          "text": pre_flight.risk_summary_short(risk) or risk}],
        })

    query_text = (item.get("query") or "").strip()
    if 0 < len(query_text) <= _BUNDLE_INLINE_QUERY_MAX:
        blocks.append({
            "type": "section",
            "text": {"type": "mrkdwn", "text": f"```\n{esc_code(query_text)}\n```"},
        })
    elif len(query_text) > _BUNDLE_INLINE_QUERY_MAX:
        preview = query_text[:_BUNDLE_INLINE_QUERY_MAX] + "\n... (truncated: request #" + str(item['id']) + " holds the full query)"
        blocks.append({
            "type": "section",
            "text": {"type": "mrkdwn", "text": f"```\n{esc_code(preview)}\n```"},
        })

    request_id = str(item["id"])

    # awaiting_dba_manual: the bot escalated this DDL for manual execution
    # (e.g. the role doesn't own the table). Show the status line PLUS
    # [Mark completed]/[Mark failed] so an admin can close it straight from the
    # bundle DM after running it out-of-band. Single-request escalations always
    # had these buttons; bundle items didn't — this closes that gap. The
    # handlers (handle_dba_mark_*) already accept bundle items by request_id.
    if item.get("status") == "awaiting_dba_manual":
        blocks.append({
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": _bundle_item_status_line(item)}],
        })
        if in_scope:
            blocks.append({
                "type": "actions",
                "block_id": f"req_dba_{request_id}",
                "elements": [
                    {"type": "button", "style": "primary",
                     "action_id": ACTION_DBA_MARK_COMPLETED,
                     "text": {"type": "plain_text", "text": "Mark completed"},
                     "value": request_id},
                    {"type": "button", "style": "danger",
                     "action_id": ACTION_DBA_MARK_FAILED,
                     "text": {"type": "plain_text", "text": "Mark failed"},
                     "value": request_id},
                ],
            })
        else:
            blocks.append({
                "type": "context",
                "elements": [{"type": "mrkdwn",
                              "text": ":eyes: _Outside your admin scope — another admin will close this._"}],
            })
        blocks.append({"type": "divider"})
        return blocks

    # Terminal / in-flight items: show a status line instead of buttons,
    # so admins glancing at the DM later see what happened without
    # scrolling through stale buttons. Only `pending` items keep buttons.
    status_line = _bundle_item_status_line(item)
    if status_line is not None:
        blocks.append({
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": status_line}],
        })
        blocks.append({"type": "divider"})
        return blocks

    if in_scope:
        approve_confirm = {
            "title": {"type": "plain_text", "text": "Approve and run?"},
            "text": {"type": "mrkdwn",
                     "text": (
                         f":warning: Destructive ({', '.join(safety.keywords_found)}). "
                         "This runs immediately. The bot cannot undo it."
                         if safety.is_destructive
                         else "This runs immediately."
                     )},
            "confirm": {"type": "plain_text",
                        "text": "Yes, run it" if safety.is_destructive else "Run it"},
            "deny": {"type": "plain_text", "text": "Wait"},
        }
        blocks.append({
            "type": "actions",
            "block_id": f"req_{request_id}",
            "elements": [
                {"type": "button",
                 "action_id": ACTION_APPROVE,
                 "style": "primary",
                 "text": {"type": "plain_text", "text": "Approve"},
                 "value": request_id,
                 "confirm": approve_confirm},
                {"type": "button",
                 "action_id": ACTION_REJECT,
                 "style": "danger",
                 "text": {"type": "plain_text", "text": "Reject"},
                 "value": request_id},
                {"type": "button",
                 "action_id": ACTION_REQUEST_CHANGES,
                 "text": {"type": "plain_text", "text": "Request changes"},
                 "value": request_id},
            ],
        })
    else:
        blocks.append({
            "type": "context",
            "elements": [{
                "type": "mrkdwn",
                "text": (":eyes: _Outside your admin scope — another admin "
                         "will handle this item._"),
            }],
        })
    blocks.append({"type": "divider"})
    return blocks


def notify_admins_bundle(client: WebClient, bundle_id: int) -> None:
    """Fan out a single DM per admin covering every item in the bundle.
    Per-item Approve / Reject / Changes buttons re-use the existing
    single-request action handlers (the button value carries the item's
    request_id). One row written to request_notifications per admin
    with `bundle_id` set + `request_id` NULL, so chat.update on the
    bundle DM is addressable later (PR2)."""
    if not cfg.ENV.slack_enabled:  # vanilla profile: Slack is off — no-op
        return None
    from .. import bundles as bundles_mod

    with db.connection() as conn, conn.cursor() as cur:
        bundle = bundles_mod.get_bundle(cur, bundle_id)
        if bundle is None:
            log.warning("notify_admins_bundle: bundle %s not found", bundle_id)
            return
        items = bundles_mod.list_items(cur, bundle_id)
    if not items:
        log.warning("notify_admins_bundle: bundle %s has 0 items", bundle_id)
        return
    bundle = _with_bundle_kind(bundle)

    overrides = display_overrides()
    # Admins, plus any scoped approver who can approve every item: a pod
    # captain gets an all-RO batch from their own pod, as they get a single
    # RO request (admins.notify_list_bundle).
    recipients = admins.notify_list_bundle(
        [_bundle_scope_item(bundle, it) for it in items])
    for admin in local_users.with_slack(recipients):
        admin_id = admin["slack_user_id"]
        blocks = _build_bundle_dm_blocks(bundle, items, admin_id)
        try:
            opened = client.conversations_open(users=admin_id)
            channel_id = opened["channel"]["id"]
            posted = _post(client,
                channel=channel_id,
                blocks=blocks,
                text=f"SQL batch B#{bundle_id}",
                **overrides,
            )
            db.execute(
                "INSERT INTO request_notifications "
                "(request_id, bundle_id, admin_slack_id, channel_id, message_ts) "
                "VALUES (NULL, %s, %s, %s, %s)",
                (bundle_id, admin_id, channel_id, posted["ts"]),
            )
        except Exception:
            log.exception(
                "Failed to DM admin %s about bundle %s", admin_id, bundle_id,
            )


ACTION_BUNDLE_APPROVE_ALL = "act_bundle_approve_all"
ACTION_BUNDLE_REJECT_ALL  = "act_bundle_reject_all"

ACTION_IMPORT_APPROVE = "act_import_approve"
ACTION_IMPORT_REJECT  = "act_import_reject"

ACTION_RESUBMIT = "act_resubmit"
ACTION_FAVORITE = "act_favorite"


def favorite_action_block(request_id: int) -> dict:
    """A '⭐ Favorite this query' button block. Appended to a completed
    request's result DM so the requester can one-click star the query for
    later reload from the /sql modal's favorites picker."""
    return {
        "type": "actions", "block_id": f"favorite_{request_id}",
        "elements": [{
            "type": "button", "action_id": ACTION_FAVORITE,
            "text": {"type": "plain_text", "text": "⭐ Favorite this query"},
            "value": str(request_id),
        }],
    }


def favorite_followup(client: WebClient, principal_id: str,
                      request_id: int) -> None:
    """Post a compact '⭐ Favorite this query' follow-up to the requester
    after a completed request, so they can one-click star it. Best-effort."""
    try:
        dm_requester(
            client, principal_id,
            "Reuse this query later?",
            blocks=[
                {"type": "section",
                 "text": {"type": "mrkdwn", "text": ":star: *Reuse this query later?*"}},
                favorite_action_block(request_id),
            ],
        )
    except Exception:
        log.exception("favorite_followup failed (req=%s)", request_id)


def resubmit_action_block(request_id: int) -> dict:
    """An 'Edit & resubmit' button block. Appended to the failed /
    rejected / changes-requested requester DMs so the user can reopen a
    pre-filled modal instead of retyping everything."""
    return {
        "type": "actions", "block_id": f"resubmit_{request_id}",
        "elements": [{
            "type": "button", "action_id": ACTION_RESUBMIT,
            "text": {"type": "plain_text", "text": "✏️ Edit & resubmit"},
            "value": str(request_id),
        }],
    }


def resubmit_blocks(text: str, request_id: int) -> list[dict]:
    """A requester DM body (mrkdwn) + the resubmit button. For DMs that
    pass plain text (e.g. the failed DM)."""
    return [
        {"type": "section", "text": {"type": "mrkdwn", "text": text}},
        resubmit_action_block(request_id),
    ]


# ===========================================================================
# CSV import admin notifications
# ===========================================================================


def _import_dm_blocks(imp: dict, parsed, *, with_actions: bool) -> list[dict]:
    """Admin DM for a pending CSV import: target/table, stats, columns,
    and a PII-masked sample preview, plus Approve/Reject buttons.
    `parsed` is a csv_import.ParsedCsv (carries the sample rows)."""
    from .. import csv_import, pii
    target = targets.get(imp["target_server_id"])
    alias = target.alias if target else f"target#{imp['target_server_id']}"
    table = imp["table_name"]
    kind = "NEW table" if imp["is_new_table"] else "existing table"
    persistence = ""
    if imp["is_new_table"]:
        persistence = " · UNLOGGED (temp)" if imp["unlogged"] else " · LOGGED"
    delim_name = {",": "comma", ";": "semicolon", "\t": "tab"}.get(imp["delimiter"], imp["delimiter"])

    cols = imp["columns"]
    title = f"*CSV import `#{imp['id']}`*  :inbox_tray:"
    meta = f"<@{imp['requester_slack_id']}> → `{alias}` / `{imp['database_name']}`"
    table_line = (f"target: `dba.{table}` ({kind}{persistence})")
    stats = (f"{imp.get('row_count', 0):,} rows · {len(cols)} cols · "
             f"{(imp.get('byte_size') or 0) // 1024} KB · delimiter: {delim_name}")

    blocks: list[dict] = [
        {"type": "section", "text": {"type": "mrkdwn", "text": title}},
        {"type": "section", "text": {"type": "mrkdwn", "text": meta}},
        {"type": "context", "elements": [{"type": "mrkdwn", "text": table_line}]},
        {"type": "context", "elements": [{"type": "mrkdwn", "text": stats}]},
    ]

    cols_str = ", ".join(f"`{c}`" for c in cols[:30])
    if len(cols) > 30:
        cols_str += f" … (+{len(cols) - 30})"
    blocks.append({"type": "section",
                   "text": {"type": "mrkdwn", "text": f"*Columns:* {cols_str}"}})

    # For a new table, show the exact CREATE TABLE the import will run so
    # the admin approves the real DDL, not just a column summary.
    if imp["is_new_table"]:
        ddl = csv_import.create_table_preview(
            table, imp["unlogged"], cols, imp.get("column_defs"))
        blocks.append({"type": "section",
                       "text": {"type": "mrkdwn",
                                "text": f"*Will run:*\n```\n{ddl}\n```"}})
    else:
        blocks.append({"type": "context", "elements": [{"type": "mrkdwn",
            "text": f"_Adds the rows to the existing table `dba.{table}` (COPY, no DDL)._"}]})

    # PII-masked sample preview.
    if parsed is not None and getattr(parsed, "sample_rows", None):
        found: set[str] = set()
        cmap = pii.column_pii_map(cols)
        lines = [" | ".join(cols)]
        for r in parsed.sample_rows:
            masked = pii.mask_row(r, found, cmap)
            lines.append(" | ".join(str(v) for v in masked))
        preview = "\n".join(lines)[:1500]
        blocks.append({"type": "section",
                       "text": {"type": "mrkdwn",
                                "text": f"*Sample (PII-masked):*\n```\n{preview}\n```"}})

    if with_actions:
        confirm = {
            "title": {"type": "plain_text", "text": "Approve CSV import?"},
            "text": {"type": "mrkdwn",
                     "text": f":warning: This loads {imp.get('row_count',0):,} "
                             f"rows into `dba.{table}`. It writes data. The "
                             f"bot cannot undo it."},
            "confirm": {"type": "plain_text", "text": "Yes, import"},
            "deny": {"type": "plain_text", "text": "Wait"},
        }
        blocks.append({
            "type": "actions",
            "block_id": f"import_{imp['id']}",
            "elements": [
                {"type": "button", "action_id": ACTION_IMPORT_APPROVE,
                 "style": "primary",
                 "text": {"type": "plain_text", "text": "Approve import"},
                 "value": str(imp["id"]), "confirm": confirm},
                {"type": "button", "action_id": ACTION_IMPORT_REJECT,
                 "style": "danger",
                 "text": {"type": "plain_text", "text": "Reject"},
                 "value": str(imp["id"])},
            ],
        })
    return blocks


def _import_resolved_blocks(imp: dict, status_line: str) -> list[dict]:
    """Post-decision import DM: header + target + a status line (no
    buttons, no sample — rendered from the imp row alone, so the executor
    can call it without the parsed CSV)."""
    target = targets.get(imp["target_server_id"])
    alias = target.alias if target else f"target#{imp['target_server_id']}"
    return [
        {"type": "section",
         "text": {"type": "mrkdwn", "text": f"*CSV import `#{imp['id']}`*  :inbox_tray:"}},
        {"type": "section",
         "text": {"type": "mrkdwn",
                  "text": f"<@{imp['requester_slack_id']}> → `{alias}` / "
                          f"`{imp['database_name']}` → `dba.{imp['table_name']}`"}},
        {"type": "section", "text": {"type": "mrkdwn", "text": status_line}},
    ]


def notify_admins_import(client: WebClient, imp: dict, parsed) -> None:
    """DM every active admin a pending CSV import with Approve/Reject.
    Records (channel, ts) per admin in import_notifications for lockstep
    chat.update on decision."""
    if not cfg.ENV.slack_enabled:  # vanilla profile: Slack is off — no-op
        return None
    blocks = _import_dm_blocks(imp, parsed, with_actions=True)
    overrides = display_overrides()
    for admin in local_users.with_slack(admins.list_active()):
        aid = admin["slack_user_id"]
        try:
            opened = client.conversations_open(users=aid)
            ch = opened["channel"]["id"]
            posted = _post(client,
                channel=ch, blocks=blocks, text=f"CSV import #{imp['id']}",
                **overrides,
            )
            db.execute(
                "INSERT INTO import_notifications "
                "(import_id, admin_slack_id, channel_id, message_ts) "
                "VALUES (%s, %s, %s, %s)",
                (imp["id"], aid, ch, posted["ts"]),
            )
        except Exception:
            log.exception("Failed to DM admin %s about import %s", aid, imp["id"])


def update_import_admin_messages(client: WebClient, imp: dict, status_line: str) -> None:
    """Replace every admin's import DM with a resolved status line."""
    blocks = _import_resolved_blocks(imp, status_line)
    rows = db.fetch_all(
        "SELECT channel_id, message_ts FROM import_notifications WHERE import_id=%s",
        (imp["id"],),
    )
    for r in rows:
        try:
            _update(client,channel=r["channel_id"], ts=r["message_ts"],
                               blocks=blocks, text=status_line)
        except Exception:
            log.exception("Failed to update import DM for %s", imp["id"])


def _bundle_bulk_action_blocks(bundle_id: int,
                               any_pending: bool,
                               any_pending_in_scope: bool) -> list[dict]:
    """Two bulk buttons under the per-item cards.

    - Hidden when no item is pending anywhere (bundle is fully decided).
    - When pending items exist but none are in this admin's scope, we
      render a context line instead so the admin understands why no
      bulk button shows up for them.
    """
    if not any_pending:
        return []
    if not any_pending_in_scope:
        return [{
            "type": "context",
            "elements": [{
                "type": "mrkdwn",
                "text": (":eyes: _All remaining items are outside your scope. "
                         "Another admin will close this batch._"),
            }],
        }]
    confirm = {
        "title": {"type": "plain_text", "text": "Decide remaining items?"},
        "text": {"type": "mrkdwn",
                 "text": "This applies to every item still pending in your scope."},
        "confirm": {"type": "plain_text", "text": "Do it"},
        "deny": {"type": "plain_text", "text": "Wait"},
    }
    return [{
        "type": "actions",
        "block_id": f"bundle_bulk_{bundle_id}",
        "elements": [
            {"type": "button",
             "action_id": ACTION_BUNDLE_APPROVE_ALL,
             "style": "primary",
             "text": {"type": "plain_text", "text": "Approve all remaining (in scope)"},
             "value": str(bundle_id),
             "confirm": confirm},
            {"type": "button",
             "action_id": ACTION_BUNDLE_REJECT_ALL,
             "style": "danger",
             "text": {"type": "plain_text", "text": "Reject all remaining (in scope)"},
             "value": str(bundle_id),
             "confirm": confirm},
        ],
    }]


def _bundle_scope_item(bundle: dict, it: dict) -> dict:
    """One batch item in the shape `admins.can_approve` reads.

    `bundles.list_items` does not carry the requester, since every item has
    the batch's, so it comes from the bundle row. `required_tier` and `engine`
    are not decoration: a role row with a tier ceiling is SKIPPED when the
    tier is absent, and leaving them out once showed every ceiling-bearing
    admin a view-only bundle. One builder, used by the fan-out and by each
    DM's buttons, so the two cannot disagree about who may approve what.

    `database_name` too: an approver row can cover one database, or leave
    some out (migration 229). Without it such a row fails closed and the lead
    of the database is not asked.
    """
    item_for_scope = {
        "id": it["id"],
        "query": it["query"],
        "target_server_id": it["target_server_id"],
        "database_name": it.get("database_name"),
        "requester_slack_id": bundle["requester_slack_id"],
        "required_tier": it.get("required_tier"),
        "engine": it.get("engine"),
        # An item of a batch cannot ask for unmasked data.
        "unmasked": False,
    }
    return item_for_scope


_FLEET_SECTION_MAX = 2900   # Slack allows 3000 chars in a section text
_FLEET_ITEM_GLYPH = {
    "completed": "✓", "failed": "✗", "cancelled": "–",
    "rejected": "–",
}


def _with_bundle_kind(bundle: dict) -> dict:
    """Add `kind` and `on_failure` to a bundle row (one query)."""
    row = db.fetch_one(
        "SELECT kind, on_failure FROM request_bundles WHERE id = %s",
        (bundle["id"],))
    return {**bundle, **(dict(row) if row else {})}


def _fleet_text_chunks(lines: list[str]) -> list[str]:
    """Join lines into texts of at most _FLEET_SECTION_MAX characters."""
    chunks: list[str] = []
    cur = ""
    for line in lines:
        line = line[:_FLEET_SECTION_MAX]
        if cur and len(cur) + 1 + len(line) > _FLEET_SECTION_MAX:
            chunks.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur:
        chunks.append(cur)
    return chunks


def _build_fleet_dm_blocks(bundle: dict, items: list[dict],
                           admin_id: str) -> list[dict]:
    """Compact admin card for a fleet run: the SQL once, the target list as
    text, and only the bulk buttons. No per-item buttons."""
    first = items[0]
    query_text = (first.get("query") or "").strip()
    tier_label = query_safety.required_mode(query_text).upper()
    status = bundle.get("status", "pending")
    blocks: list[dict] = [
        {"type": "header",
         "text": {"type": "plain_text",
                  "text": (f"Fleet run #{bundle['id']} · {len(items)} "
                           f"servers · {tier_label}")[:150]}},
        {"type": "section",
         "text": {"type": "mrkdwn",
                  "text": f"From <@{bundle['requester_slack_id']}>  ·  status: "
                          f"`{_bundle_status_label(status)}`"}},
    ]
    if 0 < len(query_text) <= _BUNDLE_INLINE_QUERY_MAX:
        shown = query_text
    elif query_text:
        shown = (query_text[:_BUNDLE_INLINE_QUERY_MAX]
                 + f"\n... (truncated: request #{first['id']} holds the full query)")
    else:
        shown = ""
    if shown:
        blocks.append({"type": "section",
                       "text": {"type": "mrkdwn",
                                "text": f"```\n{esc_code(shown)}\n```"}})
    if bundle.get("justification"):
        blocks.append({"type": "section",
                       "text": {"type": "mrkdwn",
                                "text": f"*Justification*\n{esc(bundle['justification'])}"}})
    rule = ("Stops at the first failure" if bundle.get("on_failure") == "stop"
            else "Continues after a failure")
    blocks.append({"type": "context",
                   "elements": [{"type": "mrkdwn", "text": f"_{rule}_"}]})

    decided = any(it["status"] != "pending" for it in items)
    lines = []
    for it in items:
        name = f"{esc(it['target_alias'])} / {esc(it['database_name'])}"
        if decided:
            glyph = _FLEET_ITEM_GLYPH.get(it["status"], "…")
            lines.append(f"{glyph} {name}")
        else:
            lines.append(name)
    for chunk in _fleet_text_chunks(lines):
        blocks.append({"type": "section",
                       "text": {"type": "mrkdwn", "text": chunk}})

    any_pending = False
    any_pending_in_scope = False
    for it in items:
        if it["status"] == "pending":
            any_pending = True
            if admins.can_approve(admin_id, _bundle_scope_item(bundle, it)):
                any_pending_in_scope = True
                break
    blocks += _bundle_bulk_action_blocks(bundle["id"], any_pending,
                                         any_pending_in_scope)
    if len(blocks) > 50:
        blocks = blocks[:49] + [{
            "type": "context",
            "elements": [{"type": "mrkdwn",
                          "text": ":warning: _This message does not show all servers._"}],
        }]
    return blocks


def _build_bundle_dm_blocks(bundle: dict, items: list[dict],
                            admin_id: str) -> list[dict]:
    """Render the bundle DM as seen by one admin. Per-item buttons are
    gated by admins.can_approve(); the bulk-button block at the bottom
    is also scope-aware."""
    if bundle.get("kind") == "fleet" and items:
        return _build_fleet_dm_blocks(bundle, items, admin_id)
    requester_md = f"<@{bundle['requester_slack_id']}>"
    sched_md = ""
    if bundle.get("scheduled_for"):
        sched_md = f"  ·  *scheduled* `{display_time.stamp(bundle['scheduled_for'])}`"
    status = bundle.get("status", "pending")
    header_status_emoji = {
        "pending":   ":hourglass:",
        "partial":   ":large_yellow_circle:",
        "decided":   ":white_check_mark:",
        "cancelled": ":no_entry_sign:",
    }.get(status, "")
    header_blocks: list[dict] = [
        {"type": "header",
         "text": {"type": "plain_text",
                  "text": f"SQL batch B#{bundle['id']} ({len(items)} item(s))"[:150]}},
        {"type": "section",
         "text": {"type": "mrkdwn",
                  "text": f"From {requester_md}{sched_md}  ·  batch status: "
                          f"{header_status_emoji} `{_bundle_status_label(status)}`"}},
    ]
    if bundle.get("justification"):
        header_blocks.append({
            "type": "section",
            "text": {"type": "mrkdwn",
                     "text": f"*Justification*\n{esc(bundle['justification'])}"},
        })
    header_blocks.append({"type": "divider"})

    any_pending = False
    any_pending_in_scope = False
    item_blocks: list[dict] = []
    for it in items:
        in_scope = admins.can_approve(admin_id, _bundle_scope_item(bundle, it))
        if it["status"] == "pending":
            any_pending = True
            if in_scope:
                any_pending_in_scope = True
        item_blocks.extend(_bundle_item_blocks(
            it, in_scope=in_scope, item_index=it["position"], total=len(items),
        ))

    bulk = _bundle_bulk_action_blocks(bundle["id"], any_pending, any_pending_in_scope)
    blocks = header_blocks + item_blocks + bulk

    if len(blocks) > 50:
        blocks = blocks[:49] + [{
            "type": "context",
            "elements": [{"type": "mrkdwn",
                          "text": ":warning: _This message does not show all items. "
                                  "See the bot DB for the rest._"}],
        }]
    return blocks


def update_bundle_admin_dms(client: WebClient, bundle_id: int) -> None:
    """Re-render and chat.update every admin DM for this bundle.
    Called after any per-item state transition so item buttons collapse
    to a status line and out-of-scope items stay consistent across
    every admin's copy."""
    from .. import bundles as bundles_mod
    with db.connection() as conn, conn.cursor() as cur:
        bundle = bundles_mod.get_bundle(cur, bundle_id)
        if bundle is None:
            return
        items = bundles_mod.list_items(cur, bundle_id)
    bundle = _with_bundle_kind(bundle)
    rows = db.fetch_all(
        "SELECT admin_slack_id, channel_id, message_ts "
        "FROM request_notifications WHERE bundle_id = %s",
        (bundle_id,),
    )
    for r in rows:
        blocks = _build_bundle_dm_blocks(bundle, items, r["admin_slack_id"])
        try:
            _update(client,
                channel=r["channel_id"],
                ts=r["message_ts"],
                blocks=blocks,
                text=f"SQL batch B#{bundle_id}",
            )
        except Exception:
            log.exception(
                "Failed to update bundle DM admin=%s bundle=%s",
                r["admin_slack_id"], bundle_id,
            )

    # If the bundle just reached a terminal state, fire the requester
    # summary DM. Idempotent — re-uses the existing message_ts on
    # subsequent calls.
    if _is_bundle_terminal(bundle["status"]):
        maybe_send_bundle_summary(client, bundle_id)


def _fmt_bundle_item_summary_line(item: dict) -> str:
    """Single line in the requester's bundle summary DM. Compact:
    status emoji + alias / db + row count + duration / error preview."""
    from ..executor import _fmt_count, _fmt_duration
    status = item.get("status")
    glyph = {
        "completed":           ":white_check_mark:",
        "failed":              ":x:",
        "rejected":            ":no_entry:",
        "cancelled":           ":no_entry_sign:",
        "changes_requested":   ":pencil2:",
        "awaiting_dba_manual": ":construction:",
    }.get(status, ":grey_question:")
    parts: list[str] = [
        glyph,
        f"*#{item['position']}*",
        f"`{item['target_alias']}`/`{item['database_name']}`",
        f"_{status}_",
    ]
    rc = item.get("row_count")
    if rc is not None:
        cap_note = "+ (capped at max_rows)" if item.get("truncated") else ""
        parts.append(f"— {_fmt_count(rc)}{cap_note} row(s)")
    if item.get("executed_at") and item.get("completed_at"):
        dur = (item["completed_at"] - item["executed_at"]).total_seconds()
        parts.append(f"({_fmt_duration(dur)})")
    err = (item.get("error_message") or "").strip()
    if err:
        err = err.replace("\n", " ")
        if len(err) > 200:
            err = err[:199] + "…"
        parts.append(f"\n     └ _{err}_")
    return " ".join(parts)


def _is_bundle_terminal(status: str) -> bool:
    return status in {"decided", "partial", "cancelled"}


def maybe_send_bundle_summary(client: WebClient, bundle_id: int) -> None:
    """If the bundle has reached a terminal state and we haven't sent
    the summary DM yet, post it now (with any completed-item CSVs
    attached). Idempotent — once the summary message_ts is recorded on
    the bundle row, subsequent calls update that same message instead
    of spamming."""
    if not cfg.ENV.slack_enabled:  # vanilla profile: Slack is off — no-op
        return None
    from .. import bundles as bundles_mod
    bundle = db.fetch_one(
        "SELECT id, requester_slack_id, status, justification, "
        "       scheduled_for, "
        "       requester_summary_channel_id, requester_summary_message_ts "
        "  FROM request_bundles WHERE id = %s",
        (bundle_id,),
    )
    if bundle is None or not _is_bundle_terminal(bundle["status"]):
        return

    with db.connection() as conn, conn.cursor() as cur:
        items = bundles_mod.list_items(cur, bundle_id)
    if not items:
        return
    # A bundle answers on the channel it came from, like a single request:
    # a web or IdP bundle gets this DM only when its requester chose Slack
    # too (or the global default is on). Every item carries the same values.
    from .. import executor as executor_mod  # lazy: executor imports this module
    if not executor_mod._deliver_result_to_requester(items[0]):
        return

    requester = bundle["requester_slack_id"]
    completed = sum(1 for it in items if it["status"] == "completed")
    failed = sum(1 for it in items if it["status"] == "failed")
    rejected = sum(1 for it in items if it["status"] == "rejected")
    cancelled = sum(1 for it in items if it["status"] == "cancelled")
    awaiting = sum(1 for it in items if it["status"] == "awaiting_dba_manual")

    overall = bundle["status"]
    head_emoji = {"decided": ":white_check_mark:",
                  "partial": ":large_yellow_circle:",
                  "cancelled": ":no_entry_sign:"}.get(overall, ":grey_question:")
    head_line = (
        f"{head_emoji} *SQL batch `B#{bundle_id}` {_bundle_status_label(overall)}* — "
        f"{len(items)} item(s): "
        f"{completed} completed, {failed} failed, {rejected} rejected, "
        f"{cancelled} cancelled"
        + (f", {awaiting} waiting for a DBA" if awaiting else "")
        + "."
    )
    body_lines = [_fmt_bundle_item_summary_line(it) for it in items]
    text = head_line + "\n" + "\n".join(body_lines)
    blocks = [
        {"type": "section",
         "text": {"type": "mrkdwn", "text": head_line}},
        {"type": "section",
         "text": {"type": "mrkdwn", "text": "\n".join(body_lines)[:2800]}},
    ]

    overrides = display_overrides()
    channel_id = bundle.get("requester_summary_channel_id")
    message_ts = bundle.get("requester_summary_message_ts")
    try:
        if message_ts and channel_id:
            # Already posted — just update in place (rare second wave).
            _update(client,
                channel=channel_id, ts=message_ts, text=text, blocks=blocks,
            )
        else:
            opened = client.conversations_open(users=requester)
            channel_id = opened["channel"]["id"]
            posted = _post(client,
                channel=channel_id, text=text, blocks=blocks, **overrides,
            )
            message_ts = posted["ts"]
            db.execute(
                "UPDATE request_bundles SET "
                " requester_summary_channel_id = %s, "
                " requester_summary_message_ts = %s "
                "WHERE id = %s",
                (channel_id, message_ts, bundle_id),
            )

            # Upload any CSVs that completed items left behind. Each one
            # goes as a follow-up message on the same DM channel — Slack
            # threads aren't ideal for DMs (clients hide them), so we
            # just post sequentially.
            for it in items:
                if it["status"] != "completed":
                    continue
                # csv_file_path is filled by the executor's
                # _complete_with_csv / _complete_multi paths.
                csv_path = db.fetch_one(
                    "SELECT csv_file_path FROM requests WHERE id = %s",
                    (it["id"],),
                ) or {}
                path = csv_path.get("csv_file_path")
                if not path:
                    continue
                try:
                    upload = client.files_upload_v2(
                        channel=channel_id,
                        file=path,
                        filename=f"B{bundle_id}_item{it['position']}_{it['target_alias']}.csv",
                        title=f"B#{bundle_id} item #{it['position']} result",
                        initial_comment=f":page_facing_up: Result for *item #{it['position']}* — `{it['target_alias']}/{it['database_name']}`",
                    )
                    file_id = None
                    if upload.get("files"):
                        file_id = upload["files"][0].get("id")
                    elif upload.get("file"):
                        file_id = upload["file"].get("id")
                    if file_id:
                        db.execute(
                            "UPDATE requests SET slack_file_id = %s WHERE id = %s",
                            (file_id, it["id"]),
                        )
                except Exception:
                    log.exception(
                        "bundle summary: failed to upload CSV for item %s",
                        it["id"],
                    )
    except Exception:
        log.exception(
            "Failed to send bundle summary DM for bundle %s", bundle_id,
        )
        return

    # Bundle-level rating: prompt once per bundle, anchored to the
    # first item's request_id. ratings.maybe_prompt's has_rating check
    # + per-user cooldown make this idempotent and survey-fatigue safe.
    # We only fire it on the FIRST summary send (message_ts was just
    # written); subsequent updates skip.
    if bundle.get("requester_summary_message_ts") is None and items:
        from .. import ratings as ratings_mod
        first = dict(items[0])
        first["requester_slack_id"] = requester
        try:
            ratings_mod.maybe_prompt(client, first)
        except Exception:
            log.exception(
                "rating prompt failed for bundle %s", bundle_id,
            )


def maybe_update_bundle_for_request(client: WebClient, request_id: int) -> None:
    """Lookup helper: if `request_id` belongs to a bundle, refresh that
    bundle's admin DMs. Safe to call from any single-request handler —
    it's a no-op for non-bundle requests."""
    row = db.fetch_one(
        "SELECT bundle_id FROM requests WHERE id = %s", (request_id,),
    )
    if not row or not row.get("bundle_id"):
        return
    update_bundle_admin_dms(client, row["bundle_id"])


def notify_admins(
    client: WebClient, request: dict, admin_list: list[dict] | None = None,
) -> None:
    """DM every active admin with action buttons + a thread reply containing
    the full SQL as a `.sql` snippet. Records each (channel, ts) for later
    chat.update lockstep on decision.

    `admin_list`, when given, is used instead of a fresh `admins.list_active()`
    call. `dispatch_and_notify` passes the SAME list it used to decide the
    notification_outbox row's recipients, so the Slack fan-out and the panel's
    outbox row can never name a different set of admins — one `list_active()`
    call, two consumers, rather than two calls that are merely expected to
    agree."""
    if not cfg.ENV.slack_enabled:  # vanilla profile: Slack is off — no-op
        return None
    target = targets.get(request["target_server_id"])
    if target is None:
        raise LookupError("target server vanished between submit and notify")
    overrides = _display_overrides()

    for admin in local_users.with_slack(
            admin_list if admin_list is not None else admins.list_active()):
        admin_id = admin["slack_user_id"]
        # Scope check: in-scope admins see action buttons; out-of-scope
        # admins still receive the DM (audit / transparency) but in
        # view-only form.
        in_scope = admins.can_approve(admin_id, request)
        blocks = _request_blocks(
            request, target, with_actions=in_scope,
            own_write=(not in_scope
                       and admins.own_write_needs_another(admin_id, request)))
        try:
            opened = client.conversations_open(users=admin_id)
            channel_id = opened["channel"]["id"]
            # Top-level blocks (not wrapped in an attachment). Slack
            # collapses long attachments behind a "Show more" link;
            # top-level blocks render in full. The `text` field is a
            # short notification fallback; Slack does NOT print it
            # above top-level blocks.
            posted = _post(client,
                channel=channel_id,
                blocks=blocks,
                text=f"SQL request {request['id']}",
                **overrides,
            )
            db.execute(
                "INSERT INTO request_notifications "
                "(request_id, admin_slack_id, channel_id, message_ts) "
                "VALUES (%s, %s, %s, %s)",
                (request["id"], admin_id, channel_id, posted["ts"]),
            )
            # Only upload the thread snippet for long queries — short ones
            # are rendered inline above.
            if len(request.get("query") or "") > INLINE_QUERY_MAX_CHARS:
                _upload_query_snippet(
                    client, channel_id, request["id"], request["query"], posted["ts"],
                )
        except Exception:
            log.exception("Failed to DM admin %s about request %s", admin_id, request["id"])


def update_all_admin_messages(
    client: WebClient,
    request: dict,
    status_line: str,
    *,
    keep_cancel_button: bool = False,
    dba_manual: bool = False,
) -> None:
    """Replace the action-button block on every admin's DM with a status
    line. Variants:
      - keep_cancel_button: attaches [Cancel scheduled run] action block
        (transition to status='scheduled').
      - dba_manual: attaches [Mark completed] [Mark failed] action block
        (transition to status='awaiting_dba_manual')."""
    target = targets.get(request["target_server_id"])
    if target is None:
        return
    if dba_manual:
        blocks = _dba_manual_blocks(request, target, status_line)
    elif keep_cancel_button:
        blocks = _scheduled_blocks(request, target, status_line)
    else:
        blocks = _resolved_blocks(request, target, status_line)
    rows = db.fetch_all(
        "SELECT channel_id, message_ts FROM request_notifications WHERE request_id = %s",
        (request["id"],),
    )
    for r in rows:
        try:
            _update(client,
                channel=r["channel_id"],
                ts=r["message_ts"],
                blocks=blocks,
                text=status_line,
            )
        except Exception:
            log.exception(
                "Failed to update admin DM for request %s (channel=%s ts=%s)",
                request["id"], r["channel_id"], r["message_ts"],
            )


def has_admin_dms(request: dict) -> bool:
    """Whether any admin DM exists for this request, or for its bundle."""
    if request.get("bundle_id"):
        row = db.fetch_one(
            "SELECT 1 AS x FROM request_notifications "
            " WHERE request_id = %s OR bundle_id = %s LIMIT 1",
            (request["id"], request["bundle_id"]))
    else:
        row = db.fetch_one(
            "SELECT 1 AS x FROM request_notifications WHERE request_id = %s "
            "LIMIT 1", (request["id"],))
    return row is not None


def post_dba_manual_dms(client: WebClient, request: dict, status_line: str) -> int:
    """Post the Mark completed / Mark failed card to the admins who could
    close this request, when no approval DM exists to carry it.

    `update_all_admin_messages(dba_manual=True)` only edits DMs that already
    exist, and an auto-approved request -- a super-admin's, or one an
    auto-approve waiver covered -- never posted one. Its escalation put the
    buttons nowhere: the request sat in awaiting_dba_manual with no way to
    close it, and the web showed it as running. Four were found in that state
    on 2026-09-23, the oldest five weeks old.

    Recorded like `notify_admins` records its DMs, so the close-out edits these
    cards in lockstep. Returns how many were posted.
    """
    if not cfg.ENV.slack_enabled:  # vanilla profile: Slack is off — no-op
        return 0
    target = targets.get(request["target_server_id"])
    if target is None:
        return 0
    blocks = _dba_manual_blocks(request, target, status_line)
    overrides = _display_overrides()
    posted_n = 0
    for admin in local_users.with_slack(admins.list_active()):
        admin_id = admin["slack_user_id"]
        # The buttons' own guard is can_approve; an admin it would refuse gets
        # nothing rather than a card they cannot use.
        if not admins.can_approve(admin_id, request):
            continue
        try:
            opened = client.conversations_open(users=admin_id)
            channel_id = opened["channel"]["id"]
            posted = _post(client,
                channel=channel_id,
                blocks=blocks,
                text=f"SQL request {request['id']} needs a DBA to run it manually",
                **overrides,
            )
            db.execute(
                "INSERT INTO request_notifications "
                "(request_id, admin_slack_id, channel_id, message_ts) "
                "VALUES (%s, %s, %s, %s)",
                (request["id"], admin_id, channel_id, posted["ts"]),
            )
            # The DBA runs this by hand, so a long query they cannot see in
            # full is no use: same thread snippet as the approval DM.
            if len(request.get("query") or "") > INLINE_QUERY_MAX_CHARS:
                _upload_query_snippet(
                    client, channel_id, request["id"], request["query"], posted["ts"],
                )
            posted_n += 1
        except Exception:
            log.exception("Failed to DM admin %s about manual request %s",
                          admin_id, request["id"])
    if posted_n == 0:
        log.warning("Request %s needs manual execution and no admin could be "
                    "told", request["id"])
    return posted_n


def dm_user_scheduled(client: WebClient, request: dict) -> None:
    """DM the requester after a scheduled approval: shows the run time, the
    server/database context, and a [Cancel] button. Records the (channel, ts)
    so the bot can chat.update this same DM when the request is cancelled or
    starts executing."""
    if not cfg.ENV.slack_enabled:  # vanilla profile: Slack is off — no-op
        return None
    sched = request["scheduled_for"]
    text = (
        f":alarm_clock: *SQL query `#{request['id']}` approved* — scheduled "
        f"for `{display_time.stamp(sched)}`."
    )
    blocks = [
        {"type": "section", "text": {"type": "mrkdwn", "text":
            text + "\n" + request_context_md(request)}},
        _cancel_action_block(request),
    ]
    if not local_users.has_slack(request["requester_slack_id"]):
        return None
    opened = client.conversations_open(users=request["requester_slack_id"])
    channel_id = opened["channel"]["id"]
    posted = _post(client,
        channel=channel_id, text=text, blocks=blocks,
        **_display_overrides(),
    )
    db.execute(
        "UPDATE requests SET requester_dm_channel_id = %s, "
        "                    requester_dm_message_ts = %s "
        "WHERE id = %s",
        (channel_id, posted["ts"], request["id"]),
    )


def update_user_scheduled_dm(
    client: WebClient,
    request: dict,
    status_line: str,
) -> None:
    """Replace the [Cancel] button on the requester's scheduled DM with a
    plain status line. Used when the request is cancelled or moves to
    executing — so the user can't click Cancel on a stale message."""
    channel = request.get("requester_dm_channel_id")
    ts = request.get("requester_dm_message_ts")
    if not channel or not ts:
        return
    sched = request.get("scheduled_for")
    sched_text = f"`{display_time.stamp(sched)}`" if sched else "(unknown time)"
    body = (
        f"{status_line}\n"
        f"_(was scheduled for {sched_text})_\n"
        + request_context_md(request)
    )
    blocks = [
        {"type": "section", "text": {"type": "mrkdwn", "text": body}},
    ]
    try:
        _update(client,
            channel=channel, ts=ts, text=status_line, blocks=blocks,
        )
    except Exception:
        log.exception(
            "Failed to update requester DM for request %s (channel=%s ts=%s)",
            request["id"], channel, ts,
        )


def announce_restart(client: WebClient, service: str) -> None:
    """Tell the admins that `service` ("bot" or "web") started again.

    The bot and the web app of one deploy share one DM (service_restart.py).
    bot_config `service_restart_dm` enables the DM. The default is off, so a
    development host stays quiet. Never raises, and does not block the start
    of the process."""
    try:
        from .. import config as cfg
        if (cfg.get_setting("service_restart_dm", "off") or "").strip().lower()\
                not in {"on", "true", "yes", "1"}:
            return
        from .. import service_restart
        from ..web import build_info
        build = (build_info.build() or {}).get("version") or None
        service_restart.announce(
            service, build, lambda text: dm_admins_now(client, text))
    except Exception:
        log.exception("restart notice for %s failed", service)


def dm_admins_now(client: WebClient, text: str) -> None:
    """DM every active admin, with no bot_config gate. For alerts that need a
    person now, such as a frozen process (watchdog.py). The caller limits how
    often it sends. Never raises."""
    try:
        active = admins.list_active()
    except Exception:
        log.exception("dm_admins_now: could not list admins")
        return
    for adm in local_users.with_slack(active):
        try:
            dm_requester(client, adm["slack_user_id"], text)
        except Exception:
            log.exception("service DM to admin %s failed", adm.get("slack_user_id"))


def dm_requester(client: WebClient, principal_id: str, text: str,
                 blocks: list[dict] | None = None,
                 color: str | None = None) -> str | None:
    """Generic DM helper. `color` is accepted for backward-compat with
    callers from the attachment-wrapped era but is now ignored —
    attachments trigger Slack's 'Show more' collapse on long
    multi-block messages, hiding the action buttons. Top-level blocks
    don't collapse, so we always render at the top level now and let
    the tier-pill emoji carry the colour cue inside the card."""
    if not cfg.ENV.slack_enabled:  # vanilla profile: Slack is off — no-op
        return None
    if not local_users.has_slack(principal_id):  # a local account: no DM
        return None
    opened = client.conversations_open(users=principal_id)
    channel = opened["channel"]["id"]
    fallback = text if len(text) <= _DM_FALLBACK_MAX else text[:_DM_FALLBACK_MAX]
    kwargs: dict = {"channel": channel, "text": fallback,
                    **_display_overrides()}
    # Always render through blocks so the trailing divider (_post) applies
    # even to plain-text DMs; `text` stays as the notification fallback.
    if blocks is not None:
        kwargs["blocks"] = blocks
        res = _post(client, **kwargs)
        return res["channel"]
    # Plain text: split into sections. Slack rejects a section over 3000
    # characters and a message over 50 blocks, so long text goes out as
    # several messages in order.
    sections = split_text_to_sections(text)
    res = None
    for i in range(0, len(sections), _DM_MAX_SECTIONS_PER_MESSAGE):
        kwargs["blocks"] = sections[i:i + _DM_MAX_SECTIONS_PER_MESSAGE]
        res = _post(client, **dict(kwargs))
    return res["channel"]


_SECTION_TEXT_MAX = 3000
_DM_MAX_SECTIONS_PER_MESSAGE = 45
_DM_FALLBACK_MAX = 35000


def split_text_to_sections(text: str, limit: int = _SECTION_TEXT_MAX) -> list[dict]:
    """Split text into mrkdwn section blocks of at most `limit` characters.
    Split on line breaks and keep the order. A line that fits is never cut.
    A single longer line is cut at `limit`. Empty text gives one section."""
    chunks: list[str] = []
    current = ""
    for line in text.split("\n"):
        pieces = [line[i:i + limit] for i in range(0, len(line), limit)] or [""]
        for piece in pieces:
            if not current:
                candidate = piece
            else:
                candidate = current + "\n" + piece
            if len(candidate) <= limit:
                current = candidate
            else:
                chunks.append(current)
                current = piece
    chunks.append(current)
    return [{"type": "section", "text": {"type": "mrkdwn", "text": c}}
            for c in chunks]


# ---------- requester-facing status card ----------------------------------
#
# Mirrors the admin DM's compact card layout so the two surfaces feel
# like the same product. Used by submit-confirm, approve, reject,
# changes-requested, and cancel DMs to the requester.


def requester_card_blocks(
    request: dict,
    *,
    status_emoji: str,
    status_text: str,
    body_extra: str | None = None,
    include_query: bool = True,
    with_cancel: bool = False,
    outcome: str | None = None,
) -> list[dict]:
    """Build the requester's status card. Shape:
        :emoji: *status_text*  ·  request `142`  ·  [RO]
        `target-alias` / `db_name`  ·  result: CSV file  (·  scheduled ...)
        (optional body_extra line: rejection reason, etc.)
        ```query```
        [Cancel request]  (with_cancel — pending cards only)

    `outcome` is what the run gave, `1 row, 113 ms` for example. It goes at
    the end of the second line.
    """
    request_id = request.get("id")
    blocks: list[dict] = [
        {"type": "section",
         "text": {"type": "mrkdwn",
                  "text": requester_title_md(request, status_emoji, status_text)}},
        {"type": "context",
         "elements": [{"type": "mrkdwn",
                       "text": requester_where_md(request, outcome)}]},
    ]

    if body_extra:
        blocks.append({
            "type": "section",
            "text": {"type": "mrkdwn", "text": body_extra},
        })

    if include_query:
        q = (request.get("query") or "").strip()
        if 0 < len(q) <= INLINE_QUERY_MAX_CHARS:
            blocks.append({
                "type": "section",
                "text": {"type": "mrkdwn", "text": f"```\n{esc_code(q)}\n```"},
            })
        elif q:
            blocks.append({
                "type": "context",
                "elements": [{"type": "mrkdwn",
                              "text": f":page_facing_up: _The query has {len(q)} characters. "
                                      f"See request `{request_id}` for the full text._"}],
            })

    if with_cancel:
        blocks.append(pending_actions_block(request_id))

    return blocks


def requester_title_md(request: dict, status_emoji: str, status_text: str) -> str:
    """Line 1 of a requester message: status, request, tier."""
    return "  ·  ".join([
        f"{status_emoji} *{status_text}*",
        _request_id_md(request),
        _tier_pill(_safety(request).main_tier),
    ])


def requester_where_md(request: dict, outcome: str | None = None) -> str:
    """Line 2 of a requester message: where it ran, where the result goes,
    the schedule, and what the run gave."""
    bits = [_where_md(request), f"result: {_fmt_result_format(request)}"]
    sched_md = _schedule_md(request)
    if sched_md:
        bits.append(sched_md)
    if outcome:
        bits.append(outcome)
    return "  ·  ".join(bits)


def requester_result_md(request: dict, outcome: str, *,
                        with_query: bool = True) -> str:
    """The text of the result message to the requester, for a run that ended
    well: two lines, then the SQL when it is short. It is text and not
    blocks, because a file upload takes a comment only.

    The upload does not go through `_post`, so the password mask of that
    path is applied here."""
    text = (requester_title_md(request, ":white_check_mark:", "Executed") + "\n"
            + requester_where_md(request, outcome))
    q = (request.get("query") or "").strip()
    if with_query and 0 < len(q) <= INLINE_QUERY_MAX_CHARS:
        q = query_safety.mask_password_literals(q)
        text += f"\n```\n{esc_code(q)}\n```"
    return text


def pending_actions_block(request_id: int) -> dict:
    """[✏️ Edit & resubmit] + [Cancel request] row for the requester's own
    pending card. Edit opens the pre-filled modal; the pending original is
    only superseded when the edited version is actually SUBMITTED, so
    closing the modal loses nothing. Cancel withdraws immediately. Both
    handlers re-check ownership + status atomically, so a stale button
    (request already decided) is harmless."""
    return {
        "type": "actions",
        "block_id": f"req_pending_actions_{request_id}",
        "elements": [
            {
                "type": "button",
                "action_id": ACTION_RESUBMIT,
                "text": {"type": "plain_text", "text": "✏️ Edit & resubmit"},
                "value": str(request_id),
            },
            {
                "type": "button",
                "action_id": ACTION_CANCEL_REQUEST,
                "style": "danger",
                "text": {"type": "plain_text", "text": "Cancel request"},
                "value": str(request_id),
                "confirm": {
                    "title": {"type": "plain_text", "text": "Cancel this request?"},
                    "text": {"type": "mrkdwn",
                             "text": "The bot withdraws the request. After that, "
                                     "no admin can decide it. This is final. If "
                                     "you need it again, submit a new request."},
                    "confirm": {"type": "plain_text", "text": "Yes, cancel"},
                    "deny": {"type": "plain_text", "text": "Keep it"},
                },
            },
        ],
    }


def dm_requester_card_tracked(client: WebClient, request: dict,
                              text: str, blocks: list[dict]) -> None:
    """DM the requester their status card and remember (channel, ts) in the
    request row, so the card can be chat.updated in place later (e.g. the
    [Cancel request] button replaced once the request is withdrawn)."""
    if not cfg.ENV.slack_enabled:  # vanilla profile: Slack is off — no-op
        return None
    if not local_users.has_slack(request["requester_slack_id"]):
        return None
    opened = client.conversations_open(users=request["requester_slack_id"])
    channel_id = opened["channel"]["id"]
    posted = _post(client,
        channel=channel_id, text=text, blocks=blocks,
        **_display_overrides(),
    )
    db.execute(
        "UPDATE requests SET requester_dm_channel_id = %s, "
        "                    requester_dm_message_ts = %s "
        "WHERE id = %s",
        (channel_id, posted["ts"], request["id"]),
    )


def update_requester_card(client: WebClient, request: dict,
                          status_emoji: str, status_text: str,
                          body_extra: str | None = None) -> None:
    """chat.update the tracked requester card in place (button removed).
    No-op when the card was never tracked."""
    channel = request.get("requester_dm_channel_id")
    ts = request.get("requester_dm_message_ts")
    if not channel or not ts:
        return
    blocks = requester_card_blocks(
        request, status_emoji=status_emoji, status_text=status_text,
        body_extra=body_extra, with_cancel=False,
    )
    try:
        _update(client,
            channel=channel, ts=ts,
            text=f"{status_text} — request #{request['id']}",
            blocks=blocks,
        )
    except Exception:
        log.exception(
            "Failed to update requester card for request %s (channel=%s ts=%s)",
            request["id"], channel, ts,
        )


# ---------------------------------------------------------------------------
# Auto-approve FYIs (used by the shared core_submit dispatch + batch path)
# ---------------------------------------------------------------------------

_AUTO_FYI_INLINE_QUERY_MAX = 500


def query_preview_block(query: str) -> dict:
    """Section block with the query as an inline code block. Truncated
    to keep the admin DM scannable; full query lives on the request
    row in the DB for deep-dives."""
    q = (query or "").strip()
    if not q:
        q = "(empty)"
    if len(q) > _AUTO_FYI_INLINE_QUERY_MAX:
        q = q[:_AUTO_FYI_INLINE_QUERY_MAX] + "\n... (truncated)"
    return {
        "type": "section",
        "text": {"type": "mrkdwn", "text": f"```\n{q}\n```"},
    }


def deliver_auto_approve_fyi(
    client: WebClient,
    request: dict,
    header: str,
    *,
    quiet: bool,
) -> None:
    """Deliver an auto-approve FYI (query inline, no buttons).

    Routing keeps admins informed without spamming them:
      - `quiet` (RO auto-approvals — the bulk) go to the single feed
        channel `bot_config.auto_approve_feed_channel` if set. One post,
        not one-DM-per-admin, and admins mute the channel to taste
        ("critical but silent" == Slack's own per-channel mute).
      - RW / DDL auto-approvals (`quiet=False`) always DM every admin —
        a write that skipped human approval deserves eyes now.
      - No feed channel configured, or the channel post fails → fall
        back to the per-admin DM fan-out (never lose the signal).
    """
    if not cfg.ENV.slack_enabled:  # vanilla profile: Slack is off — no-op
        return None
    blocks = [
        {"type": "section", "text": {"type": "mrkdwn", "text": header}},
        query_preview_block(request.get("query") or ""),
    ]
    overrides = display_overrides()
    feed_channel = cfg.get_setting("auto_approve_feed_channel", "") or None

    if quiet and feed_channel:
        try:
            _post(client, channel=feed_channel, text=header,
                  blocks=blocks, **overrides)
            return
        except Exception:
            log.exception(
                "auto-approve feed post to %s failed for request %s — "
                "falling back to admin DMs", feed_channel, request["id"])

    for admin in local_users.with_slack(admins.list_active()):
        try:
            opened = client.conversations_open(users=admin["slack_user_id"])
            _post(client,
                  channel=opened["channel"]["id"],
                  text=header,  # fallback text for notifications
                  blocks=blocks,
                  **overrides,
            )
        except Exception:
            log.exception(
                "auto-approve FYI DM failed for admin %s on request %s",
                admin["slack_user_id"], request["id"],
            )


def dm_admins_auto_approved(
    client: WebClient,
    request: dict,
    target,
    grant: dict,
) -> None:
    """FYI when an auto-approve grant short-circuits the approval flow.
    RO grants route to the quiet feed channel; RW/DDL always DM admins.
    `grant` is what `auto_approve.decision` returned: a waiver, or the archive
    rule's basis, which names the role instead of a grant.

    The tier in the header and the routing come from the QUERY
    (`required_tier`), not from the grant. A grant's tier is only its
    ceiling: an RW grant also auto-approves a SELECT. The header used to show
    the grant's tier, so a SELECT read as "RW", and the SELECT went to every
    admin's DM instead of the quiet feed. A row without `required_tier` falls
    back to the grant's tier."""
    requester = request["requester_slack_id"]
    grant_tier = (grant.get("max_tier") or "").lower()
    query_tier = (request.get("required_tier") or grant_tier).lower()
    basis = auto_approve.basis_label(grant)
    if query_tier == grant_tier:
        why = f"{query_tier.upper()} via {basis}"
    else:
        why = f"{query_tier.upper()} query via {basis}, which allows up to {grant_tier.upper()}"
    header = (
        f":zap: *Auto-approved* — query `#{request['id']}` "
        f"from <@{requester}> on `{target.alias}/{request['database_name']}` "
        f"({why})."
    )
    # Work of a Jr DBA on a free server is routine: one post in the feed. A
    # run on a power grant sends its own notice (emergency_notices.py).
    from .. import jr_dba
    quiet = (query_tier == "ro"
             or basis in (jr_dba.BASIS_TEST, jr_dba.BASIS_POWER))
    deliver_auto_approve_fyi(client, request, header, quiet=quiet)


def dm_admins_auto_approved_fingerprint(
    client: WebClient,
    request: dict,
    target,
    fp_hit: dict,
) -> None:
    """FYI when the fingerprint cache short-circuits the approval flow — a
    repeat RO query matching a prior completed one. Always RO by
    construction, so it always routes to the quiet feed channel."""
    requester = request["requester_slack_id"]
    layer = fp_hit.get("layer", "exact")
    if layer == "canonical":
        label = "canonical form"
        why = f"same query in another form as their completed request #{fp_hit['id']}"
    elif layer == "footprint":
        label = "column footprint"
        ids = ", ".join(f"#{n}" for n in (fp_hit.get("matched") or [fp_hit["id"]])[:5])
        why = f"their completed requests {ids} read every column it reads"
    else:
        label = "fingerprint"
        why = f"same shape as their completed request #{fp_hit['id']}"
    header = (
        f":zap: *Auto-approved ({label})* — query `#{request['id']}` "
        f"from <@{requester}> on `{target.alias}/{request['database_name']}` "
        f"(RO, {why})."
    )
    deliver_auto_approve_fyi(client, request, header, quiet=True)
